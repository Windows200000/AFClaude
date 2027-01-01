"""Hours (docs/phase6c_plan.md §4.9, §5 S10): the run hours, the next seven nights, the weekly reset, what
Automatic comes to, the owner's usual hours and what each day's last night did. Reading only, for owners
(D-298): the route refuses everyone else.

The week is in the run hours' own zone (`window_tz`, D-446); the nights are instants. Nights are
schedule.windows, the figures the status snapshot's, never worked out a second time; a section that is missing,
old or unreadable gives no value and is named in `unread` (D-235)."""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import schedule
import store
from dashboard import login, read_views, snapshot_models as sm
from dashboard.api_types import Model
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply

# the code defaults of actions.SETTINGS, which the web doesn't import (a test compares)
DEFAULTS: Mapping[str, Any] = {
    "window_days": schedule.Config.every_day().days, "window_tz": schedule.DEFAULT_TZ,
    "session_hours": schedule.DEFAULT_SESSION_HOURS, "usage_model": "pacing", "reserve_threshold": "auto",
    "last_mile_hours": "auto"}
NIGHTS = 7
# the page's scale (views/hoursModel.ts, D-583): a day's row runs from 08:00 to 16:00 of the next day
ROW_FROM = 8 * 60
ROW_TO = 1440 + 16 * 60
ROW_SESSIONS = 4
ROW_SESSION_HOURS = 5
PAST = timedelta(days=7)
PAST_ROWS = 2000                    # keep-alive decisions looked at, newest first
_START = re.compile(r"^window start (window-start-\d{4}-\d{2}-\d{2}(?:-\d{4})?)(?:-s\d+)?[: ]")
# the gate's own words in a HOLD or POSTPONE row (pacing.decide_core, keepalive), and what the page calls them
Why = Literal["week_room", "week_full", "session", "you", "usage", "paused"]
_WHY: tuple[tuple[str, Why], ...] = (
    ("week target reached", "week_full"), ("weekly limit exhausted", "week_full"),
    ("would end above the threshold", "week_room"), ("no room left", "week_room"),
    ("session guard", "session"), ("user active", "you"),
    ("automation is paused", "paused"), ("usage unknown", "usage"), ("stale usage data", "usage"),
    ("usage reading failed", "usage"), ("budget model failed", "usage"), ("activity unknown", "usage"))
DayName = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
Amount = float | Literal["auto"]
DAYS: tuple[DayName, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")      # schedule.DAYS


class DayOut(Model):
    start: int                      # minutes after the row's midnight, ROW_FROM.. (over 1440: the next day)
    n: int


class WeekOut(Model):
    mon: DayOut | None
    tue: DayOut | None
    wed: DayOut | None
    thu: DayOut | None
    fri: DayOut | None
    sat: DayOut | None
    sun: DayOut | None


class OffPageOut(Model):
    """A stored window the page's rows can't show."""
    day: DayName                    # the weekday it starts on
    start: str                      # HH:MM in `zone`
    n: int


class NightOut(Model):
    day: DayName                    # the weekday it starts on
    sessions: int
    start: str                      # ISO 8601 UTC, as all of these
    end: str
    session_starts: tuple[str, ...]


class ErrorOut(Model):
    """The forecast's back-calculated error (D-141), in % of a week."""
    status: str                     # ok | preliminary | insufficient_data | stale | failed | unavailable
    rmse: float | None
    n: int | None


class FiguresOut(Model):
    kept: int | None                # % of the week Automatic keeps free
    last_hours: float | None        # hours Automatic's last stretch lasts now
    full_session_pct: float | None  # weekly % of one full session
    error: ErrorOut | None


class SpanOut(Model):
    """A stretch of one weekday, in minutes after its midnight."""
    begin: int
    end: int


class UsualOut(Model):
    mon: tuple[SpanOut, ...]
    tue: tuple[SpanOut, ...]
    wed: tuple[SpanOut, ...]
    thu: tuple[SpanOut, ...]
    fri: tuple[SpanOut, ...]
    sat: tuple[SpanOut, ...]
    sun: tuple[SpanOut, ...]


class NightDidOut(Model):
    """What a weekday's last night did."""
    day: DayName                    # the row
    started: bool
    why: Why | None                 # of a night without a start; null: no reason the page words
    steps: int | None               # stages done while a started night went; null: not known
    projects: tuple[str, ...]       # their projects


class HoursResponse(Model):
    """GET /api/v1/hours."""
    zone: str
    week: WeekOut
    off_page: tuple[OffPageOut, ...]
    session_hours: float
    usage_model: str
    paused: bool
    kept: Amount                    # % of the week the owner keeps, or "auto"
    last_hours: Amount
    figures: FiguresOut
    usual: UsualOut | None          # null: not known yet, or `unread`
    week_resets_at: str | None
    nights: tuple[NightOut, ...]
    past: tuple[NightDidOut, ...]
    unread: tuple[Literal["usage", "threshold", "usual"], ...]


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _setting(conn: sqlite3.Connection, key: str) -> Any:
    row = store.get_setting_row(conn, key)
    return DEFAULTS[key] if row is None or row["value"] is None else row["value"]


def _config(conn: sqlite3.Connection) -> schedule.Config:
    """The schedule settings; one that can't be used is an error, never the default in its place (D-235)."""
    days, hours, zone = (_setting(conn, key) for key in ("window_days", "session_hours", "window_tz"))
    try:
        cfg = schedule.Config(dict(days), float(hours), str(zone))
        ZoneInfo(cfg.tz)
        for day in schedule.DAYS:
            window = cfg.days[day]
            if window is not None:
                int(window["n"]), _minutes(window["start"])
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError) as e:
        raise ApiError(503, "unavailable", "the run hours' settings can't be read") from e
    return cfg


