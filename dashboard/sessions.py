"""Browser sessions (phase 6a W5, docs/phase6a_plan.md §3.5; design §9.5, §9.8; D-162, D-179).

Logged-in sessions are server-side rows (store.py's auth_sessions, written through actions.py), so a
session is revocable at once and listable (F11); the browser holds only the cookie:

  __Host-afc_session=<id>; Path=/; Max-Age=<absolute lifetime>; Secure; HttpOnly; SameSite=Lax

The id is 256 random bits (secrets.token_urlsafe(32)); only its sha256 is stored. It rotates at
login, at step-up and at every factor change (a new row; the old one ends 'rotated'). The CSRF
token is derived from the id (HMAC-SHA256 keyed by it), so `me` can hand it out again after a
reload without the token being stored; the row keeps its sha256, which each write's X-CSRF-Token
is checked against through the session. A token from another session never matches.

A pre-session (an anonymous browser's cookie before login) is NOT a row: a W5 review found that a
row per cookieless GET /me let an unauthenticated flood hold write locks (BEGIN IMMEDIATE) with no
limit, which the runners' fail-stop on DB errors (D-235) turns into an outage. Instead it is a
stateless token -- `<payload>.<mac>`, payload = a random nonce plus an expiry, mac = HMAC-SHA256 of
the payload keyed by a key derived from the master key (masterkey.mac; it survives a restart, and
masterkey.ensure() must have run) -- verified on read with no DB access at all; nothing is stored, nothing to prune. Its CSRF token is derived exactly as a full session's
(HMAC-SHA256 keyed by the raw cookie value), so the binding is the same: unguessable without having
seen `me`'s response, and specific to this one token. The caller (routes.me) only starts one when
Sec-Fetch-Site says the request is same-origin, none, or absent (dashboard.security.pre_session_ok),
so a cross-site flood never even reaches the signing step.

A half login (the password checked, the second factor owed; S6) is the same kind of token with the
user and the id and version of the password it was checked against in its payload; after a passkey that
doesn't count alone (6b) the user and that passkey's id, signed in a context of its own. It names no
principal; the factor step, auth.session_login and auth.remember_device refuse once that password
changed or that passkey is gone or disabled. It can't be revoked before it expires (auth_idle_timeout_min, at most HALF_MAX), but is worth
nothing without a fresh one-time code.

SessionStore is the app's SessionBackend (routes.py): each request's cookie is looked up (an
unknown, ended, idle, expired or tampered/expired-pre-session is no session: refused at once, no
grace), last_seen is written at most once a minute, and the user is resolved through the `roles`
hook (dashboard.access over 5a's users and grants: person or machine, the highest role; an unknown or
revoked user's session counts as no session). start_half / login / logout are what the sign-in
endpoints call, rotate what a step-up and a factor change will. Lifetimes are the auth_*
settings (actions.AuthLifetimes); a login also prunes sessions past their end plus a short retention
(actions.SESSION_PRUNE_RETENTION, finding 2 of the same review).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta, timezone

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

import actions
import masterkey
import store
from dashboard.access import Access
from dashboard.auth import factors as auth_factors
from dashboard.credentials import PasswordRef
from dashboard.login import client_key
from dashboard.routes import HalfLogin, Principal, Session

log = logging.getLogger("dashboard")

COOKIE = "__Host-afc_session"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")      # token_urlsafe(32): 43 characters, no padding
# a pre-session token: 24 bytes (16-byte nonce + 8-byte expiry, ms since epoch) then a full
# HMAC-SHA256 tag, both base64url without padding (32 and 43 characters); "." never appears in
# base64url, so the two shapes can't collide and a lookup can tell them apart without the DB.
PRE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32}\.[A-Za-z0-9_-]{43}$")
# a half-login token: nonce, expiry, then user id, password row id and its version (8 bytes each)
HALF_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{64}\.[A-Za-z0-9_-]{43}$")
CSRF_CONTEXT = b"afclaude csrf token v1"
PRE_CONTEXT = b"afclaude pre-session token v1"
HALF_CONTEXT = b"afclaude half-login token v1"
HALF_PASSKEY_CONTEXT = b"afclaude half-login token v1 passkey"
HALF_MAX = timedelta(minutes=15)
PRE_PURPOSE = "pre-session"     # masterkey.mac's purpose for both

Roles = Callable[[int], Awaitable[Principal | None]]      # None: this user may not be signed in


def new_id() -> str:
    return secrets.token_urlsafe(32)


def id_sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def csrf_token(raw: str) -> str:
    mac = hmac.new(raw.encode("ascii"), CSRF_CONTEXT, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def csrf_sha256(raw: str) -> str:
    return hashlib.sha256(csrf_token(raw).encode("ascii")).hexdigest()


def cookie_header(raw: str, max_age_s: int) -> str:
    if not (ID_RE.match(raw) or PRE_TOKEN_RE.match(raw) or HALF_TOKEN_RE.match(raw)):
        raise ValueError("not a session id")
    return f"{COOKIE}={raw}; Path=/; Max-Age={max_age_s}; Secure; HttpOnly; SameSite=Lax"


def clear_cookie_header() -> str:
    return f"{COOKIE}=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax"


def cookie_id(request: Request) -> str | None:
    """The request's logged-in session id, when it carries a well-formed one (never a pre-session
    token: login's `replaces` only ever ends a stored row)."""
    raw = request.cookies.get(COOKIE)
    return raw if raw is not None and ID_RE.match(raw) else None


