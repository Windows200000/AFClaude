"""The stored FIDO metadata list (phase 6b P2, docs/phase6b_plan.md §3.2): fetch and verify it
(dashboard.auth.mds), keep it through actions.py's auth.mds_store, and load it for the passkey checks.

refresh() is the one function for the daily runner job, `afclaude auth mds-refresh` and a registration that
finds no list. A failed fetch or check alerts and raises (D-235); the stored list stays as it was. A transient
fetch failure (D-367) is held instead (MdsHeld, no alert): auth.mds_retry keeps the count and the next try in the
DB, the runner job fetches again then (mds.RETRY_BACKOFF), and only the failure after the last wait alerts.

Keeper is the web process's side (P3): the parsed list in memory (parsing ~10 MB takes seconds) and the
fetch of a first list when a registration finds none. Its methods block: call them off the event loop.
"""
from __future__ import annotations

import base64
import dataclasses
import logging
import sqlite3
import threading
from collections.abc import Callable
from datetime import date, datetime
from typing import Any, Optional

import actions
import store
from dashboard.auth import mds

log = logging.getLogger(__name__)


def max_age_days(conn: sqlite3.Connection) -> int:
    """The auth_mds_max_age_days setting: past this age a security key alone no longer signs in."""
    return int(actions.get_setting(conn, "auth_mds_max_age_days"))


def _time(stored: str) -> datetime:
    at = store.parse_iso(stored)
    if at is None:
        raise mds.MdsError("cache_corrupt", "the stored list has no time")
    return at


def current_list(conn: sqlite3.Connection) -> Optional[mds.MdsList]:
    """The stored list, its age counted from the last check, or None when none was ever fetched."""
    row = store.mds_row(conn)
    if row is None:
        return None
    record = mds.CacheRecord(serial=row["serial"], next_update=date.fromisoformat(row["next_update"]),
                             fetched_at=_time(row["fetched_at"]), sha256=row["sha256"],
                             payload_z=bytes(row["payload"]), entry_count=row["entry_count"])
    return mds.load_record(record, verified_at=_time(row["checked_at"]))


class MdsHeld(mds.MdsError):
    """A transient fetch failure below the cap: nothing alerted, the fetch is due again (D-367)."""


def held(conn: sqlite3.Connection, now: datetime) -> bool:
    """Whether a held fetch is still waiting for its next try."""
    retry = store.mds_retry(conn)
    return retry is not None and not store.mds_retry_due(retry, now)


def refresh(conn: sqlite3.Connection, *, actor: str, via: str, autonomous: bool = False,
            session: Optional[str] = None, fetcher: Callable[[], bytes] = mds.fetch,
            alert: Optional[mds.AlertFn] = None, root: Any = None, host: str = mds.MDS_HOST,
            now: Optional[datetime] = None) -> mds.RefreshResult:
    """Fetch the list and store it (or record that the stored one is still current). alert: where a failed
    fetch is reported (default: mds's own, notify). root/host/fetcher/now: tests.
    MdsHeld: a transient failure to retry later; any other exception has alerted."""
    # refused before the fetch: the store would refuse it after the download
    if autonomous:
        raise actions.Forbidden("auth.mds_store is not allowed for an autonomous AFClaude session")
    actions.require_allowed(conn, "auth.mds_store", {}, actor)
    state = store.mds_state(conn)
    kwargs: dict[str, Any] = {} if alert is None else {"alert": alert}
    at = now or store._utcnow()
    who: dict[str, Any] = {"actor": actor, "via": via, "autonomous": autonomous, "session": session}
    try:
        result = mds.refresh(stored_serial=None if state is None else state["serial"],
                             last_fetched_at=None if state is None else _time(state["checked_at"]),
                             now=at, fetcher=fetcher, root=root, host=host, **kwargs)
    except mds.MdsTooSoon:
        raise
    except Exception as exc:
        if isinstance(exc, mds.MdsError) and exc.transient:
            _hold(conn, exc, at, alert, who, state)
        elif store.mds_retry(conn) is not None:     # it alerted: the held retries are over
            actions.perform(conn, "auth.mds_retry", {"failures": 0}, **who)
        raise
    params: dict[str, Any] = {"serial": result.serial, "fetched_at": store.iso_ms(result.fetched_at)}
    record = result.record
    if record is not None:
        params.update(next_update=record.next_update.isoformat(), sha256=record.sha256,
                      payload=base64.b64encode(record.payload_z).decode("ascii"), entry_count=record.entry_count)
    actions.perform(conn, "auth.mds_store", params, **who)
    return result


