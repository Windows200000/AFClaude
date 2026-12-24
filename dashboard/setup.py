"""The links that set up a sign-in (docs/phase6a_plan.md §3.5; D-293, D-172, D-439).

`<public URL>/setup#<token>`: the token is in the fragment, so no server or proxy log sees it. Only its sha256
is stored (setup_codes), it works once, for LINK_TTL_HOURS, and a new link of the same kind (and user) ends the
old one. Two kinds: `first_owner` (whoever opens it becomes the first owner; refused once a person is one) and
`reset` (`afclaude admin reset-auth`: lockout recovery on the server). Neither is ever made from a Claude chat
(D-439). The web half, behind the setup/* endpoints, is dashboard/registration.py.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

import actions
import identity
import store
from dashboard import credentials
from dashboard.api_types import LinkKind, LinkState
from dashboard.security import PublicUrl

TOKEN_BYTES = 32                                  # 256 bit
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}\Z")     # secrets.token_urlsafe(TOKEN_BYTES)
LINK_TTL_HOURS = 24.0


class ClaudeRefused(Exception):
    """A sign-in link was asked for from a Claude chat (D-439)."""


@dataclass(frozen=True)
class Link:
    """What a token leads to. `unknown`: never made, used, replaced, or for something that is no longer there
    (the dashboard has an owner; the reset's user is gone); it says nothing else about itself."""
    state: LinkState
    id: int = 0
    kind: LinkKind | None = None
    user_id: int | None = None
    username: str | None = None                   # a reset link's account


UNKNOWN = Link("unknown")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def reset_account(conn: sqlite3.Connection, user_id: int) -> str | None:
    """The sign-in name of this active person, or None."""
    user, login = store.get_user(conn, user_id), store.get_person_login(conn, user_id)
    if user is None or login is None or user["kind"] != "person" or user["revoked_at"] is not None:
        return None
    return str(login["username"])


def find_link(conn: sqlite3.Connection, code_hash: str) -> Link:
    """The link whose token has this sha256. Spends nothing."""
    row = store.open_setup_code_by_hash(conn, code_hash)
    if row is None:
        return UNKNOWN
    username = None
    if row["kind"] == "reset":
        username = reset_account(conn, row["user_id"])
        if username is None:
            return UNKNOWN
    elif store.has_person_owner(conn):
        return UNKNOWN
    expires = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
    if store._utcnow() >= expires:
        return Link("expired", kind=row["kind"])
    return Link("open", row["id"], row["kind"], row["user_id"], username)


def _refuse_claude(env: Mapping[str, str]) -> None:
    """D-439. An interactive Claude chat on the host acts as the host owner (D-330), which the actions let
    through, so the process's own marks are what tells it from a terminal."""
    if identity.in_claude_session(env) or env.get(identity.AGENT_VAR):
        raise ClaudeRefused("sign-in links are never made from a Claude chat: run this in a plain terminal on the "
                            "server")


def _mint(conn: sqlite3.Connection, who: identity.Identity, kind: LinkKind, user_id: int | None,
          origin: str) -> str:
    token = secrets.token_urlsafe(TOKEN_BYTES)
    actions.perform(conn, "setup.mint_code",
                    {"kind": kind, "user_id": user_id, "code_hash": hash_token(token), "ttl_hours": LINK_TTL_HOURS},
                    actor=who.actor, via="cli", autonomous=who.autonomous, session=who.session)
    return f"{origin}/setup#{token}"


def mint_first_owner_link(conn: sqlite3.Connection, public_url: str,
                          env: Mapping[str, str] | None = None) -> str:
    """-> a fresh first-owner link: print it, never log or store it. Refused once a person is an owner."""
    env = os.environ if env is None else env
    _refuse_claude(env)
    origin = PublicUrl.parse(public_url).origin
    return _mint(conn, identity.resolve(conn, env), "first_owner", None, origin)


def reset_auth(conn: sqlite3.Connection, user_id: int, public_url: str,
               env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Lockout recovery: in one transaction, end every session and remembered device of `user_id`, clear its
    factors, passkeys, open challenges, provider links (auth.clear_factors; a revoked user's links stay) and the
    account's counted sign-in failures, and make a reset link (a crash never leaves the user
    signed out without a way back in). The master key has to be loaded. -> (sign-in name, the link)."""
    env = os.environ if env is None else env
    _refuse_claude(env)
    origin = PublicUrl.parse(public_url).origin          # a bad URL: refused before anything is cleared
    who = identity.resolve(conn, env)     # the actions refuse an autonomous session: it must not make itself a way in
    with store.transaction(conn):
        username = reset_account(conn, user_id)
        if username is None:
            raise LookupError(f"user {user_id} is not a person with a sign-in")
        def act(name: str, **params: object) -> None:
            actions.perform(conn, name, params, actor=who.actor, via="cli", autonomous=who.autonomous,
                            session=who.session)
        act("auth.session_revoke", user_id=user_id)
        keys = credentials.sign_in_keys(conn, user_id, username)       # clear_factors forgets the known addresses
        act("auth.clear_factors", user_id=user_id)
        for i in range(0, len(keys), actions.FAILURE_KEYS_MAX):
            act("auth.clear_failures", user_id=user_id, keys=keys[i:i + actions.FAILURE_KEYS_MAX])
        link = _mint(conn, who, "reset", user_id, origin)
    return username, link
