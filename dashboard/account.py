"""The account page's endpoints without their HTTP shapes (phase 6a S7b, docs/phase6a_plan.md §5; D-150, D-162,
D-179): the signed-in person's own sign-in, never anyone else's (every id is looked up among their own rows).

- Replacing the authenticator, making new recovery codes and changing the password need a fresh full sign-in
  (`Endpoint.step_up`: the session's authenticated_at within auth_reauth_window_min; a remembered device never
  starts it). `step_up` opens the window again with password and code, under the sign-in's limits and lockout.
- A change of a factor ends the other sessions and remembered devices (the auth.* actions) and gives this
  session a new id, in one transaction.
- A changed factor raises an alert: with a stolen session it is the one sign the person gets.
- Until the new authenticator's first code arrives only this process's memory holds its seed, and until new
  recovery codes are confirmed as saved only it holds their hashes: the old ones keep working, and a restart
  just means starting over. A confirmation whose answer got lost may be sent again: it stays true for as long
  as nothing newer was begun."""
from __future__ import annotations

import base64
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Generic, TypeVar

import segno
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

import actions
import store
from dashboard import credentials, login
from dashboard.api_types import AccountDevice, AccountResponse, AccountSession
from dashboard.auth import passwords, totp
from dashboard.errors import ApiError

if TYPE_CHECKING:
    from dashboard.routes import Session, SessionBackend

PENDING_TTL_S = 600.0
QR_SCALE = 4
_BROWSERS = (("Edge", r"Edg(e|A|iOS)?/"), ("Opera", r"OPR/"), ("Samsung Internet", r"SamsungBrowser/"),
             ("Firefox", r"Firefox/|FxiOS/"), ("Chrome", r"Chrome/|CriOS/"), ("Safari", r"Safari/"))
_SYSTEMS = (("iPhone", r"iPhone"), ("iPad", r"iPad"), ("Android", r"Android"), ("Windows", r"Windows"),
            ("macOS", r"Mac OS X|Macintosh"), ("ChromeOS", r"CrOS"), ("Linux", r"Linux"))


@dataclass(frozen=True)
class PendingApp:
    user_id: int
    name: str                   # the sign-in name, for the alert
    seed: bytes
    version: int                # of the authenticator it replaces
    expires_at: float           # unix seconds
    done: bool = False          # confirmed and in use (the seed is gone from here): only the answer can be repeated


@dataclass(frozen=True)
class PendingCodes:
    """New recovery codes that wait to be confirmed as saved: only what gets stored, never the codes."""
    user_id: int
    name: str
    set_id: str                 # says which set a confirmation means: asking again replaces the one before
    sealed_pepper: str
    hashes: tuple[str, ...]
    version: int                # of the codes they replace
    expires_at: float
    done: bool = False          # as PendingApp's


P = TypeVar("P", PendingApp, PendingCodes)