def _hold(conn: sqlite3.Connection, exc: mds.MdsError, now: datetime, alert: Optional[mds.AlertFn],
          who: dict[str, Any], state: Optional[store.Row]) -> None:
    """Count a transient failure and raise MdsHeld with the next try; at the cap, alert, end the retries and
    return (the caller raises the failure itself). A fetch ahead of the held try (by hand) doesn't count, nor does
    one that another process's successful check overtook (state: the stored list's before the fetch)."""
    if store.mds_state(conn) != state:      # a retry held now would come within FIDO's hour, and fail for that
        raise MdsHeld(exc.code, f"{exc.detail} (another process checked the list meanwhile)", transient=True) from exc
    retry = store.mds_retry(conn)
    cap = len(mds.RETRY_BACKOFF) + 1
    if retry is not None and held(conn, now):
        failures, next_try = retry["failures"], retry["next_try"]
    else:
        failures = 1 if retry is None else retry["failures"] + 1
        if failures >= cap:
            if retry is not None:
                actions.perform(conn, "auth.mds_retry", {"failures": 0}, **who)
            (alert or mds._notify_alert)(mds.ALERT_SUBJECT, mds.alert_body(exc, failures))
            return
        next_try = store.iso_ms(now + mds.RETRY_BACKOFF[failures - 1])
        actions.perform(conn, "auth.mds_retry", {
            "failures": failures, "since": store.iso_ms(now) if retry is None else retry["since"],
            "next_try": next_try, "error": " ".join(str(exc).split())[:300]}, **who)
    raise MdsHeld(exc.code, f"{exc.detail} (try {failures} of {cap}, due again {next_try[:16]} UTC)",
                  transient=True) from exc


WEB_ACTOR = "web"            # the web process's own name, for exactly auth.mds_store (permissions.MDS)


class Keeper:
    """One per web process."""

    def __init__(self, fetcher: Callable[[], bytes] = mds.fetch, root: Any = None, host: str = mds.MDS_HOST) -> None:
        self.fetcher, self.root, self.host = fetcher, root, host        # tests set them
        self._load = threading.Lock()
        self._list: Optional[mds.MdsList] = None
        self._checked: Optional[str] = None
        self._fetch = threading.Lock()
        self._tried: Optional[datetime] = None

    def current(self, conn: sqlite3.Connection) -> Optional[mds.MdsList]:
        """As current_list, parsed again only for a new serial; a newer check of the same one only moves its
        age."""
        state = store.mds_state(conn)
        if state is None:
            return None
        with self._load:
            if self._list is None or self._list.serial != state["serial"]:
                self._list, self._checked = current_list(conn), state["checked_at"]
            elif self._checked != state["checked_at"]:
                self._list = dataclasses.replace(self._list, verified_at=_time(state["checked_at"]))
                self._checked = state["checked_at"]
            return self._list

    def ensure(self, conn: sqlite3.Connection) -> Optional[mds.MdsList]:
        """current(), fetching a first list when none was ever stored: one fetch at a time (whoever waits gets
        its result). None: it can't be had. The failure has alerted (mds.refresh), or is transient and held for the
        runner's retry (no fetch here before it is due); after one, the next try is an hour later at the earliest
        (FIDO's rate limit)."""
        with self._fetch:
            if store.mds_state(conn) is None:
                now = store._utcnow()
                if held(conn, now) or (self._tried is not None and not mds.may_fetch(self._tried, now)):
                    return None
                self._tried = now
                try:
                    refresh(conn, actor=WEB_ACTOR, via="dashboard", fetcher=self.fetcher, root=self.root,
                            host=self.host)
                except actions.Conflict:        # another process stored one meanwhile: current() has it
                    if store.mds_state(conn) is None:
                        raise
                except MdsHeld as exc:
                    if store.mds_state(conn) is None:
                        log.warning("no FIDO metadata list yet: %s", exc)
                        return None
                except mds.MdsError:
                    log.exception("no FIDO metadata list: the first fetch failed")
                    return None
        return self.current(conn)
