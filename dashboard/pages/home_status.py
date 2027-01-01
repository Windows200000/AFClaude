"""Home's usage, "Holding until", owner tiles, plan, lineup and last run (docs/phase6c_plan.md §4.1, §5 S5): read
from the status snapshot's sections, host_checks and read_views, never worked out a second time. A section that is
missing, old or unreadable gives no value and is named in `unread` (D-235).

Who sees what (D-298): the usage bars and "Holding until" are everyone's; `owner` is null for anyone but an owner,
and only an owner's `unread` names its parts. The plan, the lineup and the last run name the reader's projects only."""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Literal, TypeVar

import store
from dashboard import read_views, snapshot_models as sm
from dashboard.api_types import Model
from dashboard.pages.projects import PhaseOut, SubtaskOut

LINE_MAX = 140                  # a line of the last run
REVIEW_LABELS = {"monthly": "Monthly usage review", "one-off": "One-off review", "nightly": "Nightly task"}
Part = Literal["usage", "next_run", "eta", "last_run", "fill", "threshold", "context", "split", "review"]
S = TypeVar("S", bound=sm.Section_)


class MeterOut(Model):
    percent: float
    resets_at: str | None


class UsageOut(Model):
    session: MeterOut | None
    week: MeterOut | None
    read_at: str | None


class HoldingOut(Model):
    kind: Literal["now", "until", "paused", "unknown"]
    at: str | None


class LastFillOut(Model):
    at: str
    start_pct: float
    end_pct: float


class FillOut(Model):
    to_full_ms: int | None
    last_run: LastFillOut | None
    top_up_at: str | None


class ForecastOut(Model):
    week_end: float
    threshold: float


class ContextOut(Model):
    tokens: int
    estimated: bool
    threshold: int                      # the chat's own clearing point (D-608): red from here
    amber: int | None                   # amber from here (D-618)
    break_even: int


class CacheOut(Model):
    expires_at: str
    reread_session: float
    reread_week: float
    reread_amber: float | None          # the session percent from which it is amber, red (D-684)
    reread_red: float | None
    fresh_session: float
    fresh_week: float
    fresh_estimated: bool
    fresh_amber: float | None           # fresh_session from which it is amber, red: against the usual cost
    fresh_red: float | None             # null: too few clears yet to say what is usual
    fresh_clears: int


class HostIssueOut(Model):
    level: Literal["warn", "fail"]
    name: str
    detail: str
    fix: str | None


class HostOut(Model):
    ran_at: str
    total: int
    issues: tuple[HostIssueOut, ...]


class SplitOut(Model):
    afclaude_points: float
    own_points: float


class ReviewOut(Model):
    at: str
    label: str


class OwnerOut(Model):
    """What only owners get (D-298); a part is null when there is nothing to show."""
    fill: FillOut | None
    forecast: ForecastOut | None
    expected_start: str | None
    context: ContextOut | None
    no_chat: bool                       # there is no task-manager chat, so nothing to measure
    cache: CacheOut | None
    host: HostOut | None
    split: SplitOut | None
    review: ReviewOut | None


class PlanOut(Model):
    project: int
    steps: tuple[PhaseOut, ...]


class LineupOut(Model):
    project: int | None
    stage: str
    eta_ms: int | None


class DoneOut(Model):
    project: int
    done: tuple[str, ...]
    stuck: str | None


class LastRunOut(Model):
    started_at: str
    ended_at: str
    projects: tuple[DoneOut, ...]


class Sections:
    """The snapshot's sections as one request reads them; `unread` collects the parts asked for that can't be used."""

    def __init__(self, conn: sqlite3.Connection, now: datetime) -> None:
        self.found = sm.read(conn, now)
        self.unread: list[Part] = []

    def get(self, name: str, model: type[S], part: Part) -> S | None:
        section = self.found.get(name)
        if section is not None and not section.stale and isinstance(section.data, model):
            return section.data
        self.missed(part)
        return None

    def missed(self, part: Part) -> None:
        if part not in self.unread:
            self.unread.append(part)


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _meter(meter: sm.Meter | None) -> MeterOut | None:
    return None if meter is None else MeterOut(percent=meter.percent, resets_at=meter.resets_at)


