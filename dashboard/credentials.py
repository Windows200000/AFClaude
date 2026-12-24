"""The local login's factors in the DB (phase 6a S4, docs/phase6a_plan.md §3.2; D-150, D-179): where a password,
a seed or a code is hashed or sealed before it reaches actions.py, and checked against what is stored.
Synchronous, on the caller's connection (the endpoints run them in a thread): the login
(login.py) calls them, the setup (S7) and the account page will.

A user's writes go through actions.perform as that user (via `dashboard`), a failed login as `login`. Secrets
are only ever arguments and return values here: no error, row or audit entry carries one. masterkey.ensure must
have run in the process (the services do at start). Who may do which of these, and after which step-up
(design §9.5), is the endpoint's business.
"""
from __future__ import annotations

import hashlib
import ipaddress
import secrets
import sqlite3
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Any, NamedTuple

import actions
import masterkey
import store
from dashboard.auth import passwords, recovery, totp

TOTP_PURPOSE = masterkey.TOTP_PURPOSE
PEPPER_PURPOSE = masterkey.PEPPER_PURPOSE
FAILURE_PURPOSE = "auth-failure"


class WrongCredential(Exception):
    """The current password, or the code for a new authenticator, is wrong."""


class PasswordRef(NamedTuple):
    """Which password a login step was checked against: its row and version (a change makes a new version)."""
    id: int
    version: int


def _do(conn: sqlite3.Connection, user_id: int, name: str, **params: Any) -> Any:
    return actions.perform(conn, name, {"user_id": user_id, **params}, actor=f"user:{user_id}", via="dashboard")


def _version(conn: sqlite3.Connection, user_id: int, kind: str) -> int:
    """What a replacement is checked against (0 = none yet): of two parallel ones, the second is refused."""
    row = store.get_credential(conn, user_id, kind)
    return int(row["version"]) if row else 0


def _active_person(conn: sqlite3.Connection, user_id: int) -> store.Row | None:
    user = store.get_user(conn, user_id)
    return user if user and user["kind"] == "person" and user["revoked_at"] is None else None


def find_login(conn: sqlite3.Connection, username: str) -> store.Row | None:
    """The login of an active person by name (any case), or None: also for anything that can't be a name."""
    if not actions.USERNAME_RE.match(username):
        return None
    login = store.find_person_login(conn, username)
    return login if login and _active_person(conn, login["user_id"]) else None


# ---------------------------------------------------------------- password

def check_password(conn: sqlite3.Connection, user_id: int | None, password: str) -> bool:
    """Whether `password` is this user's. None (an unknown name), a revoked user or one without a password
    costs the same hashing and is False."""
    row = None
    if user_id is not None and _active_person(conn, user_id):
        row = store.get_credential(conn, user_id, "password")
    if row is None:
        passwords.verify_dummy(password)
        return False
    return passwords.verify_password(password, row["secret"])


def login_password(conn: sqlite3.Connection, user_id: int | None, password: str) -> PasswordRef | None:
    """check_password for a login: the password that matched (rehashed first when its parameters are old), or
    None. The same hashing cost for every way of failing. The reference is of the row that was verified, never
    of one written meanwhile."""
    row = None
    if user_id is not None and _active_person(conn, user_id):
        row = store.get_credential(conn, user_id, "password")
    if user_id is None or row is None:
        passwords.verify_dummy(password)
        return None
    if not passwords.verify_password(password, row["secret"]):
        return None
    version = row["version"]
    if passwords.needs_rehash(row["secret"]):
        try:
            phc = passwords.hash_password(password)
        except passwords.PasswordRuleError:
            pass        # set under an older rule: it keeps working, old hash and all (rehash_if_needed)
        else:
            version = _do(conn, user_id, "auth.rehash_password", phc=phc, credential_id=row["id"],
                          version=version)["version"]
    return PasswordRef(row["id"], version)


