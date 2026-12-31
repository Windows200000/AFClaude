"""The setup/* endpoints behind a sign-in link (docs/phase6a_plan.md §3.5; dashboard/setup.py makes the links):
`check` says what the link is; `begin` takes the password and hands out a new authenticator; `confirm` takes a
code of it, spends the link and writes the account, all in one transaction (two browsers: one winner; any
failure leaves nothing behind and the link usable). Between the two only this process's memory holds the
registration (the password's hash, the seed): a restart loses it and the page starts over. If the answer to
`confirm` is lost on the way, the same browser gets it again for a code of the same authenticator (Pending.codes).
A token that leads nowhere counts against the address's sign-in limit; a real link works whatever others tried from that address.
"""
from __future__ import annotations

import base64
import sqlite3
import threading
from dataclasses import dataclass, replace

import segno
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

import actions
import store
from dashboard import credentials, login, setup
from dashboard.api_types import LinkKind
from dashboard.auth import passwords, totp
from dashboard.errors import ApiError

PENDING_TTL_S = 600.0
REPEAT_MISSES = 5               # wrong codes until a finished registration's recovery codes are forgotten
QR_SCALE = 4


@dataclass(frozen=True)
class Pending:
    code_hash: str
    link: setup.Link
    username: str
    phc: str
    seed: bytes
    expires_at: float           # unix seconds
    codes: tuple[str, ...] = ()  # confirmed: the recovery codes, in case the answer never arrived
    misses: int = 0             # wrong codes since then


class Registrations:
    """The registrations of one app, by pre-session: begun, or confirmed within PENDING_TTL_S."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}

    def get(self, session_id: str, now: float) -> Pending | None:
        with self._lock:
            for key in [k for k, p in self._pending.items() if p.expires_at <= now]:
                del self._pending[key]
            return self._pending.get(session_id)

    def put(self, session_id: str, pending: Pending) -> None:
        with self._lock:
            self._pending[session_id] = pending

    def drop(self, session_id: str) -> None:
        with self._lock:
            self._pending.pop(session_id, None)


@dataclass(frozen=True)
class Begun:
    username: str
    kind: LinkKind
    provisioning_uri: str
    seed_base32: str
    qr_svg: str                 # a data: image


def _now() -> float:
    return store._utcnow().timestamp()


def _dead(link: setup.Link) -> ApiError:
    if link.state == "expired":
        return ApiError(404, "not_found", "this link has expired: make a new one")
    return ApiError(404, "not_found", "this link isn't valid: it was used or replaced; make a new one")


def _name_taken() -> ApiError:
    return ApiError(409, "conflict", "that username is taken")


async def status(db_path: str | None) -> bool:
    """Whether a person is an owner already (the first-owner setup is done)."""
    return await login._db(db_path, store.has_person_owner)


async def check(guard: login.LoginGuard, db_path: str | None, request: Request, token: str) -> setup.Link:
    """What `token` leads to; nothing is spent. 429 after too many unknown ones from this address. A real link is
    looked up first and never limited: 256 bit can't be guessed, and behind a proxy that isn't named in the
    settings everyone shares one address, so a stranger's junk would keep the owner out."""
    if setup.TOKEN_RE.match(token):
        link = await login._db(db_path, lambda conn: setup.find_link(conn, setup.hash_token(token)))
        if link.state != "unknown":
            return link
    limits = await login.address_limits(db_path, request)
    async with guard.attempt(db_path, limits):
        await login._db(db_path, lambda conn: guard.failed_link(conn, limits))
    return setup.UNKNOWN


async def open_link(guard: login.LoginGuard, db_path: str | None, request: Request, token: str,
                    username: str | None) -> tuple[setup.Link, str]:
    """The open link `token` leads to, and the account's sign-in name (chosen now for the first owner)."""
    link = await check(guard, db_path, request, token)
    if link.state != "open" or link.kind is None:
        raise _dead(link)
    await login.require_way(db_path, "first_owner_link" if link.kind == "first_owner" else "reset_link")
    if link.username is not None:               # a reset link: the account has its name
        if username is not None and username.casefold() != link.username.casefold():
            raise ApiError(422, "validation", "this link is for another account")
        return link, link.username
    if username is None or not actions.USERNAME_RE.match(username):
        raise ApiError(422, "validation", "a username is 1-64 ASCII letters, digits, dots, dashes or "
                                          "underscores, starting with a letter or digit")
    name: str = username
    if await login._db(db_path, lambda conn: store.find_person_login(conn, name)) is not None:
        raise _name_taken()
    return link, name


