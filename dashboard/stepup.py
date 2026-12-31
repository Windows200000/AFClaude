"""Step-up (phase 6b P7, docs/phase6b_plan.md §3.8): "confirm it's you" before a high-impact write. The
dispatcher asks `require_fresh` for every Endpoint.step_up; the ways to pass it are here (provider sign-in
in dashboard/oidc_login.py):
  - a hardware passkey alone (auth/stepup/passkey/begin|finish);
  - two different factors (auth/stepup/factor): two of password, code (authenticator app or recovery code)
    and passkey answer. A synced passkey is one factor only (D-159);
  - the sign-in provider, asked to sign the person in again (auth/stepup/oidc/begin).
A remembered device never counts. Success rotates the session's id and opens the window again
(account._rotate); it never extends the login's lifetime. A wrong password, code or passkey answers 422
(never 401: the person is still signed in) and counts under the sign-in's limits and lockout."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING

from fido2.webauthn import AuthenticatorData
from pydantic import JsonValue
from starlette.requests import Request

import actions
import store
from dashboard import account, credentials, login, mds_cache, oidc_login, passkey_store, webauthn
from dashboard.api_types import AssertionCredential, RequestOptions
from dashboard.auth import factors
from dashboard.errors import ApiError

if TYPE_CHECKING:
    from dashboard.routes import Session, SessionBackend

WRONG = "password, code or passkey is wrong"
NOT_ALONE = "this passkey doesn't confirm it on its own: use it together with your password or a code"


def _user_id(session: Session) -> int:
    if session.principal is None:
        raise RuntimeError("a step-up of a session without a login")
    return session.principal.user_id


def methods(pk: webauthn.Passkeys, conn: sqlite3.Connection, user_id: int) -> dict[str, JsonValue]:
    """The 403's details: `methods` this person can confirm with ("passkey", "factor", "oidc") and `factors`,
    what they have for the two-factor one. While the list of security keys is missing or too old, a hardware
    passkey is one factor, as passkeys.check_assertion counts it: named "passkey_synced" like that one."""
    listed = pk.keeper.current(conn)
    alone = listed is not None and not listed.too_old_for_hardware_login(store._utcnow(), mds_cache.max_age_days(conn))
    keys = store.list_passkeys(conn, user_id, usable=True)
    password = store.get_credential(conn, user_id, "password") is not None
    codes = login._second_factors(conn, user_id)
    synced = any(k["kind"] == "synced" or not alone for k in keys)
    found: list[JsonValue] = []
    if alone and any(k["kind"] == "hardware" for k in keys):
        found.append("passkey")
    if password + bool(codes) + synced >= 2:
        found.append("factor")
    config = oidc_login.read_config(conn)
    if config.enabled and store.has_identity(conn, user_id, config.issuer):
        found.append("oidc")
    have: list[JsonValue] = [*(["password"] if password else []), *codes, *(["passkey_synced"] if synced else [])]
    return {"methods": found, "factors": have}


async def require_fresh(pk: webauthn.Passkeys, db_path: str | None, session: Session) -> None:
    """403 step_up_required unless this session had a full sign-in or step-up within the re-auth window. One in
    the future (the clock was set back) doesn't count: the window would stay open as long as the jump."""
    reauth = await login._db(db_path, lambda conn: actions.AuthLifetimes(conn).reauth)
    at = None if session.authenticated_at is None else store.parse_iso(session.authenticated_at)
    if at is not None and timedelta(0) <= store._utcnow() - at <= reauth:
        return
    uid = _user_id(session)
    details = await login._db(db_path, lambda conn: methods(pk, conn, uid))
    raise ApiError(403, "step_up_required", "confirm that it's you first", details)


async def rotate(sessions: SessionBackend, apps: account.Pending[account.PendingApp],
                 codes: account.Pending[account.PendingCodes], session: Session,
                 done: tuple[factors.Factor, ...] | None = None,
                 change: Callable[[sqlite3.Connection], None] | None = None,
                 oidc_sid: str | None = None, fresh: bool = True) -> tuple[Session, str]:
    """A passed step-up: a new session id with a fresh window, taking its open account changes along. `done`: the
    factors just shown, None to keep the session's (the provider's way, whose checks `change` makes in the
    rotation's transaction; `oidc_sid`: the provider session it ended up in). fresh False: a new id that keeps the
    window as it is (linking the account to the provider)."""
    new, cookie = await account._rotate(sessions, session, done, step_up=fresh, change=change, oidc_sid=oidc_sid)
    apps.move(session.id_sha256, new.id_sha256)
    codes.move(session.id_sha256, new.id_sha256)
    return new, cookie


def _look(conn: sqlite3.Connection, session_id: str, user_id: int,
          credential_id: bytes) -> tuple[passkey_store.Claimed, store.Row | None, bytes]:
    """The open step-up challenge (used up here), and the named passkey if it is this person's."""
    claimed = webauthn._claim(conn, session_id, "stepup", user_id)
    row = passkey_store.usable(conn, credential_id)
    if row is not None and row["user_id"] != user_id:
        row = None
    return claimed, row, store.webauthn_handle(conn, user_id)