def set_password(conn: sqlite3.Connection, user_id: int, password: str, keep: str | None = None,
                 version: int | None = None) -> Any:
    """passwords.PasswordRuleError for one that breaks the rule. keep: the caller's session (its id's sha256),
    the only one that stays."""
    return _do(conn, user_id, "auth.set_password", phc=passwords.hash_password(password), keep=keep,
               version=version)


def change_password(conn: sqlite3.Connection, user_id: int, current: str, new: str, keep: str) -> Any:
    """The account page's change: the current password first. WrongCredential when it is not it."""
    phc, version = prepare_password(conn, user_id, current, new)
    return store_password(conn, user_id, phc, keep, version)


def prepare_password(conn: sqlite3.Connection, user_id: int, current: str, new: str) -> tuple[str, int]:
    """The change's slow part, outside any write lock: the current password (WrongCredential when it is not it),
    then the new one's hash. -> (the hash, the version it replaces)."""
    row = store.get_credential(conn, user_id, "password")
    if row is None or not passwords.verify_password(current, row["secret"]):
        raise WrongCredential("the current password is wrong")
    return passwords.hash_password(new), row["version"]


def store_password(conn: sqlite3.Connection, user_id: int, phc: str, keep: str, version: int) -> Any:
    return _do(conn, user_id, "auth.set_password", phc=phc, keep=keep, version=version)


def rehash_if_needed(conn: sqlite3.Connection, user_id: int, password: str) -> bool:
    """At login: store the same password under today's parameters when its hash has older ones. -> whether."""
    row = store.get_credential(conn, user_id, "password")
    if row is None or not passwords.needs_rehash(row["secret"]) or not passwords.verify_password(password,
                                                                                               row["secret"]):
        return False
    try:
        phc = passwords.hash_password(password)
    except passwords.PasswordRuleError:
        return False        # set under an older rule: it keeps working (passwords.verify_password), old hash and all
    _do(conn, user_id, "auth.rehash_password", phc=phc, credential_id=row["id"], version=row["version"])
    return True


# ---------------------------------------------------------------- authenticator (TOTP)

def seal_seed(user_id: int, seed: bytes) -> str:
    return masterkey.seal(TOTP_PURPOSE, seed, str(user_id))


def replace_totp(conn: sqlite3.Connection, user_id: int, seed: bytes, code: str, keep: str | None = None,
                 now: float | None = None, version: int | None = None) -> Any:
    """Set a new authenticator once the user has typed a code of it (WrongCredential otherwise); that code
    counts as used. version: of the one it replaces (default: today's)."""
    if version is None:
        version = _version(conn, user_id, "totp")
    step = totp.verify(seed, code, time.time() if now is None else now, None)
    if step is None:
        raise WrongCredential("the code is wrong")
    return _do(conn, user_id, "auth.set_totp", sealed=seal_seed(user_id, seed), step=step, keep=keep,
               version=version)


def use_totp(conn: sqlite3.Connection, user_id: int, code: str, now: float | None = None) -> bool:
    """Whether `code` is a valid, unused code of the user's authenticator; a True one is used up."""
    row = store.get_credential(conn, user_id, "totp")
    if row is None:
        return False
    seed = masterkey.open(TOTP_PURPOSE, row["secret"], str(user_id))
    step = totp.verify(seed, code, time.time() if now is None else now, row["last_step"])
    if step is None:
        return False
    try:
        _do(conn, user_id, "auth.use_totp_step", step=step, credential_id=row["id"], version=row["version"])
    except actions.CodeUsed:
        return False        # another request took it between the check and the write
    return True


# ---------------------------------------------------------------- recovery codes

def make_recovery_codes(user_id: int) -> tuple[list[str], str, list[str]]:
    """-> (the codes to show once, the sealed pepper, their hashes): the last two are auth.set_recovery_codes'."""
    pepper, codes = recovery.new_pepper(), recovery.generate()
    return (codes, masterkey.seal(PEPPER_PURPOSE, pepper, str(user_id)),
            [recovery.hash_code(pepper, c) for c in codes])


