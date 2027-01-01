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
    end_decision(row, cur, prev, target, reserve)  what the end rules of §3.6 say on a usage reading, for
                                                   both modes (D-404): continue | end | week_full (extra-reset:
                                                   the week is full, wait for the owner's extra reset) |
                                                   extra_reset_seen (back to open for phase 2)
    look_due(row, last, cached, target, now, ...)  whether these rules may have something to say already (the cached
                                                   reading, or the week's reset time has come): read the usage now
    observe(rec, seen, ...) / next_act(...)        the sprint job's plan (§3.2, §3.6): what is remembered of the
                                                   session window, and the next act: start | resume | ping | check
                                                   (a usage reading, nothing typed) | week_full, and when
    learn(rec, cur)                                the record after a usage reading: a limit that was reset early
    next_end(...)                                  a sprint that ended: its last message, or why there is none
    next_try(...)                                  the bounded retry of an act that failed or got no reply (§3.9)

`target` is the weekly % the week is filled to: the week target, or less when the owner keeps a reserve free until the
reset (a stored week goal's top, D-683; keepalive.sprint_aim). `reserve` is that reserve when it is the reason (else 0):
only the texts use it.

Nothing here reads a clock, the database or the usage meters: the caller passes the readings (`Reading`, from
`fresh_usage`'s shape via `reading_from_usage`) and the row. A reading with no weekly % is an error, never a
guess (D-235): the runner must not act blind.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Literal, Mapping, Optional
from zoneinfo import ZoneInfo

from usage_stale import one_off_drop

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")      # the project's display zone (the owner's times, D-148 window_tz default)
FINAL_FILL = timedelta(minutes=40)      # D-412 (was D-399's last hour): only this long before its reset may the
                                        # session window fill up to the final stop (99%)

# the sprints table's modes and states (store.SPRINT_MODES / SPRINT_OPEN; kept here as the pure module's own
# vocabulary, a test checks the two agree)
MODES = ("week_full", "extra_reset")
OPEN_STATES = ("open", "waiting_extra_reset")

Action = Literal["continue", "end", "week_full", "extra_reset_seen"]
ActKind = Literal["start", "resume", "ping", "check", "week_full", "end"]

# the sprint job (§3.2, §3.9)
WARM_FOR = timedelta(minutes=55)        # a resume this soon after the last request is the keep-warm itself (the cache
                                        # lives 60 min): no ping right before it
TRIES = 3                               # sends of one act (a start, a resume, a ping) without a reply or that failed,
                                        # then the sprint fails with an alert (never silently)
RETRY_AFTER = timedelta(minutes=1)      # ... this far apart (after a send: its reply was waited for already)
METER_RETRY = timedelta(minutes=8)      # ... and this far after a usage reading without a meter: right after a reset the
                                        # session meter can be missing for a while, so the tries span over 15 min
LANDED_AFTER = timedelta(minutes=2)     # a message typed right before a restart is in the transcript by then, or never
CHECK_EVERY = timedelta(minutes=5)      # waiting for the extra reset: the usage is read this often (§3.6)
CACHE_LIFE = timedelta(minutes=60)      # the prompt cache: a session quiet for longer gets no message whose only point is
                                        # a warm cache (a ping while waiting, the week-full and the end message)
RESET_SLACK = timedelta(minutes=5)      # a meter that falls this shortly before its reset time: the scheduled reset
END_TOLD_FOR = timedelta(hours=5)       # the end message is given up this long after the end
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
                waiting: bool = False, tz: tzinfo = BERLIN, reserve_pct: float = 0.0) -> str:
    """The sprint's status line (§3.3), one line:
    `Sprint #3 (extra-reset): session 87% (stop 93% until 12:00, then 99%), resets 13:00; week 61% of 99% (pace)`.
    "at the sprint stop: start no new load" leads it once the session % is at or above the stop that applies now;
    `waiting` (for the owner's extra reset): that the week is full does. `reserve_pct`: what of the week is kept free for
    the owner, when that is why the target is lower (D-683).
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
    if reserve_pct:
        week += f" ({_num(reserve_pct)}% stays free for the owner)"
    if pace:
        week += f" ({pace})"
    line = f"{head}{sess}; {week}"
    if waiting:
        line = f"the week is full{_kept(reserve_pct)}, waiting for the owner's extra reset: start no new load. " + line
    elif session_pct is not None and session_pct >= applies:
        line = "at the sprint stop: start no new load. " + line
    return line


def _kept(reserve_pct: float) -> str:
    """Added to "the week is full" when the owner's reserve ended the filling (D-683)."""
    return f" up to the {_num(reserve_pct)}% that stays free for the owner" if reserve_pct else ""


def _fell(prev: Optional[float], cur: Optional[float]) -> bool:
    return prev is not None and cur is not None and one_off_drop(prev, cur)


def end_decision(row: Mapping[str, Any], cur: Reading, prev: Optional[Reading], target_pct: float,
                 reserve_pct: float = 0.0) -> Decision:
    """The end rules of §3.6 (D-404) for the sprint `row` (mode, status, weekly_reset_at, extra_reset_at) on the
    reading `cur` (`prev`: the one before it, for the extra-reset drop; None for the first). The owner's stop and
    the failure paths are not here: they end the row directly.

    The normal weekly reset has come at the stored weekly_reset_at, or with a drop up to RESET_SLACK before it.
    week_full mode: the week reaches `target_pct` -> end "week full"; the normal weekly reset comes first -> end
        "weekly reset". A drop before it (an extra reset the owner used) is just more room.
    extra_reset mode, phase 1 (status open, no extra_reset_at): as above, but the target moves it to
        waiting_extra_reset (action week_full: the caller sends the week-full message and posts the notice). A drop
        before the week was full is the extra reset too: the owner used it already, so none is asked for later.
        waiting_extra_reset: the weekly meter dropped by RESET_DROP or more before the stored normal reset ->
        extra_reset_seen (the sprint is open again, phase 2; the caller records extra_reset_at and the new reset
        time); the normal reset arriving with no drop -> end "weekly reset, no extra reset used".
        Phase 2 (open, extra_reset_at set): the target -> end "week full after the extra reset" (it never asks for
        a second extra reset); the normal reset -> end "weekly reset".
    With a reserve (D-682, D-683) "full" is its top in each phase, as the caller works it out for that reading: in phase 2
    the reserve still holds before the goal's time, and after it unless the extra reset began a new week (week_goal.fate).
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
    before = prev.week_pct if prev is not None else None
    waiting = status == "waiting_extra_reset"
    fell = _fell(before, cur.week_pct)
    if stored is not None and (cur.at >= stored or (fell and cur.at >= stored - RESET_SLACK)):
        return Decision("end", "ended", "weekly reset, no extra reset used" if waiting else "weekly reset")
    if fell and before is not None and mode == "extra_reset" and not row.get("extra_reset_at"):
        return Decision("extra_reset_seen", "open",
                        f"extra reset seen: the week went from {_num(before)}% to {_num(cur.week_pct)}%")
    if waiting:
        return Decision("continue", "waiting_extra_reset")
    if cur.week_pct >= target_pct:
        if mode == "week_full":
            return Decision("end", "ended", "week full" + _kept(reserve_pct))
        if row.get("extra_reset_at"):
            return Decision("end", "ended", "week full after the extra reset" + (f",{_kept(reserve_pct)}" if reserve_pct else ""))
        return Decision("week_full", "waiting_extra_reset",
                        f"the week is at {_num(cur.week_pct)}%"
                        + (f" ({_num(reserve_pct)}% stays free for the owner)" if reserve_pct else "")
                        + ": waiting for the owner's extra reset")
    return Decision("continue", "open")


def moved_week_reset(row: Mapping[str, Any], cur: Reading) -> Optional[datetime]:
    """The week's new reset time when a reading taken before the stored one shows another (an extra reset, or Claude,
    moved it), or when none is stored; else None. Right at the stored time the next week's is no move."""
    stored = _ts(row.get("weekly_reset_at"))
    new = _minute(cur.week_reset) if cur.week_reset is not None else None
    if new is None or new <= cur.at:
        return None
    if stored is None:
        return new
    return new if cur.at < stored - RESET_SLACK and abs(new - stored) > RESET_SLACK else None


def look_due(row: Mapping[str, Any], last: Optional[Reading], cached: Optional[Reading], target_pct: float,
             now: datetime) -> bool:
    """Whether the end rules have something to say by the usage cache (`cached`, newer than the job's `last` reading)
    or because the week's reset time has come or moved: the job then reads the usage live and decides on that. A session at
    work for hours gets no message, and so no reading, of its own."""
    stored = _ts(row.get("weekly_reset_at"))
    if stored is not None and now >= stored:
        return True
    if cached is None or cached.week_pct is None or (last is not None and cached.at <= last.at):
        return False
    if moved_week_reset(row, cached) is not None:
        return True
    return end_decision(row, cached, last, target_pct).action != "continue"


# ---------------------------------------------------------------- the sprint job's plan (§3.2)

@dataclass(frozen=True)
class Seen:
    """What a tick sees of the sprint's session: `last_request` = the main thread's last model request (a worker's
    requests don't count: its cache is its own); `running`: a turn runs now; `cached_reset`: the session reset in the
    usage cache; `notice_at` / `notice_reset`: the limit notice the session stopped on, if it did; `cached`: the
    whole reading in the usage cache."""
    last_request: Optional[datetime] = None
    running: bool = False
    cached_reset: Optional[datetime] = None
    notice_at: Optional[datetime] = None
    notice_reset: Optional[datetime] = None
    cached: Optional[Reading] = None


@dataclass(frozen=True)
class Act:
    """The next act: `key` names it across ticks and restarts (one per session reset, one per silence, one check per
    reading before it, one week-full and one end message per sprint)."""
    kind: ActKind
    key: str
    at: datetime


@dataclass(frozen=True)
class Record:
    """What the job remembers of a sprint (keepalive keeps it in the runner state, so a restart loses nothing):
    `window`: the session reset it waits for (kept after it has passed, until a sprint message was answered);
    `full_until` / `full_at`: the meters are used up until then, known since; `started`: the start message was
    answered; `sent`: when the usage was read for the last message that was answered; `last`: the newest usage reading
    the end rules have seen; `lifted`: when the usage was last reset before its time (what was known of a limit before
    that is void); `told`: the week-full message is done with; `unwarmed`: the key of the ping that was given up while
    the sprint waits for the extra reset (D-415): none more until the session has done something again."""
    window: Optional[datetime] = None
    full_until: Optional[datetime] = None
    full_at: Optional[datetime] = None
    started: bool = False
    sent: Optional[datetime] = None
    last: Optional[Reading] = None
    lifted: Optional[datetime] = None
    told: bool = False
    unwarmed: Optional[str] = None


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


def early_reset(rec: Record, cur: Reading) -> bool:
    """The usage was reset before the time the record waits for (an extra reset, a window Claude moved): the session
    meter fell since the last reading while its window had time left, or, at a limit, the week's did."""
    if rec.last is None or cur.at <= rec.last.at:
        return False
    session = _fell(rec.last.session_pct, cur.session_pct)
    if rec.full_until is not None and rec.full_at is not None and cur.at > rec.full_at:
        return (session or _fell(rec.last.week_pct, cur.week_pct)) and cur.at < rec.full_until - RESET_SLACK
    return session and rec.window is not None and cur.at < rec.window - RESET_SLACK


def learn(rec: Record, cur: Reading) -> Record:
    """The record after a usage reading. A limit or a window that was reset early is over at once: the resume is due
    from the reading on. A reading without the session % keeps the last known one: a drop shows after it, too."""
    if cur.session_pct is None and rec.last is not None:
        cur = replace(cur, session_pct=rec.last.session_pct)
    if early_reset(rec, cur):
        return replace(lift(rec, cur.at), last=cur)
    return replace(rec, last=cur)


def lift(rec: Record, at: datetime) -> Record:
    """The usage was reset before its time, seen at `at`: what was known of a limit is void, a resume is due."""
    return replace(rec, window=at, full_until=None, full_at=None, lifted=at)


def observe(rec: Record, seen: Seen, now: datetime) -> Record:
    """The record after this look. A window that has passed is replaced only once a sprint message on a later reading
    was answered: until then the reset stays due, whatever the cache says by then (the runner was down, another
    session opened the next window) and whatever the session did (a request in flight at the reset, a worker's notice
    taken at the stop, the end of a hand-off + /clear: none of them tells it that the window is open again). A window
    that was reset early (early_reset) is over at once; one whose reset time moved is waited for until its new time. A
    cached reading without the weekly % is none: learned, it would hide the extra reset (no drop to see after it) and
    restart the count of the failed checks."""
    window, until, at = rec.window, rec.full_until, rec.full_at
    last, cached = seen.last_request, seen.cached
    if cached is not None and cached.week_pct is None:
        cached = None
    if (seen.notice_at is not None and seen.notice_reset is not None
            and (rec.lifted is None or seen.notice_at > rec.lifted)):
        until, at = _minute(seen.notice_reset), seen.notice_at
    elif until is not None and at is not None and last is not None and last > at:
        until = at = None                       # it works again: an extra reset, or a request after the reset
    known = replace(rec, full_until=until, full_at=at)
    if cached is not None and early_reset(known, cached):
        return learn(known, cached)
    if (until is not None and at is not None and cached is not None and cached.at > at and cached.session_reset is not None
            and cached.session_pct is not None and cached.session_pct >= 100 and (cached.week_pct or 0) < 100
            and now < _minute(cached.session_reset) < until):
        until = _minute(cached.session_reset)   # still full, but to an earlier time than the notice said
    # in its last RESET_SLACK a window stays too: a cache that shows the next one means that it was reset a little early
    settled = window is None or window - RESET_SLACK > now or (rec.sent is not None and rec.sent >= window)
    if until is not None and (until > now or window is None):
        window = until
    elif settled and seen.cached_reset is not None and seen.cached_reset > now:
        window = _minute(seen.cached_reset)
    if cached is not None and (rec.last is None or cached.at - rec.last.at >= CHECK_EVERY):
        rec = learn(rec, cached)                # the meters of a session at work, which gets no reading of the job's
    return replace(rec, window=window, full_until=until, full_at=at)


def next_act(sprint_id: int, status: str, started_at: datetime, rec: Record, seen: Seen, now: datetime, *,
             keepwarm: timedelta, grace: timedelta, look: bool = False) -> Optional[Act]:
    """The one next act of an open sprint, or None (a running turn keeps the cache warm itself). `rec` is observe()'s,
    `look` look_due()'s. In this order:
      look            the check: a live usage reading for the end rules, now, whatever the session does
      waiting for the owner's extra reset: _next_waiting
      at a limit      nothing until its reset + `grace`, then the resume (or the start, when it is still due)
      not started     the start message, now
      a session reset with no answered sprint message since: the resume at reset + `grace`, also when the session
                      stopped before the limit (D-402: idling at the sprint stop); a session that works again by
                      itself gets it once it idles (a running turn only defers it)
      else            the ping at the last request + `keepwarm`, unless the resume comes within WARM_FOR of it"""
    if status not in OPEN_STATES:
        return None
    key = f"sprint:{sprint_id}"
    if look:
        return Act("check", _check_key(key, started_at, rec), now)
    if status == "waiting_extra_reset":
        return _next_waiting(key, started_at, rec, seen, now, keepwarm)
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


def _check_key(key: str, started_at: datetime, rec: Record) -> str:
    return f"{key}:c:{_stamp(rec.last.at if rec.last is not None else started_at)}"


def _next_waiting(key: str, started_at: datetime, rec: Record, seen: Seen, now: datetime,
                  keepwarm: timedelta) -> Act:
    """The next act while the sprint waits for the owner's extra reset (§3.6): the usage read every CHECK_EVERY, also
    while the session works or the owner types; in between the week-full message, once, then the pings at the
    keep-warm rule. Both only while the session can answer (no meter is full) and its cache is still warm: a cold
    session is left alone until the extra reset."""
    newest, cached = rec.last, seen.cached
    if cached is not None and cached.week_pct is not None and (rec.last is None or cached.at > rec.last.at):
        newest = cached
    check = Act("check", _check_key(key, started_at, rec), rec.last.at + CHECK_EVERY if rec.last is not None else now)
    full = ((rec.full_until is not None and rec.full_until > now)
            or (newest is not None and max(newest.week_pct or 0, newest.session_pct or 0) >= 100))
    last = seen.last_request
    if check.at <= now or full or seen.running or last is None or now - last > CACHE_LIFE:
        return check
    if not rec.told:
        return Act("week_full", f"{key}:w", now)
    ping = Act("ping", f"{key}:p:{_stamp(last)}", last + keepwarm)
    return ping if ping.at <= check.at and ping.key != rec.unwarmed else check


def next_end(sprint_id: int, ended_at: datetime, rec: Record, seen: Seen, now: datetime
             ) -> tuple[Optional[Act], Optional[str]]:
    """-> (the end message of a sprint that ended, when the session can take it now, why none is sent any more). It is
    for a session that is still at it: one at its limit or with a cold cache has stopped by itself."""
    if not rec.started:
        return None, "it had not started yet"
    if (rec.full_until is not None and rec.full_until > now) or (seen.notice_reset is not None and seen.notice_reset > now):
        return None, "the session is at its limit"
    if seen.running:
        return None, None
    if seen.last_request is None or now - seen.last_request > CACHE_LIFE or now - ended_at > END_TOLD_FOR:
        return None, "the session has been quiet for too long"
    return Act("end", f"sprint:{sprint_id}:e", now), None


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