def _checked_passkey(pk: webauthn.Passkeys, conn: sqlite3.Connection, row: store.Row,
                     auth_data: AuthenticatorData) -> factors.Factor:
    """webauthn._judge for a signed-in person: a refusal is 422. -> the factor the passkey counts as."""
    try:
        check = webauthn._judge(pk, conn, row, auth_data)
    except ApiError as e:
        if e.status != 401:
            raise
        raise ApiError(422, "validation", e.message) from None
    return "passkey_hw" if check.counts_as == "hardware" else "passkey_synced"


async def passkey_begin(pk: webauthn.Passkeys, db_path: str | None, request: Request,
                        session: Session) -> RequestOptions:
    uid = _user_id(session)
    await webauthn.limit_begin(pk, db_path, request)

    def work(conn: sqlite3.Connection) -> RequestOptions:
        rows = store.list_passkeys(conn, uid, usable=True)
        if not rows:
            raise ApiError(409, "conflict", "you have no passkey that can be used")
        challenge = passkey_store.begin_challenge(conn, session_id=session.id_sha256, purpose="stepup",
                                                  uv="required", user_id=uid)
        return webauthn._request_options(pk, challenge, rows)

    return await login._db(db_path, work)


async def passkey_finish(pk: webauthn.Passkeys, sessions: SessionBackend, guard: login.LoginGuard,
                         apps: account.Pending[account.PendingApp], codes: account.Pending[account.PendingCodes],
                         db_path: str | None, request: Request, session: Session, sent: AssertionCredential,
                         device: str | None) -> tuple[Session, str]:
    """A hardware passkey, alone."""
    uid = _user_id(session)
    limits, name, address = await login.account_limits(db_path, request, uid, device)
    credential_id, response = webauthn._assertion(sent)
    claimed, row, handle = await login._db(db_path, lambda conn: _look(conn, session.id_sha256, uid, credential_id))
    async with guard.attempt(db_path, limits):
        auth_data = await login._db(db_path, lambda conn: webauthn._signed(
            pk, claimed, credential_id, response, row, handle, handle_required=False))
        if auth_data is None or row is None:
            await login._db(db_path, lambda conn: guard.failed(conn, limits, name, address, uid, name))
            raise ApiError(422, "validation", WRONG)
        counted = await login._db(db_path, lambda conn: _checked_passkey(pk, conn, row, auth_data))
    if not factors.is_complete((counted,), step_up=True):
        raise ApiError(422, "validation", NOT_ALONE)
    return await rotate(sessions, apps, codes, session, (counted,))


async def factor(pk: webauthn.Passkeys, sessions: SessionBackend, guard: login.LoginGuard,
                 apps: account.Pending[account.PendingApp], codes: account.Pending[account.PendingCodes],
                 db_path: str | None, request: Request, session: Session, password: str | None,
                 kind: login.CodeKind | None, code: str | None, passkey: AssertionCredential | None,
                 device: str | None) -> tuple[Session, str]:
    """Two of password, code and passkey answer."""
    if (code is None) != (kind is None) or sum(x is not None for x in (password, code, passkey)) != 2:
        raise ApiError(422, "validation", "send two of: password, code (with its kind), passkey")
    uid = _user_id(session)
    limits, name, address = await login.account_limits(db_path, request, uid, device)
    credential_id, response = webauthn._assertion(passkey) if passkey is not None else (b"", None)
    looked = (None if passkey is None else
              await login._db(db_path, lambda conn: _look(conn, session.id_sha256, uid, credential_id)))
    done: list[factors.Factor] = []
    async with guard.attempt(db_path, limits):
        async def refuse() -> ApiError:
            await login._db(db_path, lambda conn: guard.failed(conn, limits, name, address, uid, name))
            return ApiError(422, "validation", WRONG)

        # the code comes last: a wrong password or passkey uses up no code
        if password is not None:
            async with login.hash_slot():
                if not await login._db(db_path, lambda conn: credentials.check_password(conn, uid, password)):
                    raise await refuse()
            done.append("password")
        if looked is not None:
            claimed, row, handle = looked
            auth_data = await login._db(db_path, lambda conn: webauthn._signed(
                pk, claimed, credential_id, response, row, handle, handle_required=False))
            if auth_data is None or row is None:
                raise await refuse()
            done.append(await login._db(db_path, lambda conn: _checked_passkey(pk, conn, row, auth_data)))
        if code is not None and kind is not None:
            use = credentials.use_totp if kind == "totp" else credentials.use_recovery_code
            if not await login._db(db_path, lambda conn: use(conn, uid, code)):
                raise await refuse()
            done.append(kind)
    if not factors.is_complete(done, step_up=True):
        raise RuntimeError(f"two step-up factors that don't complete a sign-in: {done}")
    return await rotate(sessions, apps, codes, session, tuple(done))
