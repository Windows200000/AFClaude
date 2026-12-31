"""Signing in (phase 6a S6, docs/phase6a_plan.md §3.4; D-150, D-162, D-179): the two steps behind
`auth/login` and `auth/factor`, without their HTTP shapes (routes.py).

- The password step answers an unknown name, a revoked person and a wrong password alike, after the same
  hashing work. A browser with a live remembered device is signed in by the password alone (never a
  step-up); any other gets a half login (sessions.py) and owes a code.
- The limit (setting auth_login_rate, ratelimit.py's backoff) is checked before the password or code is
  looked at, per login name as typed (or per remembered device, or per name and a client address the person
  completed a full sign-in from in the last 30 days: others can't lock either out) and per client address. An attempt still being checked counts as a failure, so parallel guesses can't
  overtake the count. Only an attempt the limit let through is recorded.
- At most HASH_SLOTS password checks are at work at once (64 MB each; the hash itself runs one at a time,
  auth/passwords.py); another waits HASH_WAIT_S, then 503.
- Reaching a limit raises an owner alert, at most one an hour per account and one for everything else.

The attempts in flight and the alert times live in this process: one web process serves the dashboard."""
from __future__ import annotations

import asyncio
import logging
import math
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeVar

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

import actions
import store
from dashboard import credentials
from dashboard.auth import factors, ratelimit
from dashboard.errors import ApiError
from dashboard.security import client_address, forbidden_details

if TYPE_CHECKING:
    from dashboard.routes import HalfLogin, Session, SessionBackend

log = logging.getLogger("dashboard")

HASH_SLOTS = 2                  # Argon2id checks at once, in the whole process
HASH_WAIT_S = 5.0
ALERT_EVERY_S = 3600.0
_slots = threading.BoundedSemaphore(HASH_SLOTS)

CodeKind = Literal["totp", "recovery_code"]
Limits = Sequence[tuple[str, ratelimit.Rule]]
T = TypeVar("T")


@dataclass(frozen=True)
class SignIn:
    """What a step ends with."""
    session: Session                        # signed in, or the half login
    cookies: tuple[str, ...]
    second_factors: tuple[CodeKind, ...]    # what is still owed; empty: signed in
    remember_days: int                      # auth_remember_device_days; 0: no remembered devices
    passkey: bool = False                   # a passkey may be the second step (auth/passkeys/factor)


@dataclass(frozen=True)
class _Config:
    account: ratelimit.Rule
    address: ratelimit.Rule
    proxies: list[str]
    remember_days: int


def _setting(conn: sqlite3.Connection, key: str) -> object:
    value, source = actions.effective_setting(conn, key)
    if source.startswith("invalid"):
        raise ValueError(f"setting {key} is {source}")
    return value


def _config(conn: sqlite3.Connection) -> _Config:
    rate, proxies = _setting(conn, "auth_login_rate"), _setting(conn, "auth_trusted_proxies")
    days = _setting(conn, "auth_remember_device_days")
    if not isinstance(rate, dict) or not isinstance(proxies, list) or not isinstance(days, int):
        raise ValueError("a sign-in setting has the wrong type")
    window = rate["window_min"] * 60
    return _Config(ratelimit.Rule(rate["account_failures"], window_s=window),
                   ratelimit.Rule(rate["ip_failures"], window_s=window), proxies, days)


async def _db(db_path: str | None, work: Callable[[sqlite3.Connection], T]) -> T:
    """`work` on a connection of its own, off the event loop."""
    def run() -> T:
        conn = store.connect(db_path)
        try:
            return work(conn)
        finally:
            conn.close()
    return await run_in_threadpool(run)


def _now() -> float:
    return store._utcnow().timestamp()


# every way of getting in; "oidc" is the sign-in provider, "reset_link" the one the server itself makes
Way = Literal["password", "passkey", "second_factor", "first_owner_link", "reset_link", "oidc"]


def way_allowed(conn: sqlite3.Connection, way: Way) -> bool:
    """Whether this way in is open (setting auth_sign_in_ways, D-622). Every way asks here; the session itself is
    refused once more in the transaction that writes it (auth.session_login)."""
    return way in ("oidc", "reset_link") or not actions.sso_only(conn)