async def begin(regs: Registrations, guard: login.LoginGuard, db_path: str | None, request: Request,
                session_id: str, token: str, username: str | None, password: str) -> Begun:
    """Check the link, the name and the password; keep the registration for `confirm`. Nothing is written."""
    link, name = await open_link(guard, db_path, request, token, username)
    if link.kind is None:
        raise RuntimeError("an open setup link without a kind")
    try:
        passwords.check_rule(password)
    except passwords.PasswordRuleError as e:
        raise ApiError(422, "validation", str(e)) from None
    async with login.hash_slot():
        phc = await run_in_threadpool(passwords.hash_password, password)
    seed = totp.new_seed()
    regs.put(session_id, Pending(setup.hash_token(token), link, name, phc, seed, _now() + PENDING_TTL_S))
    uri = totp.provisioning_uri(seed, name)
    return Begun(name, link.kind, uri, base64.b32encode(seed).decode("ascii"),
                 segno.make(uri, error="m").svg_data_uri(scale=QR_SCALE))


def _write(conn: sqlite3.Connection, pending: Pending, step: int) -> tuple[list[str], dict[str, object] | None]:
    """Spend the link and write the account. -> (the recovery codes, what the owner grant returned)."""
    granted = None
    with store.transaction(conn):
        link = setup.find_link(conn, pending.code_hash)
        if link.state != "open" or (link.kind, link.user_id) != (pending.link.kind, pending.link.user_id):
            raise _dead(link)
        login.check_way(conn, "first_owner_link" if link.kind == "first_owner" else "reset_link")

        def act(name: str, **params: object) -> dict[str, object]:
            result: dict[str, object] = actions.perform(conn, name, params, actor="setup", via="dashboard")
            return result

        act("setup.claim_code", id=link.id, kind=link.kind, user_id=link.user_id)
        user_id: object = link.user_id
        if link.kind == "first_owner":
            if store.find_person_login(conn, pending.username) is not None:
                raise _name_taken()
            user_id = act("user.create_person", label=pending.username, username=pending.username)["user_id"]
        if not isinstance(user_id, int):
            raise RuntimeError("the setup link names no user")
        codes, sealed_pepper, hashes = credentials.make_recovery_codes(user_id)
        act("auth.set_password", user_id=user_id, phc=pending.phc, version=0)
        act("auth.set_totp", user_id=user_id, sealed=credentials.seal_seed(user_id, pending.seed), step=step,
            version=0)
        act("auth.set_recovery_codes", user_id=user_id, sealed_pepper=sealed_pepper, hashes=hashes, version=0)
        if link.kind == "first_owner":
            granted = act("grant.set", user_id=user_id, scope="owner")      # last: it closes the setup
        store.end_spending_link(conn)
    return codes, granted


async def confirm(regs: Registrations, db_path: str | None, session_id: str, code: str) -> tuple[str, list[str]]:
    """A code of the new authenticator (it counts as used). -> (the sign-in name, the recovery codes). Sent again
    by the same pre-session (the first answer may be lost), a code of that authenticator gets the same answer and
    nothing is written; signing in ends the pre-session and with it this."""
    pending = regs.get(session_id, _now())
    if pending is None:
        raise ApiError(409, "conflict", "this setup has run out: start over")
    step = totp.verify(pending.seed, code, _now(), None)
    if step is None:
        if pending.codes:
            if pending.misses + 1 >= REPEAT_MISSES:
                regs.drop(session_id)
            else:
                regs.put(session_id, replace(pending, misses=pending.misses + 1))
        raise ApiError(422, "validation", "the code is wrong")
    if pending.codes:
        return pending.username, list(pending.codes)
    codes, granted = await login._db(db_path, lambda conn: _write(conn, pending, step))
    regs.put(session_id, replace(pending, phc="", codes=tuple(codes), expires_at=_now() + PENDING_TTL_S))
    actions.deliver_alerts(granted, login.send_alert)       # send_alert doesn't block or raise: the codes get out
    return pending.username, codes
