#!/usr/bin/env python3
"""Stage ETAs (owner decision D-213): when each open project stage is predicted to be done,
cumulative (this stage in 3 days, the next in 4, the one after in 6, ...).

The owner's formula (D-213 addendum): "Since data from user usage prediction can be used, the only
thing that needs to be estimated is how many sessions it needs. Then you can just run: sessions
required/(total available-user usage)".

    sessions required   per stage (a task of the task store = a stage of its project), in execution
                        order (store.TASK_ORDER_SQL: priority level, project rank, stage_seq), from
                        1. the stage's own estimate: tasks.estimated_sessions (actions.py task.edit /
                           task.update, MCP afclaude_update_task, tasks.py edit --sessions; the
                           task-manager may set it, D-185; the stage-ETA review tunes it),
                        2. else the default from history: the median session windows per finished
                           stage (AFClaude's runs in data/afclaude_runs.jsonl, run_metrics, and the
                           owner's design chats (D-264/D-266: a stage's cost = run + design-chat usage
                           within its started..done window; pacing.design_intervals, weekly % / the
                           full session's weekly %), each spread over the stages that were in
                           progress at the time), once at least MIN_HISTORY stages have a measurement,
                        3. else FALLBACK_SESSIONS (one full session window per stage).
                        The history default is scaled by the stage share too (below): it spreads all of
                        AFClaude's usage over the stages, and the capacity counts only the stage share.
                        A stage with an agreed date (tasks.agreed, `tasks.py edit ID --agreed`) shows
                        that date instead of an estimate, and the stages after it count from its end.
    available capacity  the running week from the usage prediction (also with a week goal, D-681); from
                        the next weekly reset on, by default (CAPACITY_FROM = "measured", D-691), what
                        AFClaude really got in past weeks (below). For the running week:
                        AFClaude's session windows as the night gate would actually allow them
                        (D-141, D-202/D-203, D-020), with pacing's forecast of the user's use (the
                        same prediction the gate uses; pacing.py is reused, not duplicated): every
                        session-window start of the night windows (schedule.py) until the weekly
                        reset passes iff weekly % then (now + the user's forecast use until then +
                        AFClaude's runs before it) + its cost + the user's forecast until the reset
                        <= the reserve threshold (no forecast: the straight line); then the last
                        stretch fills what is left (100 - weekly % - the user's forecast during it)
                        in its slot starts; later weeks the same from 0%. A session window's
                        weekly cost = ratio x 100 (limit_ratio.preferred_ratio via pacing).
                        A stored week goal (D-681, week_goal.Aim) changes the running week only: up to
                        the goal's time its nights and last stretch aim there, then at the reset, both up
                        to its top and with the threshold lowered by the reserve (D-682), as pacing does.
                        Design chats (D-266, D-325): the gate's forecast is the user's other use +
                        the owner's design chats (pacing.forecast_gate, as the live gate), and the
                        design chats are AFClaude work too: their steady weekly amount (D-264,
                        pacing.forecast_design: the cleaned measure, the same function the gate
                        uses) / the full session's weekly % is capacity, one "design" slot per day.
                        CAPACITY_FROM = "measured" replaces this from the next weekly reset on by the
                        mean weekly % of AFClaude's runs + design chats (pacing.afclaude_weeks) over
                        the last CAPACITY_WEEKS measured closed weeks without the highest and the
                        lowest one (one extreme week doesn't rule), one "measured" slot per day. Weeks
                        that overlap an abnormal period (D-693, e.g. a usage promotion: data in
                        abnormal_periods.json in the data directory, abnormal_periods()) are left out
                        and older ones fill the eight. With fewer than MIN_CAPACITY_WEEKS such weeks it
                        stays the forecast's. "forecast" = the prediction for every week (D-213).
    ETA                 the stages' cumulative sessions laid onto those slots in order: stage k is
                        done in the slot where the capacity reaches the sum of stages 1..k.
    stage share         (D-264, 25.10. ETA review: capacity all counted as stage work fell the ETA
                        from 176 d to 41.5 d with zero stages closed, because D-266 counted design
                        chats as capacity (0.22 -> 0.84 sessions/day); the review measured only
                        ~45-50% of that week's usage went into stages, the rest into live fixes and
                        task-manager overhead). The task-manager decided (recorded under D-264):
                        capacity = measured sessions/day x the measured stage share. gather() reads
                        that share from the stage_share setting (default 45%, the review's own
                        figure), the same way a stage's own estimated_sessions is review-tuned: there
                        is no clean per-stage time log to compute it from automatically (most stages
                        have no started/done events, several run in parallel with non-stage work, and
                        the review's figure itself came from reading what the week's usage actually
                        went into, not from task_events). stage_share()/active_stage_windows() still
                        measure the trailing-window overlap of runs+design-chat intervals with each
                        stage's started..done (or started..now) window, as a number for the review to
                        weigh (`--share`), the same role usage_split()/--split has for design chats
                        (D-221) -- tried as the live measure instead of the setting, it saturates near
                        100% whenever more than one stage is in progress at once (the normal case),
                        since an open stage's window reaches to "now" and so overlaps almost
                        everything since it started, regardless of what that usage actually was.

Summary rate (the tooltip): sessions/day = the capacity of the week after the next reset / 7, next to
the owner's formula as written: (100 - user usage) / the weekly % of one session window, with user
usage = the gate's forecast of the other use (D-266; with a measured week: 100 - that week);
both are scaled by the stage share (D-264) to the capacity that actually goes into stages.

predict() is pure (stages + Gate in, a JSON-ready dict out). gather() reads the live inputs
(the task store, pacing's ratio/forecast/threshold, the schedule settings, the run history).
record() appends one prediction per day to the DB (stage_eta_log; telemetry.py), score() compares the logged
predictions with when the stages were really done (the rare stage-ETA review, prompts/
stage_eta_review.md, run by the monthly usage review: D-142 analogue, it tunes the estimates only).
Phase 2c (telemetry.py): each logged prediction also goes into the DB table stage_eta_log
(dual-write); --score reads the live log from the DB once it is imported.

    python3 stage_eta.py [--db PATH]            the current prediction (JSON)
    python3 stage_eta.py --score [--db PATH]    the logged predictions vs the real completions
    python3 stage_eta.py --split                the weekly % per usage cycle in three categories (D-221)
    python3 stage_eta.py --share                the trailing-window stage-share measurement for the review (D-264)
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import sys
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, cast
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import schedule  # noqa: E402
import store  # noqa: E402
import telemetry  # noqa: E402
import week_goal  # noqa: E402

UTC = timezone.utc
WEEK = timedelta(days=7)
DAY = timedelta(days=1)
FALLBACK_SESSIONS = 1.0     # session windows per stage without an estimate or enough history
CAPACITY_FROM = "measured"  # later weeks' capacity: "measured" (D-691, past weeks) | "forecast" (D-213)
CAPACITY_WEEKS = 8          # measured closed weeks the capacity of later weeks is averaged over
MIN_CAPACITY_WEEKS = 4      # fewer measured weeks: the forecast's capacity for every week
HISTORY_WEEKS = 26          # the usage samples read for the design chats and the measured weeks
BERLIN = ZoneInfo("Europe/Berlin")
MIN_HISTORY = 3             # measured finished stages before the history default is used
MIN_WINDOW = timedelta(minutes=30)   # a shorter started..done window (closed at once) has no measurement:
                                     # one 15-min design-chat sample would be its whole "cost"
MAX_WEEKS = 26              # horizon: a stage beyond it is "?" (unknown)
STAGE_SHARE_WINDOW = timedelta(days=14)   # trailing window the stage share is measured over (D-264)
MIN_SHARE_SESSIONS = 2.0    # --share: below this much measured runs+design usage, the number isn't meaningful
EPS = 1e-9
DATA_DIR = store.import_dir()     # AFCLAUDE_DATA, no default (D-180): importing this module needs it
LOG_FILE = os.path.join(DATA_DIR, "stage_eta_log.jsonl")
RUNS_FILE = os.path.join(DATA_DIR, "afclaude_runs.jsonl")
PERIODS_FILE = os.path.join(DATA_DIR, "abnormal_periods.json")    # D-693: weeks that are no measure
# D-394/D-395: a finishing stage counts as done here: it is not remaining work, so it is left out of OPEN
# (no estimate, no ETA of its own, not in a phase's ETA)
OPEN = ("pending", "in_progress", "blocked")
KINDS = ("task",)           # questions and backlog projects are not worked as stages

Forecast = Callable[[datetime, datetime], float]   # the user's (other) forecast weekly % in [a, b)


@dataclass(frozen=True)
class Stage:
    id: int
    title: str
    project: Optional[str] = None
    status: str = "pending"
    estimated: Optional[float] = None     # tasks.estimated_sessions
    agreed: Optional[tuple[datetime, datetime]] = None      # tasks.agreed (from, to): replaces the estimate's date


@dataclass(frozen=True)
class Gate:
    """What the night gate sees (pacing.decide's inputs): the weekly % now and its reset, the
    session/weekly ratio, the reserve threshold (resolved to a %), the user's forecast of the
    other use (None = the straight line), the schedule, the last-stretch setting and
    pacing_min_gap; the live session window (its % and reset) if one is open; design_week = the
    design chats' steady weekly % (D-264/D-266: in the gate's forecast and AFClaude capacity) and
    design_forecast = pacing's forecast of them (None: design_week spread evenly).
    aim = what the running week is paced toward (pacing's, D-681; None or one without a goal: the reset).
    sources = where each input came from (the tooltip)."""
    weekly_pct: Optional[float]
    resets_at: Optional[datetime]
    ratio: float
    threshold: float
    forecast: Optional[Forecast]
    sched: schedule.Config
    lm_setting: str | float = "auto"
    min_gap: float = 1.0
    session_pct: Optional[float] = None
    session_resets_at: Optional[datetime] = None
    sources: Mapping[str, str] = field(default_factory=dict)
    design_week: float = 0.0
    design_forecast: Optional[Forecast] = None
    sprint_target: Optional[float] = None      # an open sprint: the weekly % it runs this week up to (D-403)
    sprint_project: Optional[str] = None       # its project: the "sprint" slots serve only that one's stages
    measured_week: Optional[float] = None      # AFClaude's real weekly %, robustly averaged: later weeks' capacity
    measured_weeks: int = 0                    # the closed weeks behind it
    aim: Optional[week_goal.Aim] = None        # a stored week goal: for the running week only


@dataclass(frozen=True)
class Slot:
    """AFClaude capacity: `sessions` session windows (<= 1) starting at `at`."""
    at: datetime
    sessions: float
    kind: str        # night | last_stretch | design | sprint | measured


# ------------------------------------------------------------------ pacing (reused, not duplicated)

def _last_mile_hours(weekly_pct: float, ratio: float, setting: str | float, quota: float = 100.0) -> float:
    import pacing
    fn = cast(Callable[[float, float, Any, float], float], pacing.last_mile_hours)
    return float(fn(weekly_pct, ratio, setting, quota))


def _full_session_cost(ratio: float) -> float:
    import pacing
    return float(cast(Callable[[float], float], pacing.full_session_cost)(ratio))


def _no_usage(a: datetime, b: datetime) -> float:
    return 0.0


def _design(g: Gate, a: datetime, b: datetime) -> float:
    """The design chats' forecast weekly % in [a, b) (pacing.forecast_design, D-325; without it the
    steady amount design_week spread evenly)."""
    if g.design_forecast is not None:
        return g.design_forecast(a, b)
    return g.design_week * max((b - a) / WEEK, 0.0)


def gate_forecast(g: Gate) -> Forecast:
    """What the night gate adds (pacing.forecast_gate, D-325): the user's other use + the design chats."""
    fc = g.forecast or _no_usage
    return lambda a, b: fc(a, b) + _design(g, a, b)