def usage(sections: Sections) -> UsageOut:
    found = sections.get("usage", sm.Usage, "usage")
    if found is None:
        return UsageOut(session=None, week=None, read_at=None)
    built = store.parse_iso(sections.found["usage"].computed_at)
    read_at = None if built is None else _stamp(built - timedelta(minutes=found.age_minutes))
    return UsageOut(session=_meter(found.session), week=_meter(found.weekly), read_at=read_at)


def holding(sections: Sections, paused: bool, runner: read_views.RunnerState) -> HoldingOut:
    """D-166, D-200, D-201, D-224: "now" only while a run goes; a problem never reads as a coming start."""
    if paused:
        return HoldingOut(kind="paused", at=None)
    found = sections.get("next_run", sm.NextRun, "next_run")
    if found is not None and runner.state == "working":
        return HoldingOut(kind="now", at=None)
    if found is not None and runner.state == "idle" and found.at is not None:
        return HoldingOut(kind="until", at=found.at)
    return HoldingOut(kind="unknown", at=None)


def _fill(sections: Sections) -> FillOut | None:
    found = sections.get("fill", sm.FillSection, "fill")
    if found is None:
        return None
    minutes = found.fill.busy_full_min or found.fill.recent_empty_to_full_min
    last = found.fill.last
    run = None
    if last is not None and last.start and last.session_start_pct is not None and last.session_end_pct is not None:
        run = LastFillOut(at=last.start, start_pct=last.session_start_pct, end_pct=last.session_end_pct)
    top_up = found.fillup.at if found.fillup.planned else None
    if minutes is None and run is None and top_up is None:
        return None
    return FillOut(to_full_ms=None if minutes is None else int(minutes * 60_000), last_run=run, top_up_at=top_up)


def _forecast(sections: Sections, next_run: sm.NextRun | None) -> ForecastOut | None:
    """The gate's own numbers of this minute; outside its hours those of the next start's forecast."""
    found = sections.get("threshold", sm.Threshold, "threshold")
    if found is None:
        return None
    week_end = found.now.predicted_end if found.now is not None else None
    threshold = found.now.threshold if found.now is not None else None
    if week_end is None and next_run is not None:
        expected = next_run.expected
        week_end = expected.predicted_end if expected is not None and expected.predicted_end is not None \
            else next_run.predicted_end
    if threshold is None:
        threshold = found.threshold.active
    if week_end is None or threshold is None:
        return None
    return ForecastOut(week_end=week_end, threshold=threshold)


def _context(sections: Sections) -> tuple[ContextOut | None, bool, CacheOut | None]:
    """(the context, there is no chat, the cache)."""
    found = sections.get("context", sm.Context, "context")
    live = None if found is None else found.live
    if live is None:
        return None, found is not None, None
    context = None if live.context is None else ContextOut(
        tokens=live.context, estimated=live.estimated, threshold=live.threshold, amber=live.amber_tokens,
        break_even=live.break_even)
    if (live.cache_expires_at is None or live.reread_cost is None or live.reread_weekly is None
            or live.fresh_cost is None or live.fresh_weekly is None):
        return context, False, None
    return context, False, CacheOut(
        expires_at=live.cache_expires_at, reread_session=live.reread_cost, reread_week=live.reread_weekly,
        reread_amber=live.amber_cost, reread_red=live.red_cost, fresh_session=live.fresh_cost,
        fresh_week=live.fresh_weekly, fresh_estimated=live.fresh_estimated, fresh_amber=live.fresh_amber,
        fresh_red=live.fresh_red, fresh_clears=live.fresh_clears)


def _host(conn: sqlite3.Connection) -> HostOut | None:
    rows = [r for r in store.host_check_rows(conn) if r["status"] != "skip"]
    if not rows:
        return None
    issues = tuple(HostIssueOut(level=r["status"], name=str(r["name"]), detail=str(r["detail"]),
                                fix=str(r["fix"]) or None) for r in rows if r["status"] != "ok")
    return HostOut(ran_at=max(str(r["ran_at"]) for r in rows), total=len(rows), issues=issues)


