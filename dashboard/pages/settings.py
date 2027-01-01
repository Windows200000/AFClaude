"""Settings, Config (docs/phase6c_plan.md §4.7, §4.8, §5 S9). Reading only: setting, resetting and undoing stay for
phase 7b.

Every setting of the registry is read through actions.settings(), the one source of values, defaults and bounds, and
is for owners only (D-149). A secret leaves as whether one is set, never its text, masked or not. "Changed by a
person" is a saved value whose last writer is a signed-in dashboard user: `cli` is also what `afclaude setup` and
AFClaude's own jobs write as, so a change from a terminal is not claimed.

The Settings board reads no endpoint of its own: each tile reads what its page reads (web/src/data/settings.ts), so
a tile can't show what the page would refuse."""
from __future__ import annotations

import re
import sqlite3
from typing import Any

from pydantic import JsonValue

import actions
from dashboard import login
from dashboard.api_types import Model
from dashboard.routes import Call, Endpoint, Reply

_PERSON = re.compile(r"^user:[1-9][0-9]*\Z")


class SettingOut(Model):
    key: str
    section: str
    type: str
    important: bool
    doc: str                            # the registry's line: the page's fallback for a setting it has no text for
    value: JsonValue                    # a secret: whether one is set
    default: JsonValue
    min: float | None
    max: float | None
    choices: tuple[str, ...] | None
    readonly: bool
    by_you: bool                        # a saved value a signed-in person wrote last


class SettingsResponse(Model):
    """GET /api/v1/settings: every setting of the registry, in its order."""
    settings: tuple[SettingOut, ...]


def _out(key: str, entry: dict[str, Any]) -> SettingOut:
    secret = entry["type"] == "secret"
    return SettingOut(
        key=key, section=entry["section"], type=entry["type"], important=entry["important"], doc=entry["doc"],
        value=bool(entry["value"]) if secret else entry["value"],
        default=bool(entry["default"]) if secret else entry["default"],
        min=entry.get("min"), max=entry.get("max"),
        choices=tuple(entry["choices"]) if "choices" in entry else None,
        readonly=bool(entry.get("readonly")),
        by_you=entry["source"] == "db" and _PERSON.match(entry["updated_by"] or "") is not None)


def build(conn: sqlite3.Connection) -> SettingsResponse:
    return SettingsResponse(settings=tuple(_out(key, entry) for key, entry in actions.settings(conn).items()))


async def settings(call: Call) -> Reply:
    return Reply(await login._db(call.ctx.db_path, build))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("settings", "GET", "/api/v1/settings", "session", None, SettingsResponse, settings,
             "Every setting with its value, default and bounds; secrets only as set or not. Owners only.",
             role="owner"),
)