# ------------------------------------------------------------------ estimates

def robust_week(pcts: Sequence[float]) -> tuple[Optional[float], int]:
    """(the mean of the last CAPACITY_WEEKS weekly % without the highest and the lowest, their number);
    the mean is None below MIN_CAPACITY_WEEKS."""
    last = sorted(pcts[-CAPACITY_WEEKS:])
    if len(last) < MIN_CAPACITY_WEEKS:
        return None, len(last)
    return statistics.fmean(last[1:-1]), len(last)


def abnormal_periods(path: Optional[str] = None) -> list[tuple[datetime, datetime, str]]:
    """The periods whose usage is no measure of a normal week (D-693): a JSON list of {start, end,
    reason} with ISO times. No file: none. Anything else wrong raises (D-235)."""
    path = path or PERIODS_FILE
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
    except FileNotFoundError:
        return []
    if not isinstance(rows, list):
        raise ValueError(f"{path}: not a list of periods")
    out = []
    for r in rows:
        r = r if isinstance(r, dict) else {}
        a, b, why = _ts(r.get("start")), _ts(r.get("end")), r.get("reason")
        if a is None or b is None or b <= a or not isinstance(why, str):
            raise ValueError(f"{path}: a period needs start < end (ISO times) and a reason")
        out.append((a, b, why))
    return out