def check_way(conn: sqlite3.Connection, way: Way) -> None:
    """403 when `way` is closed."""
    if not way_allowed(conn, way):
        raise ApiError(403, "forbidden", "only single sign-on signs in here", forbidden_details("sso_only"))


async def require_way(db_path: str | None, way: Way) -> None:
    await _db(db_path, lambda conn: check_way(conn, way))


def send_alert(subject: str, body: str) -> None:
    """notify.notify in a thread of its own: its push runs for up to minutes, and the answer to the failed
    sign-in must not wait for it (nor tell by its delay that an alert went out)."""
    def run() -> None:
        import notify                    # the repo's alert path (DB docs + push); late, as in auth.mds
        try:
            notify.notify(subject, body)
        except Exception:                # the thread's end: the log is what is left to tell
            log.exception("the sign-in alert could not be raised: %s", subject)
    threading.Thread(target=run, name="sign-in-alert", daemon=True).start()


class LoginGuard:
    """The attempts being checked and the alerts sent, of one app."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, int] = {}
        self._alerted: dict[str, float] = {}

    def reserve(self, conn: sqlite3.Connection, limits: Limits, now: float) -> float:
        """0: the attempt may go on and is counted in flight until release(). Else the seconds to wait."""
        with self._lock:
            wait = max(ratelimit.retry_after(
                [*credentials.failure_times(conn, key), *[now] * self._pending.get(key, 0)], now, rule)
                for key, rule in limits)
            if not wait:
                for key, _ in limits:
                    self._pending[key] = self._pending.get(key, 0) + 1
            return wait

    def release(self, limits: Limits) -> None:
        with self._lock:
            for key, _ in limits:
                self._pending[key] -= 1
                if not self._pending[key]:
                    del self._pending[key]

    def alert_due(self, about: str, now: float) -> bool:
        with self._lock:
            last = self._alerted.get(about)
            if last is not None and now - last < ALERT_EVERY_S:
                return False
            self._alerted[about] = now
            return True

    @asynccontextmanager
    async def attempt(self, db_path: str | None, limits: Limits) -> AsyncIterator[None]:
        """429 unless every limit lets this attempt through. A failure is recorded inside."""
        wait = await _db(db_path, lambda conn: self.reserve(conn, limits, _now()))
        if wait:
            seconds = math.ceil(wait)
            raise ApiError(429, "rate_limited", f"too many tries: try again in {math.ceil(seconds / 60)} minutes",
                           {"retry_after_s": seconds}, {"Retry-After": str(seconds)})
        try:
            yield
        finally:
            self.release(limits)

    def failed(self, conn: sqlite3.Connection, limits: Limits, username: str, address: str,
               user_id: int | None, name: str | None) -> None:
        """Record a failed attempt under `limits`' account key and the address; alert when that reaches a limit.
        user_id / name: the account, when there is one (the typed name never goes into an alert)."""
        credentials.record_failure(conn, username, address, account=limits[0][0])
        now = _now()
        if not any(ratelimit.reached_limit(credentials.failure_times(conn, key), now, rule) for key, rule in limits):
            return
        if not self.alert_due(f"user {user_id}" if user_id is not None else "other", now):
            return
        who = f"for the account {name}" if name is not None else "for names that have no account"
        send_alert("Several failed sign-ins on the dashboard",
                   f"Several wrong passwords or codes in a row {who}. Further tries are slowed down. If that was "
                   "you, wait a while and try again. If it wasn't, someone is guessing: check who can reach the "
                   "dashboard.")

    def failed_link(self, conn: sqlite3.Connection, limits: Limits) -> None:
        """Record a setup link that leads nowhere under the address (address_limits); alert at its limit: from
        there on sign-ins from the address are refused before failed() could tell anyone."""
        key, rule = limits[0]
        credentials.record_address_failure(conn, key)
        now = _now()
        if ratelimit.reached_limit(credentials.failure_times(conn, key), now, rule) and self.alert_due("links", now):
            send_alert("Many invalid setup links on the dashboard",
                       "Someone opened many setup or reset links that don't exist, from one address. No one got in, "
                       "but sign-ins from that address are slowed down for a while. If that wasn't you, someone is "
                       "guessing: check who can reach the dashboard.")


@asynccontextmanager
async def hash_slot() -> AsyncIterator[None]:
    """One of the HASH_SLOTS places for a password hash (login here; setup and step-up use it too)."""
    deadline = time.monotonic() + HASH_WAIT_S
    while not _slots.acquire(blocking=False):     # polled: no thread is held while waiting
        if time.monotonic() >= deadline:
            raise ApiError(503, "unavailable", "busy: try again in a moment", headers={"Retry-After": "5"})
        await asyncio.sleep(0.05)
    try:
        yield
    finally:
        _slots.release()


def _limits(config: _Config, account: str, address: str) -> Limits:
    return ((account, config.account), (credentials.address_key(address), config.address))


def client_key(conn: sqlite3.Connection, request: Request) -> str:
    """The request's address as the limit keys it: what a completed sign-in is remembered under."""
    return credentials.address_key(client_address(request, _config(conn).proxies))