def _pre_b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _pre_b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _pre_mac(key: bytes | None, context: bytes, payload: bytes) -> bytes:
    """key None: derived from the master key (masterkey.ensure() must have run). Tests pass one in."""
    if key is None:
        return bytes.fromhex(masterkey.mac(PRE_PURPOSE, context + payload))
    return hmac.new(key, context + payload, hashlib.sha256).digest()


def _signed(key: bytes | None, context: bytes, expires_at: datetime, extra: bytes = b"") -> str:
    payload = secrets.token_bytes(16) + int(expires_at.timestamp() * 1000).to_bytes(8, "big") + extra
    return f"{_pre_b64(payload)}.{_pre_b64(_pre_mac(key, context, payload))}"


def _verified(key: bytes | None, context: bytes, raw: str, now: datetime) -> bytes | None:
    """The payload of a correctly signed token not yet past its expiry, else None."""
    payload_b64, mac_b64 = raw.split(".")
    payload = _pre_b64d(payload_b64)
    if not hmac.compare_digest(_pre_mac(key, context, payload), _pre_b64d(mac_b64)):
        return None
    expires_at = datetime.fromtimestamp(int.from_bytes(payload[16:24], "big") / 1000, tz=timezone.utc)
    return payload if now < expires_at else None


def new_pre_token(key: bytes | None, expires_at: datetime) -> str:
    """A fresh pre-session token good until `expires_at` (no DB row: see the module docstring)."""
    return _signed(key, PRE_CONTEXT, expires_at)


def pre_token_live(key: bytes | None, raw: str, now: datetime) -> bool:
    """Whether `raw` (already matched against PRE_TOKEN_RE) is a correctly signed pre-session token
    not yet past its expiry. A bad signature and a stale token are refused alike: no session, no
    grace (as an unknown or expired full session row)."""
    return _verified(key, PRE_CONTEXT, raw, now) is not None


def new_half_token(key: bytes | None, expires_at: datetime, user_id: int, password: PasswordRef | None,
                   passkey_id: int | None = None) -> str:
    """Exactly one of password and passkey_id: the first factor checked."""
    if password is not None and passkey_id is None:
        context, numbers = HALF_CONTEXT, (user_id, password.id, password.version)
    elif password is None and passkey_id is not None:
        context, numbers = HALF_PASSKEY_CONTEXT, (user_id, passkey_id, 0)
    else:
        raise ValueError("a half login rests on a password or on a passkey")
    return _signed(key, context, expires_at, b"".join(n.to_bytes(8, "big") for n in numbers))


def half_login(key: bytes | None, raw: str, now: datetime) -> HalfLogin | None:
    """What a half-login token (already matched against HALF_TOKEN_RE) says, or None as pre_token_live."""
    for context in (HALF_CONTEXT, HALF_PASSKEY_CONTEXT):
        payload = _verified(key, context, raw, now)
        if payload is None:
            continue
        uid, pid, version = (int.from_bytes(payload[i:i + 8], "big") for i in (24, 32, 40))
        if context == HALF_CONTEXT:
            return HalfLogin(uid, PasswordRef(pid, version))
        return HalfLogin(uid, None, pid)
    return None


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


def _factor_names(done: Sequence[str]) -> list[str]:
    names = list(done)
    unknown = set(names) - auth_factors.FACTORS
    if unknown or not names or len(set(names)) != len(names):
        raise ValueError(f"bad login factors {names!r}")
    return names