def normal_weeks(weeks: Sequence[tuple[datetime, float]],
                 periods: Sequence[tuple[datetime, datetime, str]]) -> tuple[list[float], list[str]]:
    """(the weekly % of the weeks, given by their reset, that overlap no abnormal period, in order;
    the reasons of the periods that took one out)."""
    keep: list[float] = []
    why: list[str] = []
    for reset, pct in weeks:
        hit = [r for a, b, r in periods if a < reset and b > reset - WEEK]
        if not hit:
            keep.append(pct)
        why += [r for r in hit if r not in why]
    return keep, why


def history_default(done: Sequence[tuple[datetime, datetime]],
                    runs: Sequence[tuple[datetime, datetime, float]]) -> tuple[Optional[float], int]:
    """Median session windows per finished stage. done = (started, done) per finished stage; runs =
    (start, end, session windows used) per AFClaude run (session % / 100) and per design-chat
    interval (D-264: weekly % / the full session's weekly %). A span's sessions are split evenly
    over the finished stages whose [started, done] overlaps it; a stage nothing overlapped, or one
    started and done within MIN_WINDOW, has no measurement. -> (median | None below MIN_HISTORY, n)."""
    per = [0.0] * len(done)
    for r0, r1, used in runs:
        if used <= 0:
            continue
        hit = [i for i, (a, b) in enumerate(done) if a <= r1 and b >= r0 and b - a >= MIN_WINDOW]
        for i in hit:
            per[i] += used / len(hit)
    measured = [x for x in per if x > 0]
    if len(measured) < MIN_HISTORY:
        return None, len(measured)
    return float(statistics.median(measured)), len(measured)


def stage_share(windows: Sequence[tuple[datetime, datetime]],
                runs: Sequence[tuple[datetime, datetime, float]],
                window_start: datetime, window_end: datetime) -> tuple[Optional[float], float, float]:
    """The measured share of AFClaude usage that went into stage work (D-264, 25.10. ETA review):
    of `runs` (AFClaude runs + design-chat intervals, the same list history_default() takes) within
    [window_start, window_end), the part that overlaps some stage's active window (`windows`:
    started..done for a finished stage, started..now for one still open, from task_events) vs. the
    total. A run/design interval only partly inside [window_start, window_end) counts its
    overlapping share of `used`. -> (share, staged sessions, total sessions); share is None below
    MIN_SHARE_SESSIONS of total measured usage (too little data: the caller falls back to the
    stage_share setting)."""
    staged = total = 0.0
    for r0, r1, used in runs:
        a, b = max(r0, window_start), min(r1, window_end)
        if b <= a or used <= 0:
            continue
        span = (r1 - r0).total_seconds()
        amt = used * ((b - a).total_seconds() / span if span > 0 else 1.0)
        total += amt
        if any(s0 < b and s1 > a for s0, s1 in windows):
            staged += amt
    if total < MIN_SHARE_SESSIONS:
        return None, staged, total
    return staged / total, staged, total


def sessions_for(stages: Sequence[Stage], default: Optional[float]) -> list[tuple[Stage, float, str]]:
    """(stage, sessions required, source): its own estimate, else the history default, else
    FALLBACK_SESSIONS."""
    out = []
    for s in stages:
        if s.estimated is not None and s.estimated >= 0:
            out.append((s, float(s.estimated), "estimate"))
        elif default is not None:
            out.append((s, default, "history"))
        else:
            out.append((s, FALLBACK_SESSIONS, "fallback"))
    return out


# ------------------------------------------------------------------ capacity (the night gate)

def _sprint_week(g: Gate, target: float, t0: datetime, w0: float, reset: datetime, fc: Forecast) -> list[Slot]:
    """The rest of a week an open sprint fills (D-403, sprint plan §3.7): every session window from t0, back to back and
    whatever the schedule says, until the week is at `target` % or resets."""
    full = _full_session_cost(g.ratio)
    cost, nxt = full, t0 + g.sched.session
    if g.session_pct is not None and g.session_resets_at is not None and g.session_resets_at > t0:
        cost, nxt = g.ratio * max(100.0 - g.session_pct, 0.0), g.session_resets_at     # the open window's rest
    out: list[Slot] = []
    used, at = 0.0, t0
    while at < reset and full > 0:
        room = target - (w0 + fc(t0, at) + used)
        if room <= EPS:
            break
        x = min(cost, room)
        if x > EPS:
            out.append(Slot(at, x / full, "sprint"))
            used += x
        at, nxt, cost = nxt, nxt + g.sched.session, full
    return out


def _week(g: Gate, t0: datetime, w0: float, reset: datetime, fc: Forecast, live: bool) -> list[Slot]:
    """AFClaude's slots in [t0, reset) with the week at w0 % at t0; this week (live) under an open sprint: the
    sprint's (_sprint_week), the night gate doesn't decide then. An extra reset is not predicted. Before a week goal
    (g.aim) first the way to the goal, then on to the reset with what the week is at by then."""
    if live and g.sprint_target is not None:
        return _sprint_week(g, g.sprint_target, t0, w0, reset, fc)
    A = g.aim if live and g.aim is not None and g.aim.active else week_goal.Aim(reset, 100.0, 0.0, "none", reset)
    if A.phase != "before" or not t0 < A.aim < reset:
        return _way(g, t0, w0, reset, fc, live, replace(A.after(), aim=reset), t0)
    out = _way(g, t0, w0, reset, fc, live, A, t0)
    w = w0 + fc(t0, A.aim) + sum(s.sessions for s in out) * _full_session_cost(g.ratio)
    # a session window that starts right at the goal belongs to the way after it
    return out + _way(g, A.aim, w, reset, fc, live, A.after(), A.aim - timedelta(microseconds=1))