class Pending(Generic[P]):
    """What one kind of change holds back until it is confirmed, by session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, P] = {}

    def _sweep(self, now: float) -> None:
        for key in [k for k, p in self._pending.items() if p.expires_at <= now]:
            del self._pending[key]

    def get(self, session_id: str, now: float) -> P | None:
        with self._lock:
            self._sweep(now)
            return self._pending.get(session_id)

    def put(self, session_id: str, pending: P) -> None:
        with self._lock:
            self._sweep(_now())
            self._pending[session_id] = pending

    def drop(self, session_id: str) -> None:
        with self._lock:
            self._pending.pop(session_id, None)

    def move(self, old: str, new: str) -> None:
        """The session has a new id: what it began stays its own."""
        with self._lock:
            pending = self._pending.pop(old, None)
            if pending is not None:
                self._pending[new] = pending


def _now() -> float:
    return store._utcnow().timestamp()


def _user_id(session: Session) -> int:
    if session.principal is None:
        raise RuntimeError("an account endpoint without a signed-in user")
    return session.principal.user_id


def _changed(what: str, name: str) -> None:
    """Tell the owner that a factor was changed (send_alert neither blocks nor raises)."""
    login.send_alert("The sign-in to the dashboard was changed",
                     f"The {what} of the account {name} changed on the dashboard, and the account was signed out "
                     "everywhere else. If its owner didn't do that, someone else is in the account: reset its "
                     "sign-in from a terminal on the server.")


def device_label(agent: str | None) -> str:
    """"Firefox on Linux" from a User-Agent header: enough to tell one's own browsers apart, never the raw
    text (the client chose it)."""
    def first(table: tuple[tuple[str, str], ...]) -> str | None:
        return next((name for name, pattern in table if re.search(pattern, agent or "")), None)

    browser, system = first(_BROWSERS), first(_SYSTEMS)
    if system is None:
        return browser or "Unknown browser"
    return f"{browser or 'Unknown browser'} on {system}"


async def require_fresh_sign_in(db_path: str | None, session: Session) -> None:
    """403 step_up_required unless this session had a full sign-in or step-up within the re-auth window."""
    reauth = await login._db(db_path, lambda conn: actions.AuthLifetimes(conn).reauth)
    at = None if session.authenticated_at is None else store.parse_iso(session.authenticated_at)
    if at is None or store._utcnow() - at > reauth:
        raise ApiError(403, "step_up_required", "confirm that it's you: your password and a code")


def overview(conn: sqlite3.Connection, user_id: int, current: str) -> AccountResponse:
    row = store.get_person_login(conn, user_id)
    if row is None:
        raise RuntimeError(f"user {user_id} has no sign-in")
    app = store.get_credential(conn, user_id, "totp")
    return AccountResponse(
        name=row["username"], app_added_at=None if app is None else app["updated_at"],
        codes_left=store.unused_recovery_codes(conn, user_id),
        sessions=[AccountSession(id=s["id"], label=device_label(s["user_agent"]), last_seen_at=s["last_seen_at"],
                                 current=s["current"])
                  for s in credentials.list_sessions(conn, user_id, current)],
        devices=[AccountDevice(id=d["id"], label=device_label(d["user_agent"]), added_at=d["created_at"],
                               expires_at=d["expires_at"])
                 for d in credentials.list_devices(conn, user_id)])


async def _rotate(sessions: SessionBackend, session: Session, done: tuple[str, ...] | None = None,
                  step_up: bool = False,
                  change: Callable[[sqlite3.Connection], None] | None = None) -> tuple[Session, str]:
    """SessionBackend.rotate, its refusals as API errors (nothing was written then)."""
    try:
        return await sessions.rotate(session, done, step_up=step_up, change=change)
    except actions.Conflict:            # another request replaced the same factor meanwhile
        raise ApiError(409, "conflict", "your sign-in was changed meanwhile: try again") from None
    except (store.InvalidTransition, store.NotFound):
        raise ApiError(401, "unauthenticated", "your session has ended: sign in again") from None


async def step_up(sessions: SessionBackend, guard: login.LoginGuard, apps: Pending[PendingApp],
                  codes: Pending[PendingCodes], db_path: str | None, request: Request, session: Session,
                  password: str, kind: login.CodeKind, code: str,
                  device: str | None) -> tuple[Session, str]:
    """A full authentication again (password and code): the session gets a new id and a fresh window."""
    uid = _user_id(session)
    limits, name, address = await login.account_limits(db_path, request, uid, device)
    use = credentials.use_totp if kind == "totp" else credentials.use_recovery_code
    async with guard.attempt(db_path, limits):
        async with login.hash_slot():
            ok = await login._db(db_path, lambda conn: credentials.check_password(conn, uid, password))
        # a wrong password uses up no code
        if not ok or not await login._db(db_path, lambda conn: use(conn, uid, code)):
            await login._db(db_path, lambda conn: guard.failed(conn, limits, name, address, uid, name))
            raise ApiError(422, "validation", "password or code is wrong")
    new, cookie = await _rotate(sessions, session, ("password", kind), step_up=True)
    apps.move(session.id_sha256, new.id_sha256)
    codes.move(session.id_sha256, new.id_sha256)
    return new, cookie


async def change_password(sessions: SessionBackend, guard: login.LoginGuard, db_path: str | None,
                          request: Request, session: Session, current: str, new: str,
                          device: str | None) -> tuple[Session, str]:
    uid = _user_id(session)
    try:
        passwords.check_rule(new)
    except passwords.PasswordRuleError as e:
        raise ApiError(422, "validation", str(e), {"field": "new_password"}) from None
    limits, name, address = await login.account_limits(db_path, request, uid, device)
    async with guard.attempt(db_path, limits):
        try:
            async with login.hash_slot():
                phc, version = await login._db(
                    db_path, lambda conn: credentials.prepare_password(conn, uid, current, new))
        except credentials.WrongCredential:
            await login._db(db_path, lambda conn: guard.failed(conn, limits, name, address, uid, name))
            raise ApiError(422, "validation", "the current password is wrong",
                           {"field": "current_password"}) from None
    rotated = await _rotate(sessions, session, change=lambda conn: credentials.store_password(
        conn, uid, phc, session.id_sha256, version))
    _changed("password", name)
    return rotated


async def app_begin(apps: Pending[PendingApp], db_path: str | None, session: Session) -> tuple[str, str, str]:
    """A new authenticator to add; nothing is written. -> (the otpauth URI, the seed, the QR code)."""
    uid = _user_id(session)

    def look(conn: sqlite3.Connection) -> tuple[str, int]:
        row, app = store.get_person_login(conn, uid), store.get_credential(conn, uid, "totp")
        if row is None:
            raise RuntimeError(f"user {uid} has no sign-in")
        return row["username"], 0 if app is None else int(app["version"])

    name, version = await login._db(db_path, look)
    seed = totp.new_seed()
    apps.put(session.id_sha256, PendingApp(uid, name, seed, version, _now() + PENDING_TTL_S))
    uri = totp.provisioning_uri(seed, name)
    qr = await run_in_threadpool(lambda: segno.make(uri, error="m").svg_data_uri(scale=QR_SCALE))
    return uri, base64.b32encode(seed).decode("ascii"), qr


async def app_confirm(sessions: SessionBackend, apps: Pending[PendingApp], db_path: str | None, session: Session,
                      code: str) -> tuple[Session, str]:
    """A code of the new authenticator: from now on it is the one. Sent again (the first answer may be lost), it
    says so again whatever the code, and nothing but the session's id changes: an answer about the code would be
    a place to guess the authenticator's codes."""
    uid = _user_id(session)
    pending = apps.get(session.id_sha256, _now())
    if pending is None or pending.user_id != uid:
        raise ApiError(409, "conflict", "this has run out: start over")
    if pending.done:
        return await _repeat(sessions, apps, session)
    seed, version = pending.seed, pending.version

    def change(conn: sqlite3.Connection) -> None:
        credentials.replace_totp(conn, uid, seed, code, session.id_sha256, version=version)

    try:
        new, cookie = await _rotate(sessions, session, change=change)
    except credentials.WrongCredential:
        raise ApiError(422, "validation", "the code is wrong") from None
    apps.drop(session.id_sha256)
    apps.put(new.id_sha256, replace(pending, seed=b"", expires_at=_now() + PENDING_TTL_S, done=True))
    _changed("authenticator app", pending.name)
    return new, cookie


