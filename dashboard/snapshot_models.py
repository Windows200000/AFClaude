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


# ---- usage, next_run, threshold, runner (phase 3a)

class Meter(Section_):
    percent: float
    resets_at: str | None


class Budget(Section_):
    mode: str | None
    go: bool | None
    reason: str | None
    last_mile_auto_h: float | None = None   # what "auto" gives the last stretch now


class Usage(Section_):
    age_minutes: float
    session: Meter | None = None
    weekly: Meter | None = None
    budget: Budget


class Start(Section_):
    at: str | None
    kind: str | None
    label: str | None
    reason: str | None
    predicted_end: float | None = None      # expected weekly % at the reset, from that start


class NextRun(Start):
    expected: Start | None


class Value(Section_):
    value: float | None


class ThresholdLine(Section_):
    active: float | None
    dynamic_default: float | None
    override: float | None


class ThresholdNow(Section_):
    predicted_end: float | None             # expected weekly % at the reset
    threshold: float | None


class ModelError(Section_):
    status: str
    rmse: float | None = None
    n: int | None = None


class Threshold(Section_):
    model_error: ModelError | None = None
    ratio: Value
    full_session_cost: Value
    threshold: ThresholdLine
    now: ThresholdNow | None = None


class Automation(Section_):
    paused: bool
    install: bool


class Running(Section_):
    job: str
    key: str | None
    started_at: str


class Runner(Section_):
    automation: Automation
    running: list[Running]
    heartbeat_at: str | None


# ---- fill, context, review, limits, split (Home and Hours)

class LastFill(Section_):
    start: str | None = None
    end: str | None = None
    session_start_pct: float | None
    session_end_pct: float | None


class Fill(Section_):
    n: int
    busy_full_min: float | None = None
    recent_empty_to_full_min: float | None = None
    last: LastFill | None = None


class Fillup(Section_):
    planned: bool
    reason: str | None = None
    at: str | None = None


class FillSection(Section_):
    fill: Fill
    fillup: Fillup
    expected_start: Start | None


class Live(Section_):
    context: int | None
    estimated: bool = False
    threshold: int
    break_even: int
    cache_expires_at: str | None = None
    warm: bool = False
    reread_cost: float | None = None        # percent of a session
    reread_weekly: float | None = None      # percent of the week
    amber_cost: float | None = None         # reread_cost from which it is amber, red (D-618, D-684)
    red_cost: float | None = None
    fresh_cost: float | None = None         # percent of a session a start after a clear costs (D-700)
    fresh_weekly: float | None = None
    fresh_estimated: bool = False
    amber_tokens: int | None = None         # the context from which it is amber; red at threshold (D-618)
    fresh_clears: int = 0                   # earlier clears behind the usual cost of a fresh start
    fresh_usual: float | None = None        # percent of a session, their median
    fresh_amber: float | None = None        # fresh_cost from which it is amber, red
    fresh_red: float | None = None


class Context(Section_):
    live: Live | None


class ProjectContext(Section_):
    """One project's own values (D-603, D-608): None where its sessions have nothing measured."""
    project_id: int
    context: int | None = None
    threshold: int | None = None
    amber_tokens: int | None = None
    fresh_cost: float | None = None
    fresh_clears: int = 0
    fresh_usual: float | None = None
    fresh_amber: float | None = None
    fresh_red: float | None = None
    error: str | None = None


class Contexts(Section_):
    projects: list[ProjectContext]


class Review(Section_):
    at: str | None = None            # None: nothing scheduled
    which: str | None
    label: str | None


class LimitsFigures(Section_):
    ratio_pref: float | None = None
    windows_per_week_pref: float | None = None
    windows_left_pref: float | None = None
    total_pct_week: float | None = None
    as_of: str | None = None


class Limits(Section_):
    limits: LimitsFigures | None


class SplitShare(Section_):
    status: str | None
    method: str | None
    afclaude_pct_week: float | None
    owner_pct_week: float | None
    as_of: str | None


class Split(Section_):
    split: SplitShare | None


# ---- usual, runtime, host (Hours, Chats, Server)

class Usual(Section_):
    usual: dict[str, list[list[int]]] | None    # mon..sun: [from, to] minutes after midnight in `zone`; None: not known yet
    zone: str
    days: int                                   # of history


class SessionState(Section_):
    session_id: str
    kind: str
    project_id: int | None
    tmux: str | None
    alive: bool | None
    state: Literal["working", "saving", "waiting", "done"] | None
    error: str | None


class Runtime(Section_):
    sessions: list[SessionState]


class Disk(Section_):
    place: Literal["data", "claude", "projects"]
    free_bytes: int
    total_bytes: int


class Host(Section_):
    disks: list[Disk]
    database_bytes: int
    app_version: str | None
    claude_version: str | None


class HistoryGap(Section_):
    start: str
    end: str | None                 # None: until now


class History(Section_):
    """What the WAL archives can restore (rollback.ranges)."""
    oldest: str | None
    newest: str | None
    unreadable: int
    gaps: list[HistoryGap]


# ---- login, holds: what Home's signed-out card and a held message say

class Login(Section_):
    text: str | None                # None: the login isn't expired


class Held(Section_):
    id: int
    until: str


class Holds(Section_):
    held: list[Held]


MODELS: dict[str, type[Section_]] = {
    "usage": Usage, "next_run": NextRun, "threshold": Threshold, "runner": Runner, "eta": Eta, "fill": FillSection,
    "context": Context, "contexts": Contexts, "review": Review, "limits": Limits, "split": Split, "usual": Usual, "runtime": Runtime,
    "host": Host, "history": History, "login": Login, "holds": Holds}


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