def _way(g: Gate, t0: datetime, w0: float, reset: datetime, fc: Forecast, live: bool, A: week_goal.Aim,
         first: datetime) -> list[Slot]:
    """AFClaude's slots from t0 (w0 %) to A.aim, up to A's top: the nights the gate lets run (the session-window starts
    after `first`), then the last stretch."""
    if w0 >= A.limit:
        return []
    full = _full_session_cost(g.ratio)
    thr = max(g.threshold - A.reserve_pct, 0.0) if A.reserve_pct else g.threshold

    def nights(lm: datetime) -> tuple[list[Slot], float]:
        out, used = [], 0.0
        for s, win in schedule.session_slots(first, lm, g.sched):
            ws = w0 + fc(t0, s) + used
            if ws >= A.limit:
                break
            cost = full
            if live and g.session_pct is not None and g.session_resets_at is not None and g.session_resets_at > s:
                cost = g.ratio * max(100.0 - g.session_pct, 0.0)
            cost = min(cost, A.limit - ws)
            if g.forecast is not None:
                ok = ws + cost + fc(s, A.aim) <= thr
            else:   # pacing's straight line: threshold x the elapsed share of the way at the window end
                start, end = reset - WEEK, min(win.end, A.aim)
                ok = ws + cost <= thr * (min(max((end - start) / (A.aim - start), 0.0), 1.0) if A.aim > start else 1.0)
            if ok and cost > g.min_gap:
                out.append(Slot(s, cost / full, "night"))
                used += cost
        return out, used

    # the last stretch's length depends on the week at its start, which the nights before it change
    h = _last_mile_hours(w0, g.ratio, g.lm_setting, A.quota)
    for _ in range(4):
        lm = max(A.aim - timedelta(hours=h), t0) if h > 0 else A.aim
        night, used = nights(lm)
        h2 = _last_mile_hours(min(w0 + fc(t0, lm) + used, 100.0), g.ratio, g.lm_setting, A.quota)
        if h2 == h:
            break
        h = h2
    lm = max(A.aim - timedelta(hours=h), t0) if h > 0 else A.aim
    night, used = nights(lm)
    out = list(night)
    if h > 0:
        left = max(A.limit - (w0 + fc(t0, lm) + used) - fc(lm, A.aim), 0.0) / full
        at = lm
        while left > EPS and at < A.aim:
            x = min(1.0, left)
            out.append(Slot(at, x, "last_stretch"))
            left -= x
            at += g.sched.session
    return out


def capacity_slots(g: Gate, now: datetime, until: datetime) -> list[Slot]:
    """AFClaude's predicted session windows from now until `until`, week by week (the current week
    from the weekly % now, later weeks from 0%), plus the design chats' (D-266): their steady
    weekly % as one "design" slot at the end of each day from now. With a measured week
    (g.measured_week) this is the current week only, and from its reset on one "measured" slot per
    day (runs and design chats together). Sorted by time. [] if the weekly usage is unknown or stale."""
    if g.weekly_pct is None or g.resets_at is None or g.resets_at <= now:
        return []
    fc = gate_forecast(g)
    out: list[Slot] = []
    t0, w0, reset, live = now, float(g.weekly_pct), g.resets_at, True
    gated = until if g.measured_week is None else min(until, g.resets_at)
    while t0 < gated:
        out += _week(g, t0, w0, reset, fc, live)
        t0, w0, reset, live = reset, 0.0, reset + WEEK, False
    full = _full_session_cost(g.ratio)
    if g.design_week > EPS and full > 0:
        day = g.design_week / 7.0 / full
        at = now + DAY
        while at < gated:
            out.append(Slot(at, day, "design"))
            at += DAY
    if g.measured_week is not None and g.measured_week > EPS and full > 0:
        day = g.measured_week / 7.0 / full
        at = g.resets_at + DAY / 2          # mid-day: seven of them lie in every week after the reset
        while at < until:
            out.append(Slot(at, day, "measured"))
            at += DAY
    return sorted((s for s in out if s.at < until), key=lambda s: s.at)


# ------------------------------------------------------------------ prediction

def eta_label(days: Optional[float]) -> str:
    """'~3 d' ('<1 d' below a day), '?' unknown."""
    if days is None:
        return "?"
    if days < 1:
        return "<1 d"
    return f"~{round(days)} d"


def agreed_label(start: datetime, end: datetime) -> str:
    """An agreed date in Berlin days: '24.12.', '24.\u201328.12.', '28.12.\u20132.1.'."""
    a, b = start.astimezone(BERLIN).date(), end.astimezone(BERLIN).date()
    last = f"{b.day}.{b.month}."
    if a == b:
        return last
    first = f"{a.day}." if (a.year, a.month) == (b.year, b.month) else f"{a.day}.{a.month}."
    return f"{first}\u2013{last}"


def _iso(t: Optional[datetime]) -> Optional[str]:
    return t.astimezone(UTC).isoformat(timespec="minutes").replace("+00:00", "Z") if t is not None else None


def _r(x: Optional[float], k: int = 2) -> Optional[float]:
    return round(x, k) if x is not None else None


def _pour(slots: Sequence[Slot], left: list[float], need: float, own: bool, session: timedelta) -> Optional[datetime]:
    """Take `need` sessions out of the earliest capacity `left` that serves the stage (an open sprint's slots: its own
    project's stages only, `own`). -> when the stage is done, None: not within the slots."""
    for i, s in enumerate(slots):
        x = min(left[i], need) if own or s.kind != "sprint" else 0.0
        if x <= EPS:
            continue
        left[i] -= x
        need -= x
        if need <= EPS:
            return s.at + (s.sessions - left[i]) * session
    return None


