#!/usr/bin/env python3
"""chat_run.py: when a chat with the task-manager has become a run (D-417, docs/chat_run_plan.md).

A run is a record in the keep-alive state's `handled` with a result in keepalive.RUN_RESULTS. A start
writes one; a run the owner orders in chat has none, and neither has a run that works on after its 5 h
cap or a session limit. The watch pass (keepalive.note_chat_run) asks this module once a minute for each
task-manager session without an open run and writes the missing record (kind KIND), so every reader of
"is a run going" treats both alike. Pure: the transcript's workers and prompts (run_metrics.main_work)
and the state's times go in, a decision comes out; nothing is read, written or typed here.

A chat is a run as soon as one of two signs shows (detect):
  1. a turn the owner did not start (a worker's report, a timer) launched new background work;
  2. a real worker, not a timer, still works RUN_IDLE after the owner's last message.
A message from the dashboard's box typed into the session (`[AFClaude inbox #N]`) is the owner's. A turn
AFClaude started itself (`[keep-alive]`: a hand-off's save prompt, the message after a /clear) is neither
the owner's nor a sign. A quick look-up by one worker stays a chat.

After a clean stop (--run-stopped) or the /clear at a run's end the session has no new run until the owner
writes again: late reports of the old run's workers start none, whatever their turns launch. After a
session limit or the 5 h cap work that goes on by itself is a new run from its first turn after that end. So is
work the owner had ordered for later when an idle chat got its /clear (a timer was open:
keepalive.chat_waits): the order moved on with the hand-off, the owner need not write again.

A run that stands still because the session waits for something of its own (a timer until the next session
window, a long test run) is only paused (waits): a hand-off + /clear must not tell it that no run is going on
(22.12. 19:12). While a sprint runs, its work is the sprint's, not a chat's (keepalive.note_chat_run).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

UTC = timezone.utc
KIND = "chat"                                    # the record's "kind" (and "prompt")
OWNER = ("owner", "inbox")                       # compact_timing.prompt_kind of the owner's own messages
OWN = "own"                                      # a turn started by a worker's report, a timer or another session
OWN_ORIGINS = ("task-notification", "peer")      # the `origin` kinds of the entries that start one
BY_OWNER = "started in chat by the owner"
BY_OWNER_EARLIER = "started in chat by the owner in an earlier session window"     # first seen a session length late
BY_OWNER_WAITED = "ordered in chat by the owner before the last /clear"
WENT_ON = "went on by itself after the last run's end"


@dataclass(frozen=True)
class Before:
    """What came before in the session (its /clear chain): last(). floor: the end of the last run, or a
    later stop, limit or /clear, None if there was none; needs_owner: only a message the owner wrote
    after this time can start a new run; open: the last run's record still stands (keepalive.run_active
    says if it is going); waited: the last end was the /clear of a chat that waited for work ordered earlier."""
    floor: Optional[datetime]
    needs_owner: Optional[datetime]
    open: bool
    waited: bool = False


@dataclass(frozen=True)
class ChatRun:
    """A run found: its start and why it counts (the record's reason)."""
    at: datetime
    reason: str


def key_of(at: datetime, session: str) -> str:
    """The record's key in `handled`: from the transcript's time, so a second look writes the same one."""
    return f"chat-run-{at.astimezone(UTC).isoformat()}-{session[:8]}"


def is_chat(rec: Any) -> bool:
    """A `handled` record written for a run started in chat: no start of AFClaude's, nothing was typed."""
    return isinstance(rec, dict) and rec.get("kind") == KIND


# `handled` results for which AFClaude typed no start message: no start was made
NOT_TYPED = ("dry-run", "preflight-failed", "sprint", "start-failed", "no-project", "cwd-error", "name-error")


def no_fire(rec: Any) -> bool:
    """A `handled` record that is no fire (pacing's and usage_model's fire_times): nothing was typed."""
    return is_chat(rec) or rec.get("result") in NOT_TYPED


def owner_start(key: str, rec: Any, session: str) -> Optional[datetime]:
    """The time of the owner's message in `session`'s transcript that started this run, or None (no run
    started in chat, one that went on by itself, was ordered before a /clear or first seen a session length
    late, or one noted in another session: key and record keep the session the run was noted in, nothing moves
    them after a /clear)."""
    if not is_chat(rec) or rec.get("reason") != BY_OWNER or not key.endswith("-" + session[:8]):
        return None
    return datetime.fromisoformat(rec["at"])


def last(fires: Iterable[datetime], stops: Iterable[datetime], limits: Iterable[datetime], now: datetime,
         length: timedelta, waited: Iterable[datetime] = ()) -> Before:
    """fires: the runs' starts; stops: the clean stops and the /clears that end a run; limits: the limit
    hits; waited: those of the stops that were the /clear of a chat that waited for something the owner had
    ordered; all of the session's chain. A run ends at the first stop or limit after its start, at the
    latest after `length` (keepalive.run_active; its idle end closes no record)."""
    past = [t for t in fires if t <= now]
    quits = [t for t in stops if t <= now]
    ends = quits + [t for t in limits if t <= now]
    fire = max(past, default=None)
    if fire is not None:
        end = min([t for t in ends if t >= fire] + [fire + length])
        if end > now:
            return Before(None, None, True)
        ends.append(end)
    quit_at = max(quits, default=None)
    if quit_at is not None and fire is not None and quit_at < fire:
        quit_at = None
    if quit_at is not None and quit_at in set(waited):
        return Before(max(ends, default=None), None, False, True)
    return Before(max(ends, default=None), quit_at, False)


def waits(work: Mapping[str, Sequence[Any]], now: datetime, length: timedelta, end: datetime) -> bool:
    """Background work of the run is still open: a timer, a command or a worker whose notice will wake it,
    launched within the last `length` (an older one may have died with its process and never reports). The run's:
    launched while it was going on (up to `end`: the first limit hit after its start, at the latest its cap),
    later in a turn of its own, or in a turn of the owner's that began while something of the run was open (its
    timer set again after a word of theirs); what any other turn of the owner's launched belongs to a chat."""
    own: list[tuple[datetime, Optional[datetime]]] = []
    for launched, finished, owners, _ in work["tasks"]:                 # in the order of their launch
        turn = max((t for t, _ in work["turns"] if t <= launched), default=launched)
        if launched <= end or not owners or any(turn - length <= t < turn and (f is None or f > turn) for t, f in own):
            own.append((launched, finished))
    return any(now - length <= t <= now and (f is None or f > now) for t, f in own)


def detect(work: Mapping[str, Sequence[Any]], now: datetime, before: Before, newest: datetime,
           idle: timedelta, length: timedelta) -> Optional[ChatRun]:
    """The run the session is in, or None (a chat, or nothing). work: run_metrics.main_work of the whole
    transcript ("tasks", "turns"); newest: the last write of the session or one of its subagents; idle:
    keepalive.RUN_IDLE; length: the session length, a run's cap."""
    if before.open or now - newest > idle:
        return None
    turns = [(t, k) for t, k in work["turns"] if t <= now]
    owner = [t for t, k in turns if k in OWNER]
    floor, lo = before.floor, now - length
    if floor is not None:
        lo = max(lo, floor)
    if before.needs_owner is not None:
        back = next((t for t in owner if t > before.needs_owner), None)
        if back is None:
            return None
        lo = max(lo, back)
    signs = []
    for launched, finished, _, timer in work["tasks"]:
        if not lo < launched <= now:
            continue
        kind = next((k for t, k in reversed(turns) if t <= launched), None)
        if kind == OWN and (finished is None or now - launched <= idle):
            signs.append(launched)                       # sign 1
        asked = owner[-1] if owner else launched
        if not timer and finished is None and newest >= asked + idle:
            signs.append(max(launched, asked))           # sign 2
    if not signs:
        return None
    sign = min(signs)
    asked_at = next((t for t in reversed(owner) if t <= sign and (floor is None or t > floor)), None)
    if asked_at is not None:
        at, reason = asked_at, BY_OWNER
    else:                         # after a waiting chat's /clear AFClaude's message only set its timers again
        at = next((t for t, k in turns if t <= sign and (floor is None or t > floor)
                   and (k == OWN or not before.waited)), sign)
        reason = BY_OWNER_WAITED if before.waited else WENT_ON
    while at < now - length:      # work older than one session length: the run that is going now, as if noted in time
        at = next((t for t, _ in turns if at + length < t <= sign), sign)
        reason = WENT_ON if reason == WENT_ON else BY_OWNER_EARLIER
    return ChatRun(at, reason)