def _minutes(start: object) -> int:
    hour, minute = str(start).split(":")
    return int(hour) * 60 + int(minute)


def _week(cfg: schedule.Config) -> tuple[WeekOut, tuple[OffPageOut, ...]]:
    """The stored windows in the page's rows: one that begins before 08:00 is on the row of the day before."""
    rows: dict[str, DayOut] = {}
    off: list[OffPageOut] = []
    found = [(i, day, w) for i, day in enumerate(DAYS) if (w := cfg.days.get(day))]
    # a row's own window first: the one carried over from the next day is what gives way
    for i, day, window in sorted(found, key=lambda x: _minutes(x[2]["start"]) < ROW_FROM):
        start, n = _minutes(window["start"]), int(window["n"])
        row = day
        if start < ROW_FROM:
            row, start = DAYS[i - 1], start + 1440
        if (cfg.session_hours != ROW_SESSION_HOURS or n > ROW_SESSIONS
                or start > ROW_TO - n * ROW_SESSION_HOURS * 60 or row in rows):
            off.append(OffPageOut(day=day, start=str(window["start"]), n=n))
        else:
            rows[row] = DayOut(start=start, n=n)
    return (WeekOut(**{day: rows.get(day) for day in DAYS}),
            tuple(sorted(off, key=lambda o: DAYS.index(o.day))))


def _nights(cfg: schedule.Config, now: datetime) -> tuple[NightOut, ...]:
    """The next nights with their instants (N x 5 h absolute, D-148: right also where the clocks change);
    the one going now is the first."""
    found = schedule.windows(now, now + timedelta(days=NIGHTS + 2), cfg)[:NIGHTS]
    return tuple(NightOut(day=DAYS[schedule.DAYS.index(w.day)], sessions=w.sessions, start=_stamp(w.start), end=_stamp(w.end),
                          session_starts=tuple(_stamp(s) for s in w.session_starts())) for w in found)