def predict(stages: Sequence[Stage], g: Gate, now: datetime, default: Optional[float] = None,
            default_info: str = "", max_weeks: int = MAX_WEEKS, share: float = 1.0,
            share_info: str = "") -> dict[str, Any]:
    """The cumulative ETA of each open stage (in the given order). `share` (D-264) scales AFClaude's
    capacity down to the part of it that goes into stage work (default 1.0: every session counts, as
    before stage_share was built). A stage with an agreed date is done at its end, whatever the
    capacity says, and the stages after it take capacity from then on. -> {status ok|unknown, reason, stages: [{id, title, project,
    status, sessions, source, cum_sessions, done_at, eta_days, eta, this_week}], assumptions: {...}}."""
    req = sessions_for(stages, default)
    total = sum(x for _, x, _ in req)
    full = _full_session_cost(g.ratio)
    fc = g.forecast or _no_usage          # the user's other use (D-266)
    srcs = {k: sum(1 for st, _, s in req if s == k and st.agreed is None) for k in ("estimate", "history", "fallback")}
    if any(st.agreed is not None for st, _, _ in req):
        srcs["agreed"] = sum(1 for st, _, _ in req if st.agreed is not None)
    a: dict[str, Any] = {
        "sessions_total": _r(total), "ratio": _r(g.ratio, 4), "full_session_cost": _r(full, 1),
        "threshold": _r(g.threshold, 1), "default_sessions": _r(default) if default is not None else None,
        "fallback_sessions": FALLBACK_SESSIONS, "default_info": default_info, "estimate_sources": srcs,
        "order": "execution order: priority level, project rank, stage", "sources": dict(g.sources),
        "sessions_per_day": None, "gate_sessions_per_week": None, "formula_sessions_per_week": None,
        "this_week_sessions": None, "user_forecast_week": None,
        "design_forecast_week": _r(g.design_week, 1), "design_sessions_per_week": None,
        "night_sessions_per_week": None, "stage_share": _r(share, 3), "stage_share_info": share_info,
        "capacity": "forecast" if g.measured_week is None else "measured",
        "measured_week": _r(g.measured_week, 1), "measured_weeks": g.measured_weeks}
    out: dict[str, Any] = {"status": "ok", "reason": None, "now": _iso(now), "stages": [], "assumptions": a}
    unknown = g.weekly_pct is None or g.resets_at is None or g.resets_at <= now
    slots: list[Slot] = []
    if not unknown and g.resets_at is not None:
        typ0 = g.resets_at
        slots = capacity_slots(g, now, max(now + max_weeks * WEEK, typ0 + WEEK + timedelta(seconds=1)))
        slots = [Slot(s.at, s.sessions * share, s.kind) for s in slots]     # D-264: the stage share only
        week = sum(s.sessions for s in slots if typ0 <= s.at < typ0 + WEEK)
        design = sum(s.sessions for s in slots if typ0 <= s.at < typ0 + WEEK and s.kind == "design")
        user = fc(typ0, typ0 + WEEK) if g.forecast is not None else None
        usage = 100.0 - g.measured_week if g.measured_week is not None else (user or 0.0)   # D-213's "user usage"
        a.update(this_week_sessions=_r(sum(s.sessions for s in slots if s.at < typ0)),
                 gate_sessions_per_week=_r(week), sessions_per_day=_r(week / 7, 3),
                 user_forecast_week=_r(user, 1),
                 formula_sessions_per_week=_r(max(100.0 - usage, 0.0) / full * share) if full > 0 else None)
        if g.measured_week is None:
            a.update(design_sessions_per_week=_r(design), night_sessions_per_week=_r(week - design))
        slots = [s for s in slots if s.at < now + max_weeks * WEEK]
        if week <= EPS:
            out.update(status="unknown", reason="no AFClaude capacity in a typical week (the night gate passes "
                                                "no session window and nothing is left for the last stretch)"
                       if g.measured_week is None else "AFClaude got no usage in the measured weeks")
    else:
        out.update(status="unknown", reason="weekly usage unknown or stale (no reset time)")
    cum = 0.0
    left = [sl.sessions for sl in slots]        # _pour takes each stage's sessions out of it
    done: Optional[datetime] = None
    prev: Optional[datetime] = now              # the stage before: a stage that needs nothing is done with it
    for s, x, src in req:
        cum += x
        label: Optional[str] = None
        if s.agreed is not None:                # the agreed date stands, later stages count from its end
            start, end = s.agreed
            done, label = max(end, now), agreed_label(start, end) + (" overdue" if end < now else "")
            left = [0.0 if sl.at < done else rest for sl, rest in zip(slots, left)]
            src, prev = "agreed", done
        elif unknown:
            done = None
        else:
            own = g.sprint_project is None or s.project == g.sprint_project      # not every slot serves every stage (D-403)
            if cum <= EPS or (g.sprint_project is not None and x <= EPS):
                done = now
            elif x <= EPS:
                done = prev
            else:
                done = _pour(slots, left, x, own, g.sched.session)
            prev = done
        days = (done - now) / DAY if done is not None else None
        out["stages"].append({
            "id": s.id, "title": s.title, "project": s.project, "status": s.status, "sessions": _r(x),
            "source": src, "cum_sessions": _r(cum), "done_at": _iso(done), "eta_days": _r(days, 1),
            "eta": label or eta_label(days),
            "this_week": bool(done is not None and g.resets_at is not None and done <= g.resets_at)})
    return out


def group_eta(result: Mapping[str, Any], ids: Iterable[int]) -> Optional[dict[str, Any]]:
    """The ETA of a group of stages (a dashboard phase): when its last open stage is done.
    None if none of `ids` is open; eta '?' if any of them is unknown."""
    by = {st["id"]: st for st in result.get("stages", [])}
    mine = [by[i] for i in ids if i in by]
    if not mine:
        return None
    if any(st["eta_days"] is None for st in mine):
        return {"eta_days": None, "eta": "?", "done_at": None, "sessions": _r(sum(st["sessions"] for st in mine))}
    last = max(mine, key=lambda st: float(st["eta_days"]))
    return {"eta_days": last["eta_days"], "eta": last["eta"], "done_at": last["done_at"],
            "sessions": _r(sum(st["sessions"] for st in mine))}


def assumptions_text(result: Mapping[str, Any]) -> str:
    """One tooltip line: the rate, capacity and estimate sources behind the ETAs."""
    a = result.get("assumptions") or {}
    if result.get("status") != "ok":
        return f"ETA unknown: {result.get('reason')}"
    src = a.get("estimate_sources") or {}
    d = a.get("default_sessions")
    share = a.get("stage_share")
    share_pct = round(share * 100) if isinstance(share, (int, float)) else None
    if a.get("capacity") == "measured":
        left_out = (a.get("sources") or {}).get("left_out")
        cap = (f"ETA = cumulative sessions / AFClaude capacity x stage share (D-264), capacity from the MEASURED "
               f"weeks: from the next weekly "
               f"reset on {a.get('gate_sessions_per_week')} session windows/week ({a.get('sessions_per_day')}/day) = "
               f"what AFClaude really got, {a.get('measured_week')}% of the week (runs + design chats; mean of the "
               f"last {a.get('measured_weeks')} closed weeks without the highest and lowest"
               f"{'; ' + left_out if left_out else ''}), of which {share_pct}% "
               f"goes to stage work ({a.get('stage_share_info')}); this week {a.get('this_week_sessions')} left, as the "
               f"night gate allows (other user forecast {a.get('user_forecast_week')}%). ")
    else:
        note = (a.get("sources") or {}).get("capacity")     # why not the measured weeks, if they were asked for
        cap = (f"ETA = cumulative sessions / AFClaude capacity (D-213) x stage share (D-264), capacity from the "
               f"usage FORECAST{f' ({note})' if note else ''}: "
               f"~{a.get('sessions_per_day')} session windows/day already counts only the {share_pct}% of usage "
               f"that goes to stage work ({a.get('stage_share_info')}) "
               f"({a.get('gate_sessions_per_week')}/week: {a.get('night_sessions_per_week')} the night gate + last stretch "
               f"allow + {a.get('design_sessions_per_week')} design chats ({a.get('design_forecast_week')}%/week, cleaned, D-266/D-325); "
               f"owner's formula (100 - other user forecast {a.get('user_forecast_week')}%) / {a.get('full_session_cost')}% per session "
               f"x stage share = {a.get('formula_sessions_per_week')}/week; this week {a.get('this_week_sessions')} left). ")
    return (cap + f"Ratio {a.get('ratio')}, threshold {a.get('threshold')}%. Estimates: {src.get('estimate', 0)} set, "
            f"{src.get('history', 0)} history{f' ({d})' if d is not None else ''}, {src.get('fallback', 0)} fallback ({a.get('fallback_sessions')} "
            f"session/stage){', ' + str(src['agreed']) + ' with an agreed date' if src.get('agreed') else ''}; "
            f"{a.get('sessions_total')} sessions open.")