class SessionStore:
    """The sessions of one database (`db_path`, None = store.DB_PATH)."""

    def __init__(self, db_path: str | None, roles: Roles | None = None, pre_key: bytes | None = None) -> None:
        """pre_key: the key of the stateless tokens (tests); None: derived from the master key."""
        if pre_key is not None and len(pre_key) != 32:
            raise ValueError("pre_key must be 32 bytes")
        self.db_path = db_path
        self.pre_key = pre_key
        self.roles = roles if roles is not None else Access(db_path).principal

    def _connect(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    # --- the SessionBackend of routes.py ----------------------------------------------------------

    async def authenticate(self, request: Request) -> Session | None:
        raw = request.cookies.get(COOKIE)
        if raw is None:
            return None
        if PRE_TOKEN_RE.match(raw):
            # stateless: no DB row, no roles hook (a pre-session never has a user)
            if not pre_token_live(self.pre_key, raw, store._utcnow()):
                return None
            return Session(id_sha256=id_sha256(raw), csrf_token=csrf_token(raw), principal=None)
        if HALF_TOKEN_RE.match(raw):
            half = half_login(self.pre_key, raw, store._utcnow())
            if half is None:
                return None
            return Session(id_sha256=id_sha256(raw), csrf_token=csrf_token(raw), principal=None,
                           factors=("password" if half.password is not None else "passkey_synced",), half=half)
        if not ID_RE.match(raw):
            return None
        row = await run_in_threadpool(self._lookup, raw)
        if row is None:
            return None
        principal: Principal | None = None
        if row["user_id"] is not None:
            principal = await self.roles(row["user_id"])
            if principal is None:
                return None
            if principal.user_id != row["user_id"]:
                raise RuntimeError(f"the roles hook answered for user {principal.user_id}, not {row['user_id']}")
        return Session(id_sha256=row["id_sha256"], csrf_token=csrf_token(raw), principal=principal,
                       factors=tuple(row["factors"]), authenticated_at=row["authenticated_at"])

    def _lookup(self, raw: str) -> store.Row | None:
        conn = self._connect()
        try:
            row = store.get_auth_session(conn, id_sha256(raw))
            if row is None:
                return None
            if not hmac.compare_digest(row["csrf_sha256"], csrf_sha256(raw)):
                raise RuntimeError(f"session {row['id']}: its CSRF hash doesn't belong to its id")
            if actions.auth_session_state(row, actions.AuthLifetimes(conn)) != "live":
                return None
            if store._utcnow() - _seen(row) >= actions.TOUCH_EVERY:
                actions.auth_session_touch(conn, row["id"])
            return row
        finally:
            conn.close()

    async def start_pre(self, request: Request) -> tuple[Session, str]:
        """A fresh pre-session for an anonymous browser: no row (see the module docstring), good for
        auth_idle_timeout_min (the setting is still read on every call, as a login's lifetimes are --
        D-162: a changed setting takes effect at once, not from the next restart)."""
        idle = await run_in_threadpool(self._pre_idle)
        raw = new_pre_token(self.pre_key, store._utcnow() + idle)
        return Session(id_sha256=id_sha256(raw), csrf_token=csrf_token(raw), principal=None), \
            cookie_header(raw, int(idle.total_seconds()))

    async def start_half(self, request: Request, user_id: int, password: PasswordRef | None,
                         passkey_id: int | None = None) -> tuple[Session, str]:
        """The first factor done (the password, or a passkey that doesn't count alone): a half-login token with
        a new id, as long-lived as a pre-session, at most HALF_MAX (it can't be revoked, so a long idle timeout
        must not stretch it)."""
        idle = min(await run_in_threadpool(self._pre_idle), HALF_MAX)
        raw = new_half_token(self.pre_key, store._utcnow() + idle, user_id, password, passkey_id)
        return Session(id_sha256(raw), csrf_token(raw), None,
                       ("password" if password is not None else "passkey_synced",),
                       half=HalfLogin(user_id, password, passkey_id)), cookie_header(raw, int(idle.total_seconds()))

    def _pre_idle(self) -> timedelta:
        conn = self._connect()
        try:
            return actions.AuthLifetimes(conn).idle
        finally:
            conn.close()

    # --- what the sign-in, step-up and logout endpoints call ----------------------------------------

    async def login(self, request: Request, user_id: int, done: Sequence[str],
                    password: PasswordRef | None = None, passkey_id: int | None = None) -> tuple[Session, str]:
        """A completed login (the caller applied the factor rule): a new full session replacing the
        browser's current one. password: the one checked, required with the factor "password" (refused,
        actions.Conflict, when it changed since). passkey_id: the passkey the login was checked with (refused
        likewise once it is gone or disabled). -> the session (its user unresolved: principal None
        until the next request) and its Set-Cookie value."""
        names, old, raw = _factor_names(done), cookie_id(request), new_id()
        if ("password" in names) != (password is not None):
            raise ValueError("a login with a password names the password it checked, and only then")

        def run() -> int:
            conn = self._connect()
            try:
                actions.perform(conn, "auth.session_login",
                                {"user_id": user_id, "id_sha256": id_sha256(raw), "csrf_sha256": csrf_sha256(raw),
                                 "factors": names, "replaces": id_sha256(old) if old is not None else None,
                                 "user_agent": _user_agent(request), "address_key": client_key(conn, request),
                                 "password_id": None if password is None else password.id,
                                 "password_version": None if password is None else password.version,
                                 "passkey_id": passkey_id},
                                actor=f"user:{user_id}", via="dashboard")
                return _max_age(conn)
            finally:
                conn.close()
        max_age = await run_in_threadpool(run)
        return Session(id_sha256(raw), csrf_token(raw), None, tuple(names)), cookie_header(raw, max_age)

    async def login_with(self, request: Request, done: Sequence[str],
                         who: Callable[[sqlite3.Connection], tuple[int, str | None, bool]]) -> tuple[Session, str]:
        """login() for a sign-in whose user comes out of writes of its own (OIDC: the identity and its groups).
        `who` makes them and returns (user id, the provider's session id, whether the person authenticated there
        during this sign-in: only then the re-auth window opens), in the same transaction as the new session, so a
        refusal of either leaves nothing behind."""
        names, old, raw = _factor_names(done), cookie_id(request), new_id()

        def write(conn: sqlite3.Connection) -> None:
            with store.transaction(conn):
                user_id, oidc_sid, oidc_fresh = who(conn)
                actions.perform(conn, "auth.session_login",
                                {"user_id": user_id, "id_sha256": id_sha256(raw), "csrf_sha256": csrf_sha256(raw),
                                 "factors": names, "replaces": id_sha256(old) if old is not None else None,
                                 "user_agent": _user_agent(request), "address_key": client_key(conn, request),
                                 "oidc_sid": oidc_sid, "oidc_fresh": oidc_fresh}, actor=f"user:{user_id}", via="dashboard")

        def run() -> int:
            conn = self._connect()
            try:
                store.retrying(lambda: write(conn), conn)
                return _max_age(conn)
            finally:
                conn.close()
        max_age = await run_in_threadpool(run)
        return Session(id_sha256(raw), csrf_token(raw), None, tuple(names)), cookie_header(raw, max_age)

    async def rotate(self, session: Session, done: Sequence[str] | None = None, *, step_up: bool = False,
                     change: Callable[[sqlite3.Connection], None] | None = None,
                     oidc_sid: str | None = None) -> tuple[Session, str]:
        """A new id for the session (a step-up, `step_up=True`, or a factor change, `done` = the
        factors from now on). change: the factor change's writes, in the rotation's transaction, so both
        happen or neither. oidc_sid: the provider session a step-up there ended up in.
        -> the new session and its Set-Cookie value."""
        if session.principal is None:
            raise ValueError("a pre-session has no login to rotate")
        user_id, raw = session.principal.user_id, new_id()
        names = _factor_names(done) if done is not None else None

        def write(conn: sqlite3.Connection) -> list[str]:
            with store.transaction(conn):
                if change is not None:
                    change(conn)
                out = actions.perform(conn, "auth.session_rotate",
                                {"id_sha256": session.id_sha256, "new_id_sha256": id_sha256(raw),
                                 "new_csrf_sha256": csrf_sha256(raw), "factors": names,
                                 "authenticated": step_up, "oidc_sid": oidc_sid}, actor=f"user:{user_id}", via="dashboard")
                return list(out["factors"])

        def run() -> tuple[list[str], int]:
            conn = self._connect()
            try:
                # the transaction is the unit to repeat: inside it perform has one try only
                return store.retrying(lambda: write(conn), conn), _max_age(conn)
            finally:
                conn.close()
        kept, max_age = await run_in_threadpool(run)
        return Session(id_sha256(raw), csrf_token(raw), session.principal, tuple(kept)), cookie_header(raw, max_age)

    async def logout(self, session: Session) -> str:
        """End the session (one that another request ended meanwhile is signed out as well). -> the Set-Cookie
        value that clears the cookie."""
        if session.principal is None:
            raise ValueError("a pre-session has no login to sign out of")
        user_id = session.principal.user_id

        def run() -> None:
            conn = self._connect()
            try:
                actions.perform(conn, "auth.session_logout", {"id_sha256": session.id_sha256},
                                actor=f"user:{user_id}", via="dashboard")
            except store.InvalidTransition:
                log.info("sign-out: the session had ended already")
            finally:
                conn.close()
        await run_in_threadpool(run)
        return clear_cookie_header()


def _seen(row: store.Row) -> datetime:
    seen = store.parse_iso(row["last_seen_at"])
    if seen is None:
        raise ValueError(f"session {row['id']} has no last_seen_at")
    return seen


def _max_age(conn: sqlite3.Connection) -> int:
    """The cookie's Max-Age: the absolute lifetime (the server decides validity on every request)."""
    return int(actions.AuthLifetimes(conn).absolute.total_seconds())