async def address_limits(db_path: str | None, request: Request) -> Limits:
    """The per-address limit alone, for the setup page: a link has no account to count against."""
    config = await _db(db_path, _config)
    return ((credentials.address_key(client_address(request, config.proxies)), config.address),)


async def account_limits(db_path: str | None, request: Request, user_id: int,
                         device: str | None) -> tuple[Limits, str, str]:
    """For a signed-in person proving their password again (step-up, password change): the counters of their
    sign-in, the remembered device's when the browser has one. -> (limits, sign-in name, client address)."""
    def look(conn: sqlite3.Connection) -> tuple[_Config, str, str, str]:
        row = store.get_person_login(conn, user_id)
        if row is None:
            raise RuntimeError(f"user {user_id} has no sign-in")
        config, name = _config(conn), row["username"]
        address = client_address(request, config.proxies)
        account = (credentials.device_key(device)
                   if device is not None and credentials.device_remembered(conn, user_id, device)
                   else credentials.sign_in_key(conn, user_id, name, address))
        return config, name, address, account

    config, name, address, account = await _db(db_path, look)
    return _limits(config, account, address), name, address


def _second_factors(conn: sqlite3.Connection, user_id: int) -> tuple[CodeKind, ...]:
    found: list[CodeKind] = []
    if store.get_credential(conn, user_id, "totp") is not None:
        found.append("totp")
    if (store.get_credential(conn, user_id, "recovery_pepper") is not None
            and any(r["used_at"] is None for r in store.recovery_code_rows(conn, user_id))):
        found.append("recovery_code")
    return tuple(found)


async def password_step(sessions: SessionBackend, guard: LoginGuard, db_path: str | None, request: Request,
                        username: str, password: str, device: str | None) -> SignIn:
    """`username` as typed: the one string both looked up and counted. device: the remembered-device cookie."""
    await require_way(db_path, "password")      # before the name is looked at: the same answer for every name
    try:
        return await _password_step(sessions, guard, db_path, request, username, password, device)
    except actions.Conflict:            # the password changed, or a parallel login rehashed it, since it was checked
        raise _stale() from None


async def _password_step(sessions: SessionBackend, guard: LoginGuard, db_path: str | None, request: Request,
                         username: str, password: str, device: str | None) -> SignIn:
    def look(conn: sqlite3.Connection) -> tuple[_Config, int | None, str | None, bool, str, str]:
        config, login = _config(conn), credentials.find_login(conn, username)
        uid = None if login is None else login["user_id"]
        address = client_address(request, config.proxies)
        remembered = uid is not None and device is not None and credentials.device_remembered(conn, uid, device)
        account = (credentials.device_key(device) if remembered and device is not None
                   else credentials.sign_in_key(conn, uid, username, address))
        return config, uid, None if login is None else login["username"], remembered, address, account

    config, user_id, name, remembered, address, account = await _db(db_path, look)
    limits = _limits(config, account, address)
    async with guard.attempt(db_path, limits):
        async with hash_slot():
            checked = await _db(db_path, lambda conn: credentials.login_password(conn, user_id, password))
        if checked is None or user_id is None:
            await _db(db_path, lambda conn: guard.failed(conn, limits, username, address, user_id, name))
            raise ApiError(422, "validation", "name or password is wrong")
    uid = user_id
    if factors.is_complete(("password",), remembered_device=remembered):
        session, cookie = await sessions.login(request, uid, ("password",), checked)
        return SignIn(session, (cookie,), (), config.remember_days)
    owed = await _db(db_path, lambda conn: _second_factors(conn, uid))
    passkey = await _db(db_path, lambda conn: bool(store.list_passkeys(conn, uid, usable=True)))
    if not owed and not passkey:
        raise ApiError(403, "forbidden", "this account has no second sign-in step set up, so it can't sign in: "
                                         "reset its sign-in on the server", forbidden_details("no_second_factor"))
    session, cookie = await sessions.start_half(request, uid, checked)
    return SignIn(session, (cookie,), owed, config.remember_days, passkey)