def _past(conn: sqlite3.Connection, cfg: schedule.Config, now: datetime) -> tuple[NightDidOut, ...]:
    """Per row, what the latest night of the last seven days did: the keep-alive's decisions at its
    session-window starts (run_log). The night going now isn't over and isn't told."""
    nights: dict[str, list[tuple[datetime, str, str]]] = {}
    for row in store.run_log(conn, "keepalive", PAST_ROWS):
        found = _START.match(str(row["reason"] or ""))
        at = store.parse_iso(str(row["ts"]))
        if found and at is not None and now - PAST - timedelta(days=1) < at <= now:
            nights.setdefault(found[1], []).append((at, str(row["decision"]), str(row["reason"])))
    current = schedule.current_window(now, cfg)
    latest: dict[str, list[tuple[datetime, str, str]]] = {}
    for rows in sorted((sorted(r) for r in nights.values()), key=lambda r: r[0][0]):
        first = rows[0][0]
        if first <= now - PAST or (current is not None and first >= current.start):
            continue
        # before 08:00 it is still the row of the day before
        local = first.astimezone(cfg.zone) - timedelta(minutes=ROW_FROM)
        latest[DAYS[local.weekday()]] = rows
    names = {p["id"]: str(p["name"]) for p in store.list_projects(conn)}
    tasks = store.list_tasks(conn) if latest else []
    out = []
    for day in DAYS:
        rows_of = latest.get(day)
        if rows_of is None:
            continue
        fired = [at for at, decision, _ in rows_of if decision == "FIRE"]
        why: Why | None = None
        steps: int | None = None
        projects: tuple[str, ...] = ()
        if fired:
            window = schedule.current_window(rows_of[0][0], cfg)
            if window is not None:         # the hours were changed since: when it ended isn't known
                done = [t for t in tasks if t["status"] == "done" and t["kind"] != store.QUESTION_KIND
                        and (at := store.parse_iso(str(t["done_at"] or ""))) is not None
                        and fired[0] <= at <= window.end]
                steps = len(done)
                projects = tuple(sorted({names[t["project_id"]] for t in done if t["project_id"] in names}))
        else:
            held = [reason for _, decision, reason in rows_of if decision in ("HOLD", "POSTPONE")]
            why = next((code for words, code in _WHY if held and words in held[-1]), None)
        out.append(NightDidOut(day=day, started=bool(fired), why=why, steps=steps, projects=projects))
    return tuple(out)


def _usual(found: sm.Section_ | None, zone: str) -> tuple[UsualOut | None, bool]:
    """-> (the usual hours or None, whether the section could be used). Hours counted in another zone than the
    run hours' (it was just changed) can't be laid over the week."""
    if not isinstance(found, sm.Usual) or found.zone != zone:
        return None, False
    if found.usual is None:
        return None, True
    try:
        spans = {day: tuple(SpanOut(begin=a, end=b) for a, b in found.usual[day]) for day in schedule.DAYS}
    except (KeyError, ValueError):
        return None, False
    return UsualOut(**spans), True


def build(conn: sqlite3.Connection, now: datetime) -> HoursResponse:
    cfg = _config(conn)
    sections = sm.read(conn, now)

    def data(name: str) -> sm.Section_ | None:
        section = sections.get(name)
        return None if section is None or section.stale else section.data

    unread: list[Literal["usage", "threshold", "usual"]] = []
    usage, threshold = data("usage"), data("threshold")
    resets_at: str | None = None
    last_auto: float | None = None
    if isinstance(usage, sm.Usage):
        last_auto = usage.budget.last_mile_auto_h
        reset = store.parse_iso(usage.weekly.resets_at) if usage.weekly and usage.weekly.resets_at else None
        resets_at = _stamp(reset) if reset is not None and reset > now else None
    if last_auto is None or resets_at is None:
        unread.append("usage")
    kept_auto: int | None = None
    full: float | None = None
    error: ErrorOut | None = None
    if isinstance(threshold, sm.Threshold):
        default = threshold.threshold.dynamic_default
        kept_auto = None if default is None else round(100 - default)
        full = threshold.full_session_cost.value
        miss = threshold.model_error
        error = None if miss is None else ErrorOut(status=miss.status, rmse=miss.rmse, n=miss.n)
    if kept_auto is None:
        unread.append("threshold")
    usual, usual_read = _usual(data("usual"), cfg.tz)
    if not usual_read:
        unread.append("usual")
    reserve = _setting(conn, "reserve_threshold")
    last = _setting(conn, "last_mile_hours")
    week, off = _week(cfg)
    return HoursResponse(
        zone=cfg.tz, week=week, off_page=off, session_hours=cfg.session_hours,
        usage_model=str(_setting(conn, "usage_model")), paused=read_views.pause(conn) is not None,
        # the stored threshold is the weekly % a night may fill to; the page says what stays free of it
        kept="auto" if reserve == "auto" else 100 - float(reserve),
        last_hours="auto" if last == "auto" else float(last),
        figures=FiguresOut(kept=kept_auto, last_hours=last_auto, full_session_pct=full, error=error),
        usual=usual, week_resets_at=resets_at, nights=_nights(cfg, now), past=_past(conn, cfg, now),
        unread=tuple(unread))


async def hours(call: Call) -> Reply:
    now = datetime.now(timezone.utc)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, now)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("hours", "GET", "/api/v1/hours", "session", None, HoursResponse, hours,
             "The run hours, the next seven nights, the weekly reset and what Automatic comes to. Owners only."),
)
