"""sprint.py: the pure parts of sprint mode (docs/sprint_plan.md; D-403, D-404, D-402, D-399, D-405).

A sprint is the owner's run-until-the-week-is-full mode for one project's task-manager: the runner keeps it
warm and resumes it after a session reset (S2), and a stored row (store.SPRINTS_SCHEMA) says when it ends (S3).
This module holds what needs no I/O, so the later steps (the planner, the job, the end rules, the display)
share one reading of the rules and test them on synthetic readings:

    stop_pct_at(now, session_reset, stop, final)   the session % at which no new load starts (§3.3): the
                                                   sprint stop, rising to the final stop in the last 40
                                                   minutes before the session reset (D-399, D-412)
    status_line(...)                               the one line the start / resume message, every ping and
                                                   `keepalive.py --decide` carry (§3.3)
    end_decision(row, cur, prev, target)           what the end rules of §3.6 say on a usage reading, for
                                                   both modes (D-404): continue | end | week_full (extra-reset:
                                                   the week is full, wait for the owner's extra reset) |
                                                   extra_reset_seen (back to open for phase 2)

Nothing here reads a clock, the database or the usage meters: the caller passes the readings (`Reading`, from
`fresh_usage`'s shape via `reading_from_usage`) and the row. A reading with no weekly % is an error, never a
guess (D-235): the runner must not act blind.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Literal, Mapping, Optional
from zoneinfo import ZoneInfo

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")      # the project's display zone (the owner's times, D-148 window_tz default)
FINAL_FILL = timedelta(minutes=40)      # D-412 (was D-399's last hour): only this long before its reset may the
                                        # session window fill up to the final stop (99%)
RESET_DROP = 2.0                        # limit_ratio.RESET_DROP: a weekly meter this far down is a one-off reset

# the sprints table's modes and states (store.SPRINT_MODES / SPRINT_OPEN; kept here as the pure module's own
# vocabulary, a test checks the two agree)
MODES = ("week_full", "extra_reset")
OPEN_STATES = ("open", "waiting_extra_reset")

Action = Literal["continue", "end", "week_full", "extra_reset_seen"]


@dataclass(frozen=True)
class Reading:
    """One usage reading (`at` = when it was taken). Percentages are the meters' 0-100 values."""
    at: datetime
    session_pct: Optional[float]
    session_reset: Optional[datetime]
    week_pct: Optional[float]
    week_reset: Optional[datetime]


@dataclass(frozen=True)
class Decision:
    """What the end rules say. `status`: the sprint's status after it (open | waiting_extra_reset | ended);
    `reason`: the end reason or the note for the transition (None for "continue")."""
    action: Action
    status: str
    reason: Optional[str] = None


def _ts(x: Any) -> Optional[datetime]:
    if isinstance(x, datetime):
        return x if x.tzinfo else x.replace(tzinfo=UTC)
    if not isinstance(x, str) or not x:
        return None
    t = datetime.fromisoformat(x.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _pct(meter: Any) -> Optional[float]:
    p = meter.get("percent") if isinstance(meter, Mapping) else None
    return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) else None


def reading_from_usage(usage: Mapping[str, Any], at: datetime) -> Reading:
    """A Reading from `fresh_usage`'s shape: {"session": {"percent", "resets_at"}, "weekly": {...}} (a missing
    meter gives None fields; end_decision refuses a reading without the weekly %)."""
    s, w = usage.get("session"), usage.get("weekly")
    return Reading(at, _pct(s), _ts(s.get("resets_at")) if isinstance(s, Mapping) else None,
                   _pct(w), _ts(w.get("resets_at")) if isinstance(w, Mapping) else None)


def stop_pct_at(now: datetime, session_reset: Optional[datetime], stop_pct: float, final_pct: float) -> float:
    """The session % at which the task-manager starts no new worker load (§3.3): `stop_pct`, and `final_pct` in
    the last FINAL_FILL before the session reset (D-399, D-412: a full window then stands still so shortly that the
    cache survives it). With no
    session window open (no reset time) the ordinary stop applies."""
    if session_reset is not None and timedelta(0) <= session_reset - now <= FINAL_FILL:
        return final_pct
    return stop_pct


def final_fill_from(session_reset: datetime) -> datetime:
    """When the final stop starts to apply."""
    return session_reset - FINAL_FILL


def _hm(t: datetime, tz: tzinfo) -> str:
    return t.astimezone(tz).strftime("%H:%M")


def _num(x: float) -> str:
    return f"{x:g}" if x != int(x) else f"{int(x)}"