# ------------------------------------------------------------------ log + score (the rare review)

def record(result: Mapping[str, Any], path: Optional[str] = None, now: Optional[datetime] = None) -> bool:
    """Append the prediction to the stage-ETA log (the DB for the live path, D-161), at most once
    per UTC day. -> written."""
    path = path or LOG_FILE
    now = now or datetime.now(UTC)
    day = now.astimezone(UTC).date().isoformat()
    last = None
    try:   # the DB for the live path (telemetry.lines: rows from today on), else the side file
        for ln in telemetry.lines(path, since=day):
            if ln.strip():
                last = ln
    except OSError:
        pass
    if last is not None:
        try:
            if str(json.loads(last).get("at", ""))[:10] == day:
                return False
        except (ValueError, AttributeError):
            pass
    a = result.get("assumptions") or {}
    row = {"at": _iso(now), "status": result.get("status"), "sessions_per_day": a.get("sessions_per_day"),
           "default_sessions": a.get("default_sessions"),
           "stages": [{k: st.get(k) for k in ("id", "sessions", "source", "cum_sessions", "done_at", "eta_days")}
                      for st in result.get("stages", [])]}
    line = json.dumps(row, separators=(",", ":"))
    return telemetry.record("stage_eta.prediction", line, path, actor="runner:quickview")   # the DB (live path)


