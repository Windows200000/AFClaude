"""Another computer registering itself (phase 6a S10, docs/phase6a_plan.md §3.7; D-195, D-198).

POST /api/v1/machines/register spends a one-time code of `machine code` through actions.register_machine (the
CLI's write path) and answers the machine token once. No session: the code is the credential. Refused codes
count per client address, in a counter apart from the sign-in's; a full counter answers 429 before the code is
looked at, so it says nothing about the code.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from starlette.requests import Request

import actions
import store
from dashboard import credentials, login
from dashboard.auth import ratelimit
from dashboard.errors import ApiError
from dashboard.security import client_address

RULE = ratelimit.Rule(max_failures=10, window_s=900)


async def register(guard: login.LoginGuard, db_path: str | None, request: Request, code: str,
                   hostname: str) -> dict[str, Any]:
    """-> register_machine's result (with the raw `token`). 410 for any code that can't be used (unknown, used,
    expired, its issuer or machine revoked): one answer. 429 too many refused codes from this address."""
    config = await login._db(db_path, login._config)
    key = credentials.register_key(client_address(request, config.proxies))
    async with guard.attempt(db_path, ((key, RULE),)):
        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            try:
                return actions.register_machine(conn, code, hostname, actor="setup", via="dashboard")
            # InvalidTransition / NotFound: a re-issue code whose machine was revoked meanwhile
            except (actions.RegistrationRefused, store.InvalidTransition, store.NotFound):
                credentials.record_address_failure(conn, key)
                if (ratelimit.reached_limit(credentials.failure_times(conn, key), login._now(), RULE)
                        and guard.alert_due("registrations", login._now())):
                    login.send_alert("Many wrong machine registration codes",
                                     "Someone sent many registration codes that don't work, from one address. No "
                                     "machine was registered by them. If that wasn't you, someone is guessing: "
                                     "check who can reach the dashboard.")
                raise ApiError(410, "gone", "this registration code can't be used (unknown, already used or "
                                            "expired): make a new one") from None
        return await login._db(db_path, work)