def status_line(*, now: datetime, session_pct: Optional[float], session_reset: Optional[datetime],
                week_pct: Optional[float], target_pct: float, stop_pct: float, final_pct: float,
                mode: str, sprint_id: Optional[int] = None, pace: Optional[str] = None,
                tz: tzinfo = BERLIN) -> str:
    """The sprint's status line (§3.3), one line:
    `Sprint #3 (extra-reset): session 87% (stop 93% until 12:00, then 99%), resets 13:00; week 61% of 99% (pace)`.
    "at the sprint stop: start no new load" leads it once the session % is at or above the stop that applies now.
    Times are in `tz` (Berlin)."""
    applies = stop_pct_at(now, session_reset, stop_pct, final_pct)
    head = "Sprint" if sprint_id is None else f"Sprint #{sprint_id}"
    head += f" ({mode.replace('_', '-')}): "
    if session_pct is None:
        sess = "session unknown"
    else:
        sess = f"session {_num(session_pct)}%"
    if session_reset is None:
        sess += f" (stop {_num(stop_pct)}%, no window open)"
    elif now >= final_fill_from(session_reset):
        sess += f" (stop {_num(applies)}% in the last {FINAL_FILL.total_seconds() / 60:.0f} min), resets {_hm(session_reset, tz)}"
    else:
        sess += (f" (stop {_num(stop_pct)}% until {_hm(final_fill_from(session_reset), tz)}, then {_num(final_pct)}%),"
                 f" resets {_hm(session_reset, tz)}")
    week = "week unknown" if week_pct is None else f"week {_num(week_pct)}% of {_num(target_pct)}%"
    if pace:
        week += f" ({pace})"
    line = f"{head}{sess}; {week}"
    if session_pct is not None and session_pct >= applies:
        line = "at the sprint stop: start no new load. " + line
    return line


def _drop(prev_pct: float, cur_pct: float) -> bool:
    """limit_ratio.one_off_drop's rule on the weekly meter (a copy of the constant, checked by a test: importing
    limit_ratio would open the data folder at import)."""
    return cur_pct <= prev_pct - RESET_DROP


def end_decision(row: Mapping[str, Any], cur: Reading, prev: Optional[Reading], target_pct: float) -> Decision:
    """The end rules of §3.6 (D-404) for the sprint `row` (mode, status, weekly_reset_at, extra_reset_at) on the
    reading `cur` (`prev`: the one before it, for the extra-reset drop; None for the first). The owner's stop and
    the failure paths are not here: they end the row directly.

    week_full mode: the week reaches `target_pct` -> end "week full"; the normal weekly reset (the stored
        weekly_reset_at) comes first -> end "weekly reset".
    extra_reset mode, phase 1 (status open, no extra_reset_at): as above, but the target moves it to
        waiting_extra_reset (action week_full: the caller sends the week-full message and posts the notice).
        waiting_extra_reset: the weekly meter dropped by RESET_DROP or more before the stored normal reset ->
        extra_reset_seen (the sprint is open again, phase 2; the caller records extra_reset_at and the new reset
        time); the normal reset arriving with no drop -> end "weekly reset, no extra reset used".
        Phase 2 (open, extra_reset_at set): the target -> end "week full after the extra reset" (it never asks for
        a second extra reset); the normal reset -> end "weekly reset".
    """
    status = str(row.get("status"))
    mode = str(row.get("mode"))
    if status not in OPEN_STATES:
        raise ValueError(f"sprint #{row.get('id')} is {status}: nothing to decide")
    if mode not in MODES:
        raise ValueError(f"unknown sprint mode {mode!r}")
    if cur.week_pct is None:
        raise ValueError("no weekly % in the usage reading: a sprint never decides blind (D-235)")
    stored = _ts(row.get("weekly_reset_at"))
    if status == "waiting_extra_reset":
        if (prev is not None and prev.week_pct is not None and _drop(prev.week_pct, cur.week_pct)
                and (stored is None or cur.at < stored)):
            return Decision("extra_reset_seen", "open",
                            f"extra reset seen: the week went from {_num(prev.week_pct)}% to {_num(cur.week_pct)}%")
        if stored is not None and cur.at >= stored:
            return Decision("end", "ended", "weekly reset, no extra reset used")
        return Decision("continue", "waiting_extra_reset")
    if stored is not None and cur.at >= stored:
        return Decision("end", "ended", "weekly reset")
    if cur.week_pct >= target_pct:
        if mode == "week_full":
            return Decision("end", "ended", "week full")
        if row.get("extra_reset_at"):
            return Decision("end", "ended", "week full after the extra reset")
        return Decision("week_full", "waiting_extra_reset",
                        f"the week is at {_num(cur.week_pct)}%: waiting for the owner's extra reset")
    return Decision("continue", "open")
