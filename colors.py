"""Colours (D-457, D-472, D-473, D-496, D-557) and what is kept per person (docs/phase7_plan.md §3.4b):
what is a colour, which ids the meaning colours and the picker's checks have (the page's own, dashboard/web/src
palette.ts and colorMath.ts; a test compares), the colours for everyone and a person's own. A project's colour
for everyone stays in projects.color; the meaning colours and checks for everyone, with their version, are one
`meta` entry; everything of one person is a `user_preferences` row. Reads only: actions.py writes."""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Final

import store

HEX: Final = re.compile("#[0-9A-Fa-f]{6}")
ROLE_IDS: Final = ("done", "finishing", "warnings", "errors", "waiting", "app")
CHECK_IDS: Final = ("others", "status", "deutan", "protan", "tritan", "mono", "contrast", "high")
SHARED_KEY: Final = "shared_colors"                     # the `meta` entry
FOLLOWS: Final = "shared"               # a person's entry for a project: asked about, the colour for everyone counts
OWN_ON: Final = "own_colors"
CHECKS_KEY: Final = "checks"
GUIDE_DONE: Final = "guide_done"
PROJECT_PREFIX: Final = "color:project:"
ROLE_PREFIX: Final = "color:role:"


def is_color(value: object) -> bool:
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def check_list(value: object) -> list[str]:
    """The picker's checks that are on, in the page's order."""
    if not isinstance(value, list) or not all(isinstance(v, str) and v in CHECK_IDS for v in value):
        raise ValueError(f"checks must be a list of {', '.join(CHECK_IDS)}")
    return [c for c in CHECK_IDS if c in value]


def shared(conn: sqlite3.Connection) -> dict[str, Any]:
    """{version, roles: {id: colour} (only changed ones), checks: list | None (all of them)}."""
    raw = store.get_meta(conn, SHARED_KEY)
    if raw is None:
        return {"version": 0, "roles": {}, "checks": None}
    doc = json.loads(raw)
    return {"version": int(doc["version"]), "roles": dict(doc["roles"]), "checks": doc["checks"]}


def project_entries(prefs: dict[str, Any]) -> dict[int, str]:
    """A person's entries for projects: a colour, or FOLLOWS."""
    return {int(k[len(PROJECT_PREFIX):]): str(v) for k, v in prefs.items() if k.startswith(PROJECT_PREFIX)}


def own_project_colors(conn: sqlite3.Connection, user_id: int) -> dict[int, str]:
    """What this person sees in place of the colour for everyone; nothing while own colours are off."""
    prefs = store.preferences(conn, user_id)
    if prefs.get(OWN_ON) is not True:
        return {}
    return {pid: color for pid, color in project_entries(prefs).items() if is_color(color)}
