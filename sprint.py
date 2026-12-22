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
    observe(rec, seen, ...) / next_act(...)        the sprint job's plan (§3.2): what is remembered of the session
                                                   window, and the next act: start | resume | ping and when
    next_try(...)                                  the bounded retry of an act that failed or got no reply (§3.9)

Nothing here reads a clock, the database or the usage meters: the caller passes the readings (`Reading`, from
`fresh_usage`'s shape via `reading_from_usage`) and the row. A reading with no weekly % is an error, never a
guess (D-235): the runner must not act blind.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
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
ActKind = Literal["start", "resume", "ping"]

# the sprint job (§3.2, §3.9)
WARM_FOR = timedelta(minutes=55)        # a resume this soon after the last request is the keep-warm itself (the cache
                                        # lives 60 min): no ping right before it
TRIES = 3                               # sends of one act (a start, a resume, a ping) without a reply or that failed,
                                        # then the sprint fails with an alert (never silently)
RETRY_AFTER = timedelta(minutes=1)      # ... this far apart (after a send: its reply was waited for already)
METER_RETRY = timedelta(minutes=8)      # ... and this far after a usage reading without a meter: right after a reset the
                                        # session meter can be missing for a while, so the tries span over 15 min
LANDED_AFTER = timedelta(minutes=2)     # a message typed right before a restart is in the transcript by then, or never
NOTICE_SLACK = timedelta(minutes=15)    # a notice written this long before its window's start still names that window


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
    p = meter.get("percent") if isinstance(meter, Mapping) and not meter.get("percent_missing") else None
    return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) else None


def reading_from_usage(usage: Mapping[str, Any], at: datetime) -> Reading:
    """A Reading from `fresh_usage`'s shape: {"session": {"percent", "resets_at"}, "weekly": {...}} (a missing
    meter or percentage gives None fields; end_decision refuses a reading without the weekly %)."""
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


# ---------------------------------------------------------------- the sprint job's plan (§3.2)

@dataclass(frozen=True)
class Seen:
    """What a tick sees of the sprint's session: `last_request` = the main thread's last model request (a worker's
    requests don't count: its cache is its own); `running`: a turn runs now; `cached_reset`: the session reset in the
    usage cache; `notice_at` / `notice_reset`: the limit notice the session stopped on, if it did."""
    last_request: Optional[datetime] = None
    running: bool = False
    cached_reset: Optional[datetime] = None
    notice_at: Optional[datetime] = None
    notice_reset: Optional[datetime] = None


@dataclass(frozen=True)
class Act:
    """The next act: `key` names it across ticks and restarts (one per session reset, one per silence)."""
    kind: ActKind
    key: str
    at: datetime


@dataclass(frozen=True)
class Record:
    """What the job remembers of a sprint (keepalive keeps it in the runner state, so a restart loses nothing):
    `window`: the session reset it waits for (kept after it has passed, until a sprint message was answered);
    `full_until` / `full_at`: the meters are used up until then, known since; `started`: the start message was
    answered; `sent`: when the usage was read for the last message that was answered."""
    window: Optional[datetime] = None
    full_until: Optional[datetime] = None
    full_at: Optional[datetime] = None
    started: bool = False
    sent: Optional[datetime] = None


def _minute(t: datetime) -> datetime:
    """keepalive._round_reset: reset times jitter by milliseconds between readings."""
    return (t.astimezone(UTC) + timedelta(seconds=30)).replace(second=0, microsecond=0)


def notice_reset(at: datetime, reset: datetime, weekly: bool, session_length: timedelta) -> datetime:
    """The reset a limit notice means: its text has only a clock time, read as the next one after the notice. A
    session notice written just after that time (the reset slipped a little) would read as tomorrow's: a session
    reset is never further ahead than one session length."""
    if not weekly and reset - at > session_length + NOTICE_SLACK:
        return reset - timedelta(days=1)
    return reset


def observe(rec: Record, seen: Seen, now: datetime) -> Record:
    """The record after this look. A window that has passed is replaced only once a sprint message on a later reading
    was answered: until then the reset stays due, whatever the cache says by then (the runner was down, another
    session opened the next window) and whatever the session did (a request in flight at the reset, a worker's notice
    taken at the stop, the end of a hand-off + /clear: none of them tells it that the window is open again)."""
    window, until, at = rec.window, rec.full_until, rec.full_at
    last = seen.last_request
    if seen.notice_at is not None and seen.notice_reset is not None:
        until, at = _minute(seen.notice_reset), seen.notice_at
    elif until is not None and at is not None and last is not None and last > at:
        until = at = None                       # it works again: an extra reset, or a request after the reset
    settled = window is None or window > now or (rec.sent is not None and rec.sent >= window)
    if until is not None and (until > now or window is None):
        window = until
    elif settled and seen.cached_reset is not None and seen.cached_reset > now:
        window = _minute(seen.cached_reset)
    return replace(rec, window=window, full_until=until, full_at=at)


def next_act(sprint_id: int, status: str, started_at: datetime, rec: Record, seen: Seen, now: datetime, *,
             keepwarm: timedelta, grace: timedelta) -> Optional[Act]:
    """The one next act of an open sprint, or None (waiting for the extra reset: S3's; a running turn keeps the
    cache warm itself). `rec` is observe()'s. In this order:
      at a limit      nothing until its reset + `grace`, then the resume (or the start, when it is still due)
      not started     the start message, now
      a session reset with no answered sprint message since: the resume at reset + `grace`, also when the session
                      stopped before the limit (D-402: idling at the sprint stop); a session that works again by
                      itself gets it once it idles (a running turn only defers it)
      else            the ping at the last request + `keepwarm`, unless the resume comes within WARM_FOR of it"""
    if status != "open":
        return None
    key = f"sprint:{sprint_id}"
    full = rec.full_until if rec.full_until is not None and rec.full_until + grace > now else None
    if not rec.started:
        if full is not None:
            return Act("start", f"{key}:s:{_stamp(full)}", full + grace)
        return None if seen.running else Act("start", key, now)
    last = seen.last_request or started_at
    window = rec.window if rec.window is not None and (rec.sent is None or rec.window > rec.sent) else None
    resume = None if window is None else Act("resume", f"{key}:r:{_stamp(window)}", window + grace)
    if resume is not None and full is None and resume.at <= now and seen.running:
        return None
    if resume is not None and (full is not None or resume.at - grace <= now or resume.at - last <= WARM_FOR):
        return resume
    ping = Act("ping", f"{key}:p:{_stamp(last)}", last + keepwarm)
    if resume is not None and resume.at <= ping.at:
        return resume
    return None if seen.running else ping


def _stamp(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y%m%dT%H%M%S")


@dataclass(frozen=True)
class Try:
    """The attempts at one act so far: its key, how many, when the last one was, whether its message went out, and
    how long to wait after one that failed before that."""
    key: str
    n: int
    at: datetime
    sent: bool = False
    retry: timedelta = RETRY_AFTER


def next_try(tried: Optional[Try], key: str, landed: bool, reply_wait: timedelta) -> tuple[int, Optional[datetime]]:
    """-> (the attempts at `key` so far, the earliest time of the next one or None = now). A message that landed
    gets the full reply wait before it is typed once more (a restart cut the wait short); one that is not in the
    transcript LANDED_AFTER; a failure before anything went out its own `retry`."""
    if tried is None or tried.key != key:
        return 0, None
    wait = tried.retry if not tried.sent else reply_wait if landed else LANDED_AFTER
    return tried.n, tried.at + wait