async def _repeat(sessions: SessionBackend, pending: Pending[P], session: Session) -> tuple[Session, str]:
    """The answer to a confirmation once more: another new id and its token."""
    new, cookie = await _rotate(sessions, session)
    pending.move(session.id_sha256, new.id_sha256)
    return new, cookie


async def codes_begin(pending: Pending[PendingCodes], db_path: str | None,
                      session: Session) -> tuple[list[str], str]:
    """A new set of recovery codes to save; nothing is written. -> (the codes, the id their confirmation
    names)."""
    uid = _user_id(session)

    def look(conn: sqlite3.Connection) -> tuple[str, int]:
        row, codes = store.get_person_login(conn, uid), store.get_credential(conn, uid, "recovery_pepper")
        if row is None:
            raise RuntimeError(f"user {uid} has no sign-in")
        return row["username"], 0 if codes is None else int(codes["version"])

    name, version = await login._db(db_path, look)
    codes, sealed_pepper, hashes = await run_in_threadpool(credentials.make_recovery_codes, uid)
    set_id = secrets.token_urlsafe(16)
    pending.put(session.id_sha256, PendingCodes(uid, name, set_id, sealed_pepper, tuple(hashes), version,
                                                _now() + PENDING_TTL_S))
    return codes, set_id


async def codes_confirm(sessions: SessionBackend, pending: Pending[PendingCodes], session: Session,
                        set_id: str) -> tuple[Session, str]:
    """The new codes are saved: from now on they are the ones. Sent again (the first answer may be lost), it says
    so again."""
    uid = _user_id(session)
    held = pending.get(session.id_sha256, _now())
    if held is None or held.user_id != uid or held.set_id != set_id:
        raise ApiError(409, "conflict", "this has run out: start over")
    if held.done:
        return await _repeat(sessions, pending, session)

    def change(conn: sqlite3.Connection) -> None:
        credentials.store_recovery_codes(conn, uid, held.sealed_pepper, held.hashes, session.id_sha256,
                                         held.version)

    new, cookie = await _rotate(sessions, session, change=change)
    pending.drop(session.id_sha256)
    pending.put(new.id_sha256, replace(held, sealed_pepper="", hashes=(), expires_at=_now() + PENDING_TTL_S, done=True))
    _changed("recovery codes", held.name)
    return new, cookie


def _act(conn: sqlite3.Connection, user_id: int, name: str, /, **params: object) -> dict[str, list[int]]:
    result: dict[str, list[int]] = actions.perform(conn, name, params, actor=f"user:{user_id}", via="dashboard")
    return result


def end_session(conn: sqlite3.Connection, user_id: int, current: str, session_id: int) -> int:
    """End one of the person's other sessions. Another's and an unknown one get the same 404."""
    found = next((s for s in credentials.list_sessions(conn, user_id, current) if s["id"] == session_id), None)
    if found is None:
        raise ApiError(404, "not_found", "no such session")
    if found["current"]:
        raise ApiError(409, "conflict", "that is this session: sign out instead")
    return len(_act(conn, user_id, "auth.session_revoke", session_id=session_id)["ended"])


def end_other_sessions(conn: sqlite3.Connection, user_id: int, current: str) -> int:
    try:
        return len(_act(conn, user_id, "auth.session_revoke", user_id=user_id, keep=current)["ended"])
    except store.InvalidTransition:     # this session ended meanwhile
        raise ApiError(401, "unauthenticated", "your session has ended: sign in again") from None


def forget_device(conn: sqlite3.Connection, user_id: int, device_id: int | None) -> int:
    """Forget one remembered device (another's and an unknown one get the same 404), or all (None)."""
    if device_id is not None and all(d["id"] != device_id for d in credentials.list_devices(conn, user_id)):
        raise ApiError(404, "not_found", "no such device")
    return len(_act(conn, user_id, "auth.forget_devices", user_id=user_id, device_id=device_id)["forgotten"])
