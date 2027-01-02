"""The one way a page's press is written (docs/phase7_plan.md §3.1). An endpoint checks who may and what is
there, then calls perform(): the action of actions.py in one transaction as the signed-in user, with the
request's Idempotency-Key, at most WRITES_PER_MINUTE a person, the action's refusals in the API's one error
shape, and the runner woken once something was written. A test walks the endpoint table for it."""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from starlette.concurrency import run_in_threadpool

import actions
import inbox
import store
from dashboard.errors import ApiError

if TYPE_CHECKING:
    from dashboard.routes import Call

# Lengths: a request model's max_length is the action's own limit, taken from here. A message and an answer
# (it becomes a message) end at the inbox's limit, below DASHBOARD_LIMITS' one.
LENGTHS: Mapping[str, int] = {**actions.DASHBOARD_LIMITS, "text": store.INBOX_TEXT_MAX,
                              "answer": store.INBOX_TEXT_MAX}
WRITES_PER_MINUTE = 120         # per person, all tabs: a full postbox swiped away stays well below
KEY_USED = "This press was already used for something else. Reload the page and try again."
NOT_THERE = "not found"
TOO_MANY = f"You sent {inbox.RATE_MAX} messages in the last hour, which is the most. Try again later. Nothing was sent."


class Limit:
    """WRITES_PER_MINUTE per person, counted in the web process's memory (one process; a restart forgets)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._times: dict[int, deque[float]] = {}
        self._lock = threading.Lock()

    def count(self, user_id: int) -> None:
        """One more write of this person, or 429 (not counted)."""
        with self._lock:
            now = self.clock()
            times = self._times.setdefault(user_id, deque())
            while times and times[0] <= now - 60:
                times.popleft()
            if len(times) >= WRITES_PER_MINUTE:
                wait = max(1, math.ceil(times[0] + 60 - now))
                raise ApiError(429, "rate_limited", "Too many changes in one minute. Try again in a moment.",
                               headers={"Retry-After": str(wait)})
            times.append(now)


def person(call: Call) -> int:
    """The signed-in user's id."""
    return call.user_id


def _perform(db_path: str | None, user_id: int, name: str, params: Mapping[str, Any], key: str | None,
             wake: bool, says: Mapping[int, str], message: bool) -> Any:
    conn = store.connect(db_path)
    try:
        # the messages' own hourly cap, per person (each costs a sorting call); a replayed key sends nothing new
        if (message and (key is None or store.get_idempotency(conn, key) is None)
                and not inbox.rate_ok(conn, store._utcnow(), by=f"user:{user_id}")):
            raise ApiError(429, "rate_limited", TOO_MANY)
        # a replayed key and a change of nothing write no audit row: those wake nobody
        written: list[str] = []
        conn.set_trace_callback(lambda sql: written.append(sql) if sql.startswith("INSERT INTO audit_log") else None)
        try:
            result = actions.perform(conn, name, params, actor=f"user:{user_id}", via="dashboard", key=key)
        except store.NotFound as e:
            raise ApiError(404, "not_found", says.get(404, NOT_THERE)) from e
        except store.InvalidTransition as e:            # actions.Conflict is one
            used = str(e).startswith("idempotency key")
            raise ApiError(409, "conflict", KEY_USED if used else says.get(409, str(e))) from e
        except actions.Forbidden:                       # a ValueError too: the dispatcher answers it (403)
            raise
        except ValueError as e:
            raise ApiError(422, "validation", says.get(422, str(e))) from e
    finally:
        conn.close()
    if wake and written:
        import runner   # late, as in actions
        runner.wake()   # never raises; the runner's next minute is the backstop
    return result


async def perform(call: Call, action: str, params: Mapping[str, Any], *, wake: bool = False,
                  says: Mapping[int, str] | None = None, message: bool = False) -> Any:
    """Run `action` with `params` for the signed-in user -> its result. `says`: by status (404, 409, 422), the
    sentence a person reads instead of the action's own, where that one is worded for the terminal. `wake`: the
    runner has to act on what was written. `message`: the press sends a message, so inbox.rate_ok holds. A database
    error goes on to the dispatcher (503)."""
    user = person(call)
    call.ctx.writes.count(user)
    return await run_in_threadpool(_perform, call.ctx.db_path, user, action, params, call.idempotency_key, wake,
                                   says or {}, message)
