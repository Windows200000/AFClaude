#!/usr/bin/env python3
"""AFClaude watches a run's pace (D-698, docs/pace_watch_plan.md). mypy --strict.

After each usage reading of a run (every 5 minutes, keepalive.pace_watch_tick) assess() compares the pace the target
needs (the session % still to go / the time left) with the real one (the rise over the last SPAN), and step() decides
whether the run's session is told ONE line: on track to fill early, on track not to fill, near the target (the workers
still running bring it there, D-478), target reached, or the time to fill up before the reset (D-412). A state is told
once; again only after another one held in between, and not within GAP of the last line. A missing or old reading says
nothing. Pure: readings, the run's workers and the record of what was told go in, a Pace and a line come out;
keepalive.py gathers and stores, take() (the two hooks) hands a stored line over.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Optional

UTC = timezone.utc
SPAN = timedelta(minutes=30)            # the real pace: the rise over this long (every span from 10 to 60 min misses the
#                                         next half hour by the same ~10 %/h, 14 days of runs)
MIN_SPAN = timedelta(minutes=20)        # a shorter look back could be one jump of the whole-% meter: no pace yet
HOLD = timedelta(minutes=10)            # a state counts once it held this long (three readings)
GAP = timedelta(minutes=45)             # between two lines about the pace (near, reached and the fill-up wait for nothing)
CACHE_HOUR = timedelta(hours=1)         # full earlier than this before the window's end: the prompt cache runs out (D-275)
SHORT_MIN = 10.0                        # session % missing at the end that are worth a line (the fill-up takes the rest)
MORE = 10.0                             # "early" needs a pace this many session %/h above the needed one (SPAN's error)
NEAR = 2.0                              # without workers: near the target from here on ("a couple of percent", D-477)
CARRY = 3.0                             # session % a running worker still adds after the stop, until enough is measured
CARRY_MIN, CARRY_LAST, CARRY_MAX = 5, 20, 15.0      # measured from so many settled moments, the last ones; the most it holds back
FILL_EARLIEST = timedelta(minutes=40)   # D-412: never fill up earlier than this before the reset
FILL_LEAST = timedelta(minutes=15)      # nor later: a worker's work (median 12 min) has to land before the reset
FINAL = 99.0                            # D-412: the top of the fill-up
LATE = timedelta(minutes=10)            # so close to the end nothing started now still counts: no line about the pace
FRESH = timedelta(minutes=20)           # an older reading says nothing (the sampler reads every 15 minutes)
PACE_KINDS = ("early", "short")
STATE_WORDS = {"early": "on track to fill too early", "short": "on track not to fill", "near": "near the target",
               "reached": "target reached", "fill": "fill up before the reset", "ok": "fits",
               "unknown": "no pace yet (too few readings)"}
WAKE_AFTER = timedelta(minutes=4)       # an idle session is woken when no hook took the line until the next reading
PREFIX = "AFClaude pace: "
LINES = "pace_lines"                    # the keep-alive state's part that holds a line until a hook hands it over
LINE_SQL = "SELECT payload FROM runner_state WHERE component = 'keepalive' AND path = ?"


@dataclass(frozen=True)
class Reading:
    """One usage reading: when, the session %, when that session window resets."""
    at: datetime
    pct: float
    reset: datetime


@dataclass(frozen=True)
class Goal:
    """What is filled: to `target` session % by `end`; the run stops at `limit` (the target, or more when a week's goal lies
    behind this window's end: `target` is then this window's share). Where the week decides (the last stretch, a date set
    for a full week, the week's top), `week` is (weekly % now, weekly % wanted), `ratio` the weekly % of one session %.
    A session's target rises to FINAL for the fill-up, which starts at `fill_from` (None: no fill-up)."""
    target: float
    limit: float
    end: datetime
    week: Optional[tuple[float, float]] = None
    ratio: float = 0.0
    fill_from: Optional[datetime] = None


@dataclass(frozen=True)
class Pace:
    """assess(): `state` is early, short, near, reached, fill, ok, or unknown (too few readings for a pace)."""
    state: str
    pct: float
    goal: Goal
    rate: Optional[float]               # session %/h, real
    need: float                         # session %/h the target takes
    workers: int
    carry: float                        # session % the running workers still add
    full_at: Optional[datetime]         # when the target is reached at the real pace
    at_end: Optional[float]             # the session % at the end at the real pace


def fill_from(reset: datetime, pct: float, rate: float, factor: float) -> datetime:
    """D-412: when the fill-up to FINAL starts: as long before the reset as the rest takes at the measured pace (x factor,
    D-212), between FILL_EARLIEST and FILL_LEAST before it."""
    need = timedelta(hours=max(FINAL - pct, 0.0) / rate) * factor if rate > 0 else FILL_EARLIEST
    return reset - max(min(need, FILL_EARLIEST), FILL_LEAST)


def real_rate(readings: Sequence[Reading], now: datetime, since: Optional[datetime] = None) -> Optional[float]:
    """The session %/h over the last SPAN of this session window and this run (`since`), None for less than MIN_SPAN."""
    if not readings:
        return None
    last = readings[-1]
    lo = max(now - SPAN - timedelta(minutes=2), since or datetime.min.replace(tzinfo=UTC))
    part = [r for r in readings if r.at >= lo and abs(r.reset - last.reset) < timedelta(minutes=5) and r.pct <= last.pct]
    if not part or last.at - part[0].at < MIN_SPAN:
        return None
    return (last.pct - part[0].pct) / ((last.at - part[0].at).total_seconds() / 3600)


def carry_per_worker(workers: Sequence[tuple[datetime, Optional[datetime]]], readings: Sequence[Reading]) -> tuple[float, int]:
    """-> (session % a running worker still adds after the last one was started, moments measured). A moment: a start
    after which no other came until every worker running then had ended; the rise until then / their number. The value
    that was enough for three of the CARRY_LAST last moments in four; CARRY with fewer than CARRY_MIN."""
    done = sorted((a, b) for a, b in workers if b is not None)
    rises: list[float] = []
    for i, (at, _) in enumerate(done):
        running = [b for a, b in done[:i + 1] if b > at]
        settled = max(running, default=at)
        if not running or (i + 1 < len(done) and done[i + 1][0] < settled) or settled - at < timedelta(minutes=3):
            continue
        before = [r for r in readings if at - timedelta(minutes=10) <= r.at <= at + timedelta(minutes=5)]
        after = [r for r in readings if settled <= r.at <= settled + timedelta(minutes=12)]
        if before and after and abs(before[-1].reset - after[0].reset) < timedelta(minutes=5):
            rises.append(max(after[0].pct - before[-1].pct, 0.0) / len(running))
    import statistics       # not at the top: a hook loads this file at every tool call
    last = rises[-CARRY_LAST:]
    return (statistics.quantiles(last, n=4)[2] if len(last) >= CARRY_MIN else CARRY), len(last)


def assess(*, now: datetime, readings: Sequence[Reading], goal: Goal, workers: int, per_worker: float,
           since: Optional[datetime] = None) -> Pace:
    """The run's pace at `now` toward `goal`; the last reading is the current one."""
    pct = readings[-1].pct
    hours = max((goal.end - now).total_seconds() / 3600, 0.0)
    left, rest = goal.target - pct, goal.limit - pct
    rate = real_rate(readings, now, since)
    carry = min(workers * per_worker, CARRY_MAX)
    need = left / hours if left > 0 and hours > 0 else 0.0
    full_at = now + timedelta(hours=left / rate) if rate and left > 0 else None
    at_end = min(pct + rate * hours, 100.0) if rate is not None else None

    def pace(state: str) -> Pace:
        return Pace(state, pct, goal, rate, need, workers, carry, full_at, at_end)
    filling = goal.fill_from is not None and now >= goal.fill_from
    if rest <= 0:
        return pace("reached")
    if filling and rest >= NEAR:
        return pace("fill")
    if rest <= max(carry, NEAR if goal.week is None else 0.0):
        return pace("near")
    if rate is None:
        return pace("unknown")
    if goal.end - now <= LATE:
        return pace("ok")
    if full_at is not None and full_at < goal.end - CACHE_HOUR and rate - need >= MORE:
        return pace("early")
    missing = left - rate * hours
    if missing >= (SHORT_MIN if goal.week is None else min(SHORT_MIN, 1.0 / goal.ratio if goal.ratio > 0 else SHORT_MIN)):
        return pace("short")
    return pace("ok")


def step(told: Optional[Mapping[str, Any]], p: Pace, now: datetime) -> tuple[dict[str, Any], Optional[str]]:
    """One reading further -> (the new record, the kind to tell now or None). The record: `window` (the goal's end: a new one
    starts anew), `state` and `since` (the state going on), `held` (the last one that held HOLD), `at` (the last line),
    `once` (what is told only once per window)."""
    window = p.goal.end.replace(second=0, microsecond=0).isoformat()
    rec: dict[str, Any] = dict(told) if told and told.get("window") == window else \
        {"window": window, "state": None, "since": now.isoformat(), "held": None, "at": (told or {}).get("at"), "once": []}
    if p.state == "unknown":
        return rec, None
    if p.state != rec["state"]:
        rec.update(state=p.state, since=now.isoformat())
    wait = HOLD if p.state in (*PACE_KINDS, "ok") else timedelta(0)
    if p.state == rec["held"] or now - datetime.fromisoformat(rec["since"]) < wait - timedelta(minutes=1):
        return rec, None
    if p.state == "ok":
        rec["held"] = "ok"
        return rec, None
    last = datetime.fromisoformat(rec["at"]) if rec.get("at") else None
    if p.state in PACE_KINDS and last is not None and now - last < GAP:
        return rec, None                        # not held yet: told when the gap is over, if it still holds then
    rec["held"] = p.state
    if p.state in rec["once"] or p.state == "fill" and not {"near", "reached"} & set(rec["once"]):
        return rec, None                        # the fill-up: only where the run was held back at the stop before
    if p.state not in PACE_KINDS:
        rec["once"] = [*rec["once"], p.state]
    rec["at"] = now.isoformat()
    return rec, p.state


def needed(pct: float, target: float, hours: float) -> float:
    """The session %/h from `pct` to `target` in `hours`."""
    return (target - pct) / hours


def _hm(t: datetime, tz: tzinfo) -> str:
    return f"{t.astimezone(tz):%H:%M}"


def numbers(p: Pace, tz: tzinfo) -> str:
    """The pace in one phrase: what a line, `keepalive.py --decide` and usage_report.py all show."""
    g = p.goal
    out = f"session {p.pct:.0f}%"
    if g.week is not None:
        out += f", week {g.week[0]:.0f}% of {g.week[1]:g}%, until {_hm(g.end, tz)}"
    else:
        out += f" of {g.target:g}%, until {_hm(g.end, tz)}"
    if p.state != "reached":
        out += f"; needs {p.need:.0f} session %/h"
    if p.rate is not None:
        out += f"{',' if p.state != 'reached' else ';'} runs at {p.rate:.0f}"
        if p.state == "early" and p.full_at is not None:
            out += f" (full about {_hm(p.full_at, tz)})"
        elif p.state == "short" and p.at_end is not None:
            out += f" (about {p.at_end:.0f}% at the end)"
    if p.workers:
        out += f"; {p.workers} running worker{'s' if p.workers > 1 else ''} will add about {p.carry:.0f}%"
    return out


def fields(p: Pace, tz: tzinfo) -> dict[str, str]:
    """The variables of the prompts pace_<state>.md. `fill`: when the fill-up starts, `over`: the running workers would pass
    the top, each "" when it doesn't apply."""
    f = p.goal.fill_from
    fill = f" AFClaude tells you when the fill-up to {FINAL:g}% begins (about {_hm(f, tz)})." if f is not None and p.goal.limit < FINAL else ""
    over = " The running workers would fill the session window: have them commit and stop in time." \
        if p.workers and p.goal.week is None and p.pct + p.carry >= 100 else ""
    return {"numbers": numbers(p, tz), "fill": fill, "over": over, "end": _hm(p.goal.end, tz), "final": f"{FINAL:g}"}


def take(session: Optional[str], db: Optional[str], busy: float, now: Optional[datetime] = None) -> str:
    """The line waiting for `session`, taken once: it is deleted before it is returned ("" for none, and past its window's
    end). Stdlib only while none waits; a database that is locked raises (the hooks' callers decide)."""
    if not session or db is None:
        return ""
    path = json.dumps([LINES, session])
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=min(busy, 0.1))
    try:
        row = ro.execute(LINE_SQL, (path,)).fetchone()
    finally:
        ro.close()
    if row is None:
        return ""
    line = json.loads(row[0])
    if datetime.fromisoformat(line["until"]) <= (now or datetime.now(UTC)):
        return ""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import actions
    import store
    with store.quick_waits(busy):
        conn = store.connect(db)
        try:
            taken = actions.state_save(conn, "keepalive", {}, base={path: row[0]}, actor="runner:hook", via="runner")["deleted"]
        finally:
            conn.close()
    return str(line["text"]) if taken else ""
