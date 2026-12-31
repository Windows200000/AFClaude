#!/usr/bin/env python3
"""Server-side sign-in commands of the dashboard (docs/phase6a_plan.md §3.5; D-293, D-439).

    afclaude admin setup-link            a link for the first owner; refused once a person is one
    afclaude admin reset-auth <user_id>  lockout recovery: end the user's sessions and remembered devices,
                                         clear their factors, passkeys and counted failures, print a reset link
    afclaude admin sso-only off          allow every way of signing in again (passwords, passkeys), when the
                                         dashboard's sign-in provider is the only way and doesn't work

A link works once, for 24 h, and a new one ends the old one. It is printed here and nowhere else (only its
hash is stored). Run them in a plain terminal (`docker exec -it afclaude-mcp afclaude admin ...`): they refuse a
Claude chat and a run whose output goes anywhere but a screen. They need AFCLAUDE_PUBLIC_URL, the address the
dashboard is opened at.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import actions  # noqa: E402
import identity  # noqa: E402
import masterkey  # noqa: E402
import store  # noqa: E402
from dashboard import setup  # noqa: E402

URL_ENV = "AFCLAUDE_PUBLIC_URL"


def _need_terminal(command: str) -> None:
    """D-439: links are made only in a normal terminal. A chat's `docker exec` brings no mark of the chat along,
    but no terminal either; nor does a logged run, which would keep a working link in its log."""
    if not identity.at_terminal():
        raise ValueError("sign-in links are made only in a plain terminal, never by a Claude chat or a script "
                         f"(D-439). On the server, type: docker exec -it afclaude-mcp afclaude admin {command}")


def _connect(db_path: str | None) -> sqlite3.Connection:
    """The database with its master key loaded (reset-auth counts the account's failures under it)."""
    path = os.path.abspath(db_path or store.current_db())
    conn = store.connect(path)
    try:
        masterkey.ensure(os.path.dirname(path), conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _public_url() -> str:
    url = os.environ.get(URL_ENV)
    if not url:
        raise ValueError(f"{URL_ENV} is not set: it is the address the dashboard is opened at")
    return url


def setup_link(db_path: str | None) -> int:
    _need_terminal("setup-link")
    url = _public_url()
    conn = _connect(db_path)
    try:
        link = setup.mint_first_owner_link(conn, url)
    finally:
        conn.close()
    print(f"Open this link to become the dashboard's first owner (works once, for 24 h):\n{link}")
    return 0


def reset_auth(user_id: int, db_path: str | None) -> int:
    _need_terminal(f"reset-auth {user_id}")
    url = _public_url()
    conn = _connect(db_path)
    try:
        username, link = setup.reset_auth(conn, user_id, url)
        only = actions.sso_only(conn)
    finally:
        conn.close()
    print(f"{username} (user {user_id}) is signed out everywhere and can't sign in until this link is used to set "
          f"a new password and authenticator (works once, for 24 h):\n{link}")
    if only:
        print("Only single sign-on signs in at the moment: the password will not work until you also run "
              "`afclaude admin sso-only off`.")
    return 0


def sso_only_off(db_path: str | None) -> int:
    if not identity.at_terminal() or identity.in_claude_session(os.environ) or os.environ.get(identity.AGENT_VAR):
        raise ValueError("this is done only in a plain terminal, never by a Claude chat or a script (D-439). On the "
                         "server, type: docker exec -it afclaude-mcp afclaude admin sso-only off")
    conn = _connect(db_path)
    try:
        who = identity.resolve(conn, os.environ)
        done = actions.perform(conn, "auth.sso_only_off", {}, actor=who.actor, via="cli",
                               autonomous=who.autonomous, session=who.session)
    finally:
        conn.close()
    print("Every way of signing in is allowed again." if done["changed"]
          else "Single sign-on only was not on: nothing changed.")
    actions.deliver_alerts(done)              # after the change: a failing alert is reported, the change stays
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", dest="db_path", default=None, help="database path (default: the data folder's)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup-link", help="print a link for the first owner")
    reset = sub.add_parser("reset-auth", help="sign a user out, clear their factors and passkeys, print a reset link")
    reset.add_argument("user_id", type=int)
    only = sub.add_parser("sso-only", help="`sso-only off`: allow passwords and passkeys again")
    only.add_argument("state", choices=["off"])
    args = parser.parse_args(argv)
    try:
        if args.command == "setup-link":
            return setup_link(args.db_path)
        if args.command == "sso-only":
            return sso_only_off(args.db_path)
        return reset_auth(args.user_id, args.db_path)
    except (setup.ClaudeRefused, actions.Forbidden, masterkey.MasterKeyError, store.DataDirError,
            store.InvalidTransition, ValueError, LookupError) as exc:
        print(f"afclaude admin: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
