"""The stored side of passkeys (phase 6b P2, docs/phase6b_plan.md §3.3, §3.5; D-159, D-293): what the
ceremony endpoints (P3, P4) call around dashboard.auth.passkeys' checks. Every write is an actions.py action
(auth.challenge_*, passkey.*); this module makes the challenge, picks the actor, turns a Classification into
the stored row and sends the alerts.

A ceremony: begin_challenge() -> the browser answers -> claim_challenge() (single use, BEFORE the answer is
checked) -> passkeys.classify / check_assertion -> register() / assertion_checked().
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

import actions
import store
from dashboard.auth import passkeys

CHALLENGE_BYTES = 32
Send = Callable[[str, str], object]        # (subject, body): login.send_alert


@dataclass(frozen=True)
class Claimed:
    challenge: bytes
    uv: str                                # "required" | "preferred" | "discouraged", as begun
    user_id: Optional[int]


def session_hash(session_id: str) -> str:
    """What a challenge is bound to: the hash of the (pre-)session's id."""
    if not session_id:
        raise ValueError("a challenge needs a session")
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def _perform(conn: sqlite3.Connection, name: str, params: Mapping[str, Any], actor: str) -> Any:
    return actions.perform(conn, name, params, actor=actor, via="dashboard")


def _ceremony_actor(purpose: str, user_id: Optional[int]) -> str:
    return purpose if purpose in ("login", "setup") else f"user:{user_id}"


def _alerted(result: dict[str, Any], send: Optional[Send]) -> dict[str, Any]:
    if send is None:
        from dashboard import login        # late: the web process's sender (threaded, never raises)
        send = login.send_alert
    actions.deliver_alerts(result, send)
    return result


def begin_challenge(conn: sqlite3.Connection, *, session_id: str, purpose: str, uv: str,
                    user_id: Optional[int] = None) -> bytes:
    """A new random challenge for this session and purpose (register | login | factor | stepup | setup),
    replacing the open one; valid for actions.CHALLENGE_TTL. -> the challenge."""
    challenge = secrets.token_bytes(CHALLENGE_BYTES)
    _perform(conn, "auth.challenge_begin",
             {"session_sha256": session_hash(session_id), "purpose": purpose, "challenge": challenge.hex(), "uv": uv,
              "user_id": user_id}, _ceremony_actor(purpose, user_id))
    return challenge


def claim_challenge(conn: sqlite3.Connection, *, session_id: str, purpose: str,
                    user_id: Optional[int] = None) -> Claimed:
    """Use up the open challenge (user_id as it was begun). actions.Conflict: none open, used, replaced,
    expired, or another session's or purpose's."""
    out = _perform(conn, "auth.challenge_claim",
                   {"session_sha256": session_hash(session_id), "purpose": purpose, "user_id": user_id},
                   _ceremony_actor(purpose, user_id))
    return Claimed(bytes.fromhex(out["challenge"]), out["uv"], out["user_id"])


def register(conn: sqlite3.Connection, user_id: int, found: passkeys.Classification, *, credential_id: bytes,
             public_key: bytes, transports: Sequence[str] = (), label: Optional[str] = None, setup: bool = False,
             keep: Optional[str] = None, send: Optional[Send] = None) -> dict[str, Any]:
    """Save a classified registration. public_key: the COSE key's CBOR. setup: called by the setup page,
    inside the transaction that spends its link. keep: the session id hash a usable one leaves signed in. A
    refused classification raises ValueError.
    -> the action's {passkey, ended_sessions, forgotten_devices, alerts}; passkey["pending_until"] set = synced, to be
    confirmed (show passkeys.SYNCED_WARNING)."""
    if found.kind == "refused":
        raise ValueError(f"this passkey was refused: {found.reason}")
    params = {"user_id": user_id, "credential_id": credential_id.hex(), "public_key": public_key.hex(),
              "sign_count": found.sign_count, "aaguid": found.aaguid, "kind": found.kind, "reason": found.reason,
              "backup_eligible": found.backup_eligible, "backed_up": found.backed_up,
              "attestation_format": found.attestation_format, "mds_serial": found.mds_serial,
              "mds_description": found.mds_description, "mds_key_id": found.mds_key_id,
              "transports": list(transports), "label": label, "keep": keep}
    return _alerted(_perform(conn, "passkey.register", params, "setup" if setup else f"user:{user_id}"), send)


def confirm(conn: sqlite3.Connection, user_id: int, passkey_id: int, *, setup: bool = False,
            keep: Optional[str] = None, send: Optional[Send] = None) -> dict[str, Any]:
    """Make a pending synced passkey usable (actions.Conflict after its time)."""
    return _alerted(_perform(conn, "passkey.confirm", {"user_id": user_id, "passkey_id": passkey_id, "keep": keep},
                             "setup" if setup else f"user:{user_id}"), send)


def rename(conn: sqlite3.Connection, user_id: int, passkey_id: int, label: str) -> dict[str, Any]:
    out: dict[str, Any] = _perform(conn, "passkey.rename",
                                   {"user_id": user_id, "passkey_id": passkey_id, "label": label}, f"user:{user_id}")
    return out


def remove(conn: sqlite3.Connection, user_id: int, passkey_id: int, *, keep: Optional[str] = None,
           send: Optional[Send] = None) -> dict[str, Any]:
    """Delete one's own passkey (a pending one: cancel)."""
    return _alerted(_perform(conn, "passkey.remove", {"user_id": user_id, "passkey_id": passkey_id, "keep": keep},
                             f"user:{user_id}"), send)


def stored(row: Mapping[str, Any]) -> passkeys.StoredPasskey:
    """A passkeys row as check_assertion takes it."""
    return passkeys.StoredPasskey(kind=row["kind"], backup_eligible=bool(row["backup_eligible"]),
                                  sign_count=row["sign_count"], aaguid=row["aaguid"], mds_key_id=row["mds_key_id"])


def usable(conn: sqlite3.Connection, credential_id: bytes) -> Optional[store.Row]:
    """The passkey an assertion names, if a ceremony may use it: not pending, not disabled, and its person not
    revoked."""
    row = store.find_passkey(conn, credential_id)
    if row is None or row["pending_until"] is not None or row["disabled_at"] is not None:
        return None
    user = store.get_user(conn, row["user_id"])
    return None if user is None or user["revoked_at"] is not None else row


def assertion_checked(conn: sqlite3.Connection, row: Mapping[str, Any], check: passkeys.AssertionCheck, *,
                      send: Optional[Send] = None) -> None:
    """Record check_assertion's verdict on `row` (from usable()): an accepted one stores the counter, backup
    state and last use (actions.Conflict if the row changed meanwhile: refuse the sign-in); a refused one
    switches the passkey off and alerts where the check says so."""
    ids = {"user_id": row["user_id"], "passkey_id": row["id"]}
    if check.ok:
        _perform(conn, "passkey.used", {**ids, "old_count": row["sign_count"], "sign_count": check.sign_count,
                                        "backed_up": check.backed_up}, f"user:{row['user_id']}")
    elif check.disable:
        _alerted(_perform(conn, "passkey.disable", {**ids, "reason": check.reason}, "login"), send)
    elif check.alert:
        _alerted({"alerts": [{"subject": "A passkey sign-in to the dashboard was refused",
                              "body": f"A sign-in with a passkey of user {row['user_id']} was refused: "
                                      f"{check.message}"}]}, send)