def new_recovery_codes(conn: sqlite3.Connection, user_id: int, keep: str | None = None) -> list[str]:
    """Replace the user's recovery codes. -> the new ones, the only time they exist in clear."""
    version = _version(conn, user_id, "recovery_pepper")
    codes, sealed_pepper, hashes = make_recovery_codes(user_id)
    store_recovery_codes(conn, user_id, sealed_pepper, hashes, keep, version)
    return codes


def store_recovery_codes(conn: sqlite3.Connection, user_id: int, sealed_pepper: str, hashes: Sequence[str],
                         keep: str | None, version: int) -> Any:
    """Store a set made by make_recovery_codes. version: of the set it replaces (refused when changed)."""
    return _do(conn, user_id, "auth.set_recovery_codes", sealed_pepper=sealed_pepper, hashes=list(hashes),
               keep=keep, version=version)


def use_recovery_code(conn: sqlite3.Connection, user_id: int, code: str) -> bool:
    """Whether `code` is one of the user's unused recovery codes; a True one is spent."""
    row = store.get_credential(conn, user_id, "recovery_pepper")
    if row is None:
        return False
    stored = store.recovery_code_rows(conn, user_id)
    pepper = masterkey.open(PEPPER_PURPOSE, row["secret"], str(user_id))
    at = recovery.find(pepper, code, [recovery.StoredCode(r["code_hash"], r["used_at"] is not None)
                                      for r in stored])
    if at is None:
        return False
    try:
        _do(conn, user_id, "auth.use_recovery_code", code_id=stored[at]["id"])
    except actions.CodeUsed:
        return False
    return True


# ---------------------------------------------------------------- remembered devices and own sessions

def _token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def remember_device(conn: sqlite3.Connection, user_id: int, user_agent: str | None = None,
                    password: PasswordRef | None = None, passkey_id: int | None = None) -> tuple[str, str]:
    """-> (the device cookie's token, when it expires). password / passkey_id: what this login was checked
    against."""
    token = secrets.token_urlsafe(32)
    res = _do(conn, user_id, "auth.remember_device", token_sha256=_token_sha256(token), user_agent=user_agent,
              password_id=None if password is None else password.id,
              password_version=None if password is None else password.version, passkey_id=passkey_id)
    return token, res["expires_at"]


def _device_live(row: store.Row, lifetimes: actions.AuthLifetimes) -> bool:
    """Not forgotten and inside both its expiry and today's setting (a shortened one applies at once)."""
    created = store.parse_iso(row["created_at"])
    now = store.now_iso()
    return (row.get("revoked_at") is None and row["expires_at"] > now and created is not None
            and store.iso_ms(created + lifetimes.remember_device) > now)


def device_remembered(conn: sqlite3.Connection, user_id: int, token: str) -> bool:
    """Whether this cookie lets the user skip the second factor (never a step-up, factors.py)."""
    row = store.get_remembered_device(conn, _token_sha256(token))
    return (row is not None and row["user_id"] == user_id and _active_person(conn, user_id) is not None
            and _device_live(row, actions.AuthLifetimes(conn)))


def list_devices(conn: sqlite3.Connection, user_id: int) -> list[store.Row]:
    """The user's remembered devices: id, created_at, expires_at, user_agent (auth.forget_devices ends one)."""
    lifetimes = actions.AuthLifetimes(conn)
    return [d for d in store.open_remembered_devices(conn, user_id) if _device_live(d, lifetimes)]


def list_sessions(conn: sqlite3.Connection, user_id: int, current: str | None = None) -> list[store.Row]:
    """The user's live browser sessions: id, current (`current`: the caller's id sha256), created_at,
    last_seen_at, user_agent, factors -- no hashes. auth.session_revoke ends one (session_id) or all but the
    current (user_id, keep)."""
    lifetimes = actions.AuthLifetimes(conn)
    return [{"id": r["id"], "current": r["id_sha256"] == current, "created_at": r["created_at"],
             "last_seen_at": r["last_seen_at"], "user_agent": r["user_agent"], "factors": r["factors"]}
            for r in store.open_auth_sessions(conn, user_id)
            if r["kind"] == "full" and actions.auth_session_state(r, lifetimes) == "live"]