def _stale() -> ApiError:
    return ApiError(401, "unauthenticated", "that took too long: sign in with name and password again")


@dataclass(frozen=True)
class HalfState:
    """What a second factor is checked with."""
    config: _Config
    name: str                   # the sign-in name
    address: str
    limits: Limits


async def half_state(db_path: str | None, request: Request, half: HalfLogin) -> HalfState:
    """The half login's account, refused (401) once its first factor is gone: looked at before the second one,
    so a half login that a password change, a removed passkey or a revocation ended uses no code up."""
    uid = half.user_id

    def look(conn: sqlite3.Connection) -> tuple[_Config, str, str, str]:
        check_way(conn, "second_factor")        # a second step begun before the switch ends here
        login = store.get_person_login(conn, uid)
        if login is None or credentials.find_login(conn, login["username"]) is None:
            raise _stale()
        if half.password is not None:
            row = store.get_credential(conn, uid, "password")
            if row is None or (row["id"], row["version"]) != half.password:
                raise _stale()
        elif all(k["id"] != half.passkey_id for k in store.list_passkeys(conn, uid, usable=True)):
            raise _stale()
        config, name = _config(conn), login["username"]
        address = client_address(request, config.proxies)
        return config, name, address, credentials.sign_in_key(conn, uid, name, address)

    config, name, address, account = await _db(db_path, look)
    return HalfState(config, name, address, _limits(config, account, address))


async def finish_second(sessions: SessionBackend, db_path: str | None, request: Request, half: HalfLogin,
                        state: HalfState, second: factors.Factor, remember: bool,
                        passkey_id: int | None = None) -> tuple[SignIn, str | None]:
    """The second factor was right: the full session, and a remembered device when one was asked for.
    passkey_id: of a passkey used as the second factor."""
    uid = half.user_id
    first: factors.Factor = "password" if half.password is not None else "passkey_synced"
    checked = half.passkey_id if passkey_id is None else passkey_id
    token: str | None = None
    try:
        session, cookie = await sessions.login(request, uid, (first, second), half.password, checked)
        if remember and state.config.remember_days:
            agent = request.headers.get("user-agent")
            token, _ = await _db(db_path, lambda conn: credentials.remember_device(conn, uid, agent, half.password,
                                                                                   checked))
    except actions.Conflict:            # the password or the passkey changed since it was looked at
        raise _stale() from None
    return SignIn(session, (cookie,), (), state.config.remember_days), token


async def factor_step(sessions: SessionBackend, guard: LoginGuard, db_path: str | None, request: Request,
                      half: HalfLogin, kind: CodeKind, code: str, remember: bool) -> tuple[SignIn, str | None]:
    """The code after a password or a synced passkey. -> the sign-in, and a remembered device's token when one
    was asked for."""
    uid = half.user_id
    state = await half_state(db_path, request, half)
    use = credentials.use_totp if kind == "totp" else credentials.use_recovery_code
    async with guard.attempt(db_path, state.limits):
        if not await _db(db_path, lambda conn: use(conn, uid, code)):
            await _db(db_path, lambda conn: guard.failed(conn, state.limits, state.name, state.address, uid,
                                                         state.name))
            raise ApiError(422, "validation", "that code is wrong")
    return await finish_second(sessions, db_path, request, half, state, kind, remember)