def _ts(x: object) -> Optional[datetime]:
    if not isinstance(x, str) or not x:
        return None
    try:
        t = datetime.fromisoformat(x.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def score(log_rows: Iterable[Mapping[str, Any]], done: Mapping[int, datetime],
          now: Optional[datetime] = None) -> dict[str, Any]:
    """Logged predictions vs reality. done = {stage id: when it was done}. Per prediction of a
    stage that is done now: error = actual - predicted (days; > 0 = later than predicted); a
    stage still open past its predicted time counts as overdue. -> {n, bias_days, mae_days,
    overdue, per_stage: {id: {n, bias_days}}}."""
    now = now or datetime.now(UTC)
    errs: list[float] = []
    per: dict[int, list[float]] = {}
    overdue = 0
    for row in log_rows:
        for st in row.get("stages") or []:
            p = _ts(st.get("done_at"))
            if p is None:
                continue
            sid = st.get("id")
            if isinstance(sid, int) and sid in done:
                e = (done[sid] - p) / DAY
                errs.append(e)
                per.setdefault(sid, []).append(e)
            elif p < now:
                overdue += 1
    return {"n": len(errs), "bias_days": _r(statistics.fmean(errs), 2) if errs else None,
            "mae_days": _r(statistics.fmean(abs(e) for e in errs), 2) if errs else None, "overdue": overdue,
            "per_stage": {k: {"n": len(v), "bias_days": _r(statistics.fmean(v), 2)} for k, v in per.items()}}


def usage_split(samples: Iterable[Mapping[str, Any]],
                runs: Sequence[tuple[datetime, datetime, float]]) -> dict[str, dict[str, float]]:
    """The weekly % per usage cycle (keyed by its reset date) in three categories (D-221, a
    measurement for the review; the forecast and the capacity use pacing's equivalent split,
    pacing.design_intervals, D-266): "run" = the sample interval
    overlaps an AFClaude run, "design" = AFClaude sessions' own activity outside runs (the owner's
    task-manager chats; AFClaude usage, D-266), "other" = other sessions on this host plus usage with no
    host activity (other devices). A mixed interval is split by own vs other weighted tokens.
    Samples without a weekly_pct_delta (before the token split existed) are skipped. The first
    reading after a one-off weekly reset (limit_ratio.reset_events, §3.5 of
    docs/usage_split_plan.md; the sampler has no delta for it) counts as a rise from 0, as in
    pacing.cycle_totals."""
    import limit_ratio
    samples = list(samples)
    events = cast(Callable[[list[Mapping[str, Any]]], list[dict[str, Any]]], limit_ratio.reset_events)(samples)
    restart = {_ts(e.get("at")): float(e["to_pct"]) for e in events if e.get("meter") == "weekly"}
    out: dict[str, dict[str, float]] = {}
    for s in samples:
        t = _ts(s.get("at"))
        d = restart.get(t, s.get("weekly_pct_delta"))
        if not isinstance(d, (int, float)) or isinstance(d, bool) or t is None:
            continue
        since = _ts(s.get("since")) or t - timedelta(minutes=15)
        u = s.get("usage") or {}
        reset = str(((u.get("weekly") or {}).get("resets_at") or "?"))[:10]
        c = out.setdefault(reset, {"run": 0.0, "design": 0.0, "other": 0.0})
        own, oth = float(s.get("own_w_tokens") or 0), float(s.get("other_w_tokens") or 0)
        if any(since <= r1 and t >= r0 for r0, r1, _ in runs):
            c["run"] += d
        elif own + oth <= 0:
            c["other"] += d
        else:
            c["design"] += d * own / (own + oth)
            c["other"] += d * oth / (own + oth)
    return {k: {c: round(v, 1) for c, v in out[k].items()} for k in sorted(out)}


# ------------------------------------------------------------------ live inputs (I/O)

def open_stages(conn: sqlite3.Connection) -> list[Stage]:
    """Every open stage (task), in execution order (store.list_tasks)."""
    import store
    return [Stage(int(t["id"]), str(t["title"] or ""), t.get("project"), str(t["status"]),
                  float(t["estimated_sessions"]) if t.get("estimated_sessions") is not None else None,
                  store.agreed_span(t.get("agreed")))
            for t in store.list_tasks(conn, status=OPEN) if t["kind"] in KINDS]


def done_stages(conn: sqlite3.Connection) -> list[tuple[int, datetime, datetime]]:
    """(id, first started, done) of every finished stage that has both times. A stage that went finishing
    (D-394/D-395) ends at its last finishing event: the wait after it is no work (a resume in between counts)."""
    rows = conn.execute("SELECT t.id, t.done_at, MIN(e.ts), "
                        "(SELECT MAX(f.ts) FROM task_events f WHERE f.task_id = t.id AND f.event = 'finishing') "
                        "FROM tasks t JOIN task_events e ON e.task_id = t.id "
                        "AND e.event = 'started' WHERE t.status = 'done' AND t.kind = 'task' GROUP BY t.id")
    out = []
    for tid, d, s, fin in rows:
        a, b = _ts(s), _ts(fin) or _ts(d)
        if a is not None and b is not None:
            out.append((int(tid), a, b))
    return out


def active_stage_windows(conn: sqlite3.Connection, now: datetime) -> list[tuple[datetime, datetime]]:
    """(started, done-or-now) of every stage (task) that has a 'started' event, whatever its current
    status: a finished stage's real window, one still in progress up to `now`. Feeds stage_share()
    (D-264): it overlaps these against the runs+design-chat intervals history_default() also uses,
    since there is no clean per-stage time log (D-213's own note: most stages have no started/done
    events at all)."""
    rows = conn.execute("SELECT t.id, t.status, t.done_at, MIN(e.ts), "
                        "(SELECT MAX(f.ts) FROM task_events f WHERE f.task_id = t.id AND f.event = 'finishing') "
                        "FROM tasks t JOIN task_events e "
                        "ON e.task_id = t.id AND e.event = 'started' WHERE t.kind = 'task' GROUP BY t.id")
    out = []
    for _tid, status, d, s, fin in rows:
        a = _ts(s)
        if a is None:
            continue
        # a finishing stage (D-394) is built: its window ends when it went finishing, the wait after is no work
        b = _ts(d) if status == "done" else (_ts(fin) if status == "finishing" else None) or now
        if b is not None and b > a:
            out.append((a, b))
    return out


def run_sessions(path: Optional[str] = None) -> list[tuple[datetime, datetime, float]]:
    """(start, end, session windows used) per AFClaude run (run_metrics rows); the end is the end of
    the run's work (work_end, D-310; a row from before it: its end), as pacing's split counts it. A run
    started in chat is one of them (D-417), so design_sessions() leaves it out. Runs of different sessions
    can overlap, and the meter is the account's: what a run used while an earlier one was still going is in
    that one's session_delta already, so it counts only from there on (its trajectory's reading then)."""
    import run_metrics
    rows = cast(Callable[[Optional[str]], list[dict[str, Any]]], run_metrics.read_rows)(path or RUNS_FILE)
    out = []
    counted: Optional[datetime] = None      # the meter is counted up to here
    for r in sorted(rows, key=lambda r: str(r.get("start") or "")):
        a, b, d = _ts(r.get("start")), _ts(r.get("work_end") or r.get("end")), r.get("session_delta")
        if a is None or b is None or not isinstance(d, (int, float)) or isinstance(d, bool):
            continue
        end, used = _ts(r.get("end")) or b, float(d)
        if counted is not None and a < counted:
            if end <= counted:
                if b > counted:      # its own tail goes on alone: run time, nothing left to count
                    out.append((counted, b, 0.0))
                continue
            at_start = float(r.get("session_start_pct") or 0.0)
            before = [p for m, p, _ in r.get("trajectory") or () if p is not None and a + timedelta(minutes=m) <= counted]
            used, a = max(used - (max(before, default=at_start) - at_start), 0.0), counted
        counted = end
        out.append((a, max(a, b), used / 100.0))
    return out


def gate_inputs(usage: Optional[Mapping[str, Any]], now: datetime) -> Gate:
    """The night gate's inputs now, as pacing.decide() reads them (ratio, forecast, threshold,
    settings). usage = a keepalive usage dict ({weekly: {percent, resets_at}, session: ...})."""
    import afclaude_config
    import pacing
    w = dict((usage or {}).get("weekly") or {})
    s = dict((usage or {}).get("session") or {})
    ratio, rsrc = cast(Callable[[], tuple[float, str]], pacing.ratio_info)()
    rates, fsrc = cast(Callable[..., tuple[Optional[list[float]], str]], pacing.profile)(None, now)
    fu = cast(Callable[[Optional[list[float]], datetime, datetime], float], pacing.forecast_user)
    fd = cast(Callable[[Optional[list[float]], datetime, datetime], float], pacing.forecast_design)
    fc: Optional[Forecast] = None if rates is None else (lambda a, b: float(fu(rates, a, b)))
    dfc: Optional[Forecast] = None if rates is None else (lambda a, b: float(fd(rates, a, b)))
    setting, tsrc = afclaude_config.reserve_threshold_setting()
    thr, thr_src = cast(Callable[[float, Any], tuple[float, str]], pacing.threshold_for)(ratio, setting)
    params, _ = cast(Callable[[], tuple[dict[str, Any], str]], pacing.load_params)()
    reset = _ts(w.get("resets_at")) if isinstance(w.get("resets_at"), str) else w.get("resets_at")
    sreset = _ts(s.get("resets_at")) if isinstance(s.get("resets_at"), str) else s.get("resets_at")
    wp, sp = w.get("percent"), s.get("percent")
    aim: Optional[week_goal.Aim] = None if reset is None else afclaude_config.week_aim(reset, now, ratio)     # D-681
    sources = {"ratio": rsrc, "forecast": fsrc, "threshold": thr_src if setting == "auto" else tsrc}
    if aim is not None and aim.active and aim.goal is not None:
        sources["goal"] = (f"this week is filled up to {aim.top:g}%"
                           + (f" by {week_goal.time_words(aim.goal, BERLIN)}" if aim.phase == "before" else "")
                           + (f", {aim.held:g}% stays free until the weekly reset" if aim.held else ""))
    return Gate(float(wp) if isinstance(wp, (int, float)) else None, reset, ratio, thr, fc, schedule.load(),
                afclaude_config.last_mile_setting(), float(params.get("min_gap", 1.0)),
                float(sp) if isinstance(sp, (int, float)) else None, sreset,
                sources, float(getattr(rates, "design_week", 0.0) or 0.0), dfc, aim=aim)


def sample_rows(now: datetime) -> list[dict[str, Any]]:
    """The usage samples of the last HISTORY_WEEKS (pacing.fit_rows; its forecast reads fewer). [] when
    nothing was ever sampled (the gate's model then, as the tooltip says)."""
    import pacing
    try:
        return cast(Callable[..., list[dict[str, Any]]], pacing.fit_rows)(now, HISTORY_WEEKS)
    except FileNotFoundError:
        return []


def design_sessions(ratio: float, run_ends: bool = False,
                    now: Optional[datetime] = None) -> list[tuple[datetime, datetime, float]]:
    """(start, end, session windows) of the owner's design chats per sample interval (D-264/D-266:
    pacing.design_intervals over the samples, weekly % / the full session's weekly %). run_ends:
    the runs end at their end, not their work's end (D-310): for the capacity (gather, --share),
    whose run part is each run's session_delta up to its end, so the work after it stays measured
    here instead of lost."""
    import pacing
    full = _full_session_cost(ratio)
    rows = sample_rows(now or datetime.now(UTC))     # all weeks a stage may lie in, not a byte tail
    runs = cast(Callable[[], list[dict[str, Any]]], pacing.run_rows)()
    if run_ends:
        runs = [{k: v for k, v in r.items() if k not in ("work_end", "work_ongoing")} for r in runs]
    iv = cast(Callable[..., list[tuple[datetime, datetime, float]]], pacing.design_intervals)(
        rows, cast(Callable[[], list[datetime]], pacing.fire_times)(), runs)
    return [(a, b, d / full) for a, b, d in iv if d > 0] if full > 0 else []


def gather(conn: sqlite3.Connection, usage: Optional[Mapping[str, Any]], now: Optional[datetime] = None,
           runs_path: Optional[str] = None) -> dict[str, Any]:
    """predict() with the live inputs (read-only). The stage share (D-264) comes from the
    stage_share setting, not stage_share() here: tried as the live measure, it saturates near
    100% once more than one stage is in progress at a time (the normal case -- the review's own
    5.10. note: "the stage work ran over five stages in parallel"), because an open stage's window
    runs to `now` and so overlaps almost everything since it started, whatever that usage actually
    was. That is the same reason the review's ~45% figure came from a manual read of what the week
    went into (live fixes vs. stages), not from task_events. stage_share()/active_stage_windows()
    stay as the trailing-window measurement for the review to weigh against its own read (--share),
    the same role usage_split()/--split already has for design chats (D-221); the review tunes the
    setting (like tasks.estimated_sessions) when its own figure moves."""
    import afclaude_config
    now = now or datetime.now(UTC)
    try:
        runs = run_sessions(runs_path)
    except Exception:   # noqa: BLE001 - no run history: the fallback
        runs = []
    g = gate_inputs(usage, now)
    sp = store.open_sprint(conn)
    # while its project is paused the sprint doesn't act and holds nothing back (D-422): the normal plan then
    if sp is not None and not (store.get_project_pause(conn, int(sp["project_id"])) or {}).get("paused"):
        target = float(g.aim.top if g.aim is not None else afclaude_config.last_stretch_target())     # D-683
        name = str((store.get_project(conn, int(sp["project_id"])) or {})["name"])
        g = replace(g, sprint_target=target, sprint_project=name, sources={**g.sources, "sprint":
                    f"a sprint of {name} is open: every session window back to back until the week is at "
                    f"{target:g}%, for its stages only"})
    if CAPACITY_FROM == "measured":
        import pacing
        weeks = cast(Callable[..., list[tuple[datetime, float]]], pacing.afclaude_weeks)(
            sample_rows(now), cast(Callable[[], list[datetime]], pacing.fire_times)(), now,
            cast(Callable[[], list[dict[str, Any]]], pacing.run_rows)())
        pcts, why = normal_weeks(weeks, abnormal_periods())
        measured, m = robust_week(pcts)
        src = dict(g.sources)
        if why:
            src["left_out"] = f"{len(weeks) - len(pcts)} abnormal week(s) left out ({', '.join(why)})"
        if measured is None:
            src["capacity"] = f"only {m} measured weeks < {MIN_CAPACITY_WEEKS}"
        g = replace(g, measured_week=measured, measured_weeks=m, sources=src)
    elif CAPACITY_FROM != "forecast":
        raise ValueError(f"CAPACITY_FROM must be 'forecast' or 'measured', got {CAPACITY_FROM!r}")
    share = float(afclaude_config.setting("stage_share")) / 100.0
    # the history default splits all of AFClaude's usage over the stages: the stage share of it, as the capacity
    default, n = history_default([(a, b) for _, a, b in done_stages(conn)],
                                 [(a, b, used * share) for a, b, used in runs + design_sessions(g.ratio, run_ends=True, now=now)])
    info = (f"median of {n} measured finished stages (runs + design chats, stage share of it, D-264)"
            if default is not None else
            f"{n} measured finished stage(s) < {MIN_HISTORY}: fallback {FALLBACK_SESSIONS:g} session/stage")
    share_info = f"{share:.0%} (setting stage_share, D-264: the review's own figure, see --share)"
    return predict(open_stages(conn), g, now, default, info, share=share, share_info=share_info)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Stage ETAs (D-213)")
    ap.add_argument("--db", help="SQLite file (default: store.DB_PATH)")
    ap.add_argument("--score", action="store_true", help="score the logged predictions")
    ap.add_argument("--split", action="store_true", help="weekly %% per cycle: run / design / other (D-221)")
    ap.add_argument("--share", action="store_true", help="trailing-window stage-share measurement for the "
                    "review (D-264); not what gather() uses (see its docstring)")
    args = ap.parse_args(argv)
    import store
    conn = store.connect(args.db or store.DB_PATH)
    try:
        if args.split:
            print(json.dumps(usage_split([json.loads(ln) for ln in telemetry.rows("usage.sample") if ln.strip()], run_sessions()), indent=1))
        elif args.share:
            import pacing
            now = datetime.now(UTC)
            ratio, _ = cast(Callable[[], tuple[float, str]], pacing.ratio_info)()
            all_usage = run_sessions() + design_sessions(ratio, run_ends=True)
            share, staged, measured = stage_share(active_stage_windows(conn, now), all_usage,
                                                  now - STAGE_SHARE_WINDOW, now)
            print(json.dumps({"share": _r(share, 3), "staged_sessions": _r(staged), "measured_sessions": _r(measured),
                              "window_days": STAGE_SHARE_WINDOW.days, "min_share_sessions": MIN_SHARE_SESSIONS},
                             indent=1))
        elif args.score:
            rows = []
            try:
                rows = [json.loads(ln) for ln in telemetry.lines(LOG_FILE) if ln.strip()]
            except OSError:
                pass
            done = {i: b for i, _, b in done_stages(conn)}
            for tid, d in conn.execute("SELECT id, done_at FROM tasks WHERE status='done'"):
                t = _ts(d)
                if t is not None:
                    done.setdefault(int(tid), t)
            print(json.dumps(score(rows, done), indent=1))
        else:
            import keepalive
            u = cast(Callable[[], Optional[dict[str, Any]]], keepalive.read_usage_cache)()
            print(json.dumps(gather(conn, u), indent=1, default=str))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
