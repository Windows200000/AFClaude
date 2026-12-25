"""The status snapshot's sections as the web side reads them (docs/phase6c_plan.md §3.3): one model per section,
checked on every read. The rows are written by status_snapshot.py on the runner side; no model code is imported here.

read(conn, now) gives every known section as a Section: `data` (the model) when it was built and fits, else
`error` (the builder's error, or the model's: that one is a bug and is logged). One section's failure never breaks
another's. A section is `stale` when it is older than three times its cadence (store.SNAPSHOT_CADENCE). A section
with no row yet is simply absent from the result.

The models declare what the pages read; other keys of a payload are ignored (the payloads are the quickview's
blocks, which carry more)."""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

import store

log = logging.getLogger("afclaude.web")


class Section_(BaseModel):
    """Base of the payload models."""
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)


# ---- eta: every open stage's cumulative ETA, in execution order (stage_eta.gather; D-213)

class StageEta(Section_):
    id: int
    sessions: float | None          # session windows this stage needs
    source: str                     # estimate | history | fallback | agreed
    cum_sessions: float | None
    done_at: str | None             # ISO 8601 UTC; None: unknown
    eta_days: float | None          # None: unknown
    eta: str                        # "~3 d" | "<1 d" | "?" | an agreed date's words
    this_week: bool                 # done before the weekly reset


class Eta(Section_):
    """A group of stages (a phase): done with its last open stage, the largest eta_days; "?" if any is None."""
    status: Literal["ok", "unknown"]
    reason: str | None
    text: str                       # the assumptions in one line
    sessions_per_day: float | None
    gate_sessions_per_week: float | None
    stages: list[StageEta]


MODELS: dict[str, type[Section_]] = {"eta": Eta}


@dataclass(frozen=True)
class Section:
    name: str
    computed_at: str
    stale: bool
    data: Section_ | None
    error: str | None


def _section(name: str, row: store.Row, now: datetime) -> Section:
    model = MODELS[name]
    at = store.parse_iso(str(row["computed_at"]))
    every = store.SNAPSHOT_CADENCE.get(name, store.SNAPSHOT_DEFAULT_CADENCE)
    stale = at is None or (now - at).total_seconds() > 3 * every
    data: Section_ | None = None
    error: str | None = None
    if row["state"] != "ok":
        error = str(row["error"])
    else:
        try:
            data = model.model_validate_json(str(row["payload"]))
        except ValidationError as e:
            where = ", ".join(".".join(str(p) for p in x["loc"]) or "(payload)" for x in e.errors()[:5])
            error = f"the section does not fit its model ({where})"
            log.error("status snapshot section %s does not fit its model: %s", name, where)
    return Section(name, str(row["computed_at"]), stale, data, error)


def read(conn: sqlite3.Connection, now: datetime) -> dict[str, Section]:
    """{name: Section} of the known sections that have a row."""
    return {name: _section(name, row, now) for name, row in store.snapshot_rows(conn).items() if name in MODELS}