def _split(sections: Sections) -> SplitOut | None:
    found = sections.get("split", sm.Split, "split")
    share = None if found is None else found.split
    if share is None or share.status != "ok" or share.afclaude_pct_week is None or share.owner_pct_week is None:
        return None
    return SplitOut(afclaude_points=share.afclaude_pct_week, own_points=share.owner_pct_week)


def _review(sections: Sections) -> ReviewOut | None:
    found = sections.get("review", sm.Review, "review")
    if found is None or found.at is None:
        return None
    label = REVIEW_LABELS.get(found.which or "", "Usage review")
    return ReviewOut(at=found.at, label=f"{label}: {found.label}" if found.label else label)


def owner(conn: sqlite3.Connection, sections: Sections) -> OwnerOut:
    next_run = sections.get("next_run", sm.NextRun, "next_run")
    context, no_chat, cache = _context(sections)
    expected = None if next_run is None or next_run.expected is None else next_run.expected.at
    return OwnerOut(
        fill=_fill(sections), forecast=_forecast(sections, next_run), expected_start=expected,
        context=context, no_chat=no_chat, cache=cache, host=_host(conn), split=_split(sections), review=_review(sections))


def _phase_out(phase: read_views.Phase) -> PhaseOut:
    return PhaseOut(id=phase.id, name=phase.name, state=phase.state, eta_ms=phase.eta_ms,
                    subtasks=tuple(SubtaskOut(id=s.id, title=s.title, state=s.state) for s in phase.subtasks))


def plan(conn: sqlite3.Connection, reader: read_views.Reader, sections: Sections, running: bool,
         now: datetime) -> tuple[PlanOut | None, tuple[LineupOut, ...]]:
    """The current project's phases and what comes after it; a project the reader can't see leaves no trace."""
    eta = read_views.etas(conn, now)
    if eta.source.state != "ok":
        sections.missed("eta")
    current = read_views.current_project(conn, running)
    phases: list[read_views.Phase] = []
    if current is not None and read_views.sees(reader, current):
        phases = read_views.project_phases(conn, reader, current, eta)
    _, after = read_views.lineup(read_views.order(conn, reader, eta), current)
    shown = PlanOut(project=current, steps=tuple(map(_phase_out, phases))) if current is not None and phases else None
    return shown, tuple(LineupOut(project=p.project_id, stage=p.name, eta_ms=p.eta_ms) for p in after)


def _line(text: str) -> str:
    first = text.strip().split("\n", 1)[0].strip()
    return first if len(first) <= LINE_MAX else first[:LINE_MAX - 3].rstrip() + "..."


def last_run(conn: sqlite3.Connection, reader: read_views.Reader, sections: Sections) -> LastRunOut | None:
    """Per project of the reader: the stages done while the last run went (the `fill` section's run), and the newest
    thing that stopped in that time and still stands."""
    found = sections.get("fill", sm.FillSection, "last_run")
    last = None if found is None else found.fill.last
    if last is None:
        return None
    start = store.parse_iso(last.start)
    end = store.parse_iso(last.end or sections.found["fill"].computed_at)
    if start is None or end is None:
        return None

    def during(at: object) -> bool:
        when = store.parse_iso(str(at)) if at else None
        return when is not None and start <= when <= end

    done: dict[int, list[str]] = {}
    stuck: dict[int, Mapping[str, object]] = {}
    for task in store.list_tasks(conn):
        project = task["project_id"]
        if project is None or not read_views.sees(reader, project):
            continue
        if task["status"] == "done" and task["kind"] != store.QUESTION_KIND and during(task["done_at"]):
            done.setdefault(project, []).append(_line(str(task["result_summary"] or task["title"])))
        elif task["status"] == "blocked" and during(task["updated_at"]):
            if project not in stuck or str(task["updated_at"]) > str(stuck[project]["updated_at"]):
                stuck[project] = task
    projects = tuple(DoneOut(
        project=p, done=tuple(done.get(p, ())),
        stuck=_line(str(stuck[p]["blocked_question"] or stuck[p]["title"])) if p in stuck else None)
        for p in sorted({*done, *stuck}))
    return LastRunOut(started_at=_stamp(start), ended_at=_stamp(end), projects=projects) if projects else None