# ---------------------------------------------------------------- failed logins (dashboard.auth.ratelimit)

def account_key(username: str) -> str:
    """The rate limit's key of a login name, known or not (keyed by the master key: what was typed into the
    name field can't be searched for in a DB copy)."""
    return masterkey.mac(FAILURE_PURPOSE, b"account\0" + username.lower().encode("utf-8", "surrogatepass"))


def address_key(address: str) -> str:
    """The rate limit's key of a client address: an IPv6 one counts as its /64 (one client owns all of it), an
    IPv4 one written as IPv6 as itself."""
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        name = address              # not an address (a test client, a socket path): its own key
    else:
        v4 = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else ip
        name = str(v4) if v4 is not None else str(ipaddress.ip_network((int(ip), 64), strict=False))
    return masterkey.mac(FAILURE_PURPOSE, b"address\0" + name.encode("utf-8", "surrogatepass"))


def register_key(address: str) -> str:
    """The key of an address's refused machine registrations: a counter apart from the sign-in's."""
    return masterkey.mac(FAILURE_PURPOSE, b"register\0" + address_key(address).encode())


def device_key(token: str) -> str:
    """The limit's account key of a browser with a live remembered device: its own counter, so others' failures
    under the account's name can't lock it out."""
    return masterkey.mac(FAILURE_PURPOSE, b"device\0" + token.encode("utf-8", "surrogatepass"))


def passkey_key(credential_id: bytes) -> str:
    """The limit's account key of a sign-in that starts with a passkey, whether anyone has the credential or not:
    a counter apart from the name's, so passwords guessed under a name don't lock its passkeys out."""
    return masterkey.mac(FAILURE_PURPOSE, b"passkey\0" + credential_id)


def _known_key(username: str, place: str) -> str:
    return masterkey.mac(FAILURE_PURPOSE, b"known\0" + (account_key(username) + place).encode("ascii"))


def sign_in_keys(conn: sqlite3.Connection, user_id: int, username: str) -> list[str]:
    """Every key sign_in_key can give for this person today (admin reset-auth clears them)."""
    return [account_key(username), *(_known_key(username, place) for place in store.known_addresses(conn, user_id))]


def sign_in_key(conn: sqlite3.Connection, user_id: int | None, username: str, address: str) -> str:
    """The limit's account key of a sign-in under `username` from `address`: the name's, or, where this person
    completed a full sign-in within actions.KNOWN_ADDRESS_KEEP, a counter of name and address alone, so others'
    failures under the name can't lock them out there."""
    place = address_key(address)
    since = store.iso_ms(store._utcnow() - actions.KNOWN_ADDRESS_KEEP)
    if user_id is None or not store.address_known(conn, user_id, place, since):
        return account_key(username)
    return _known_key(username, place)


def record_failure(conn: sqlite3.Connection, username: str, address: str, account: str | None = None) -> None:
    """One failed attempt the rate limit let through. account: the account key to count it under, when it is
    not the name's (device_key, sign_in_key)."""
    actions.perform(conn, "auth.record_failure", {"keys": [account or account_key(username), address_key(address)]},
                    actor="login", via="dashboard")


def record_address_failure(conn: sqlite3.Connection, key: str) -> None:
    """One failed attempt that names no account (a setup link's token), under an address_key."""
    actions.perform(conn, "auth.record_failure", {"keys": [key]}, actor="login", via="dashboard")


def failure_times(conn: sqlite3.Connection, key: str) -> list[float]:
    """The failures under `key` as ratelimit.retry_after takes them (unix seconds, oldest first)."""
    since = store.iso_ms(store._utcnow() - actions.FAILURE_KEEP)
    return [datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
            for at in store.auth_failure_times(conn, key, since)]
