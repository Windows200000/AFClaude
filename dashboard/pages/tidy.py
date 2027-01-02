"""The tidy-up part of the Decisions page (D-706 to D-728; docs/phase7_plan.md §5 X5): `tidy`, every section's
suggestions as decision_compaction.page() has them for the temporary dashboard, and `tidy_decide`, yes, no and
undo. Starting a tidy-up and its offer have no server yet.

A section is one project's suggestions, or those for all projects (`project` null). Whoever sees all its
entries reads a suggestion (D-620); who may write the project decides (D-735), for all projects only an owner
(D-708). A suggestion over entries of several projects counts to the section for all, and needs every one."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field

import decision_compaction
import decisions as rules
import store
from dashboard import login, read_views, writes
from dashboard.api_types import Model, Params
from dashboard.errors import ApiError
from dashboard.pages import decisions
from dashboard.routes import Call, Endpoint, Reply

Row = Mapping[str, Any]

PAGE_BYTES = decisions.PAGE_BYTES
Press = Literal["approve", "reject", "undo"]
_CHAT = re.compile(r"chat [0-9a-f]{8}-[0-9a-f-]{27}")      # a whole text holds its source line


class TidyDiff(Model):
    type: Literal["diff"]
    label: str
    # ["same" | "del" | "ins", text], or a long unchanged stretch with its word count
    parts: list[tuple[Literal["same", "del", "ins"], str] | tuple[Literal["fold"], str, int]]


class TidyGone(Model):
    type: Literal["gone"]
    label: str
    text: str


class TidyFrom(Model):
    type: Literal["from"]
    label: str
    pieces: list[tuple[str, str]]       # the numbers a piece comes from (or "new"), the piece


class TidyLost(Model):
    type: Literal["lost"]
    label: str
    texts: list[str]


class TidyNote(Model):
    type: Literal["note"]
    text: str


class TidyList(Model):
    type: Literal["list"]
    label: str
    added: list[str]
    removed: list[str]


class TidyEntry(Model):
    type: Literal["entry"]
    label: str
    title: str
    what: str
    text: str
    also: list[tuple[str, str]]


class TidyDropped(Model):
    who: Literal["yours"]
    pieces: list[list[tuple[str, bool]]]


class TidyReplacedBy(Model):
    kind: Literal["already", "replaced"]
    title: str
    pieces: list[str]


class TidyText(Model):
    title: str
    text: str


class TidyItem(Model):
    id: int
    project: int | None                 # the section; null: for all projects
    kind: Literal["remove", "merge", "shorten", "categories"]
    status: Literal["open", "stale", "approved", "rejected"]
    heading: str
    what: str
    lines: list[str]
    reason: str
    sentence: str
    dropped: list[TidyDropped]
    replaced_by: list[TidyReplacedBy]
    global_note: str | None
    rows: list[TidyDiff | TidyGone | TidyFrom | TidyLost | TidyNote | TidyList | TidyEntry]
    full: list[TidyText]
    saved: int
    stale_why: str | None
    decided_at: str | None
    by_code: bool                       # AFClaude approved it by itself (D-713, D-728): nobody's yes


class TidySection(Model):
    project: int | None
    done: int                           # decided by a person
    total: int                          # done and those still open
    saved: int                          # characters
    last: str | None                    # when the last one was decided


class TidyResponse(Model):
    """GET /api/v1/tidy: the open suggestions and those approved in the last week, with each section's counts."""
    sections: list[TidySection]         # those with any suggestion
    items: list[TidyItem]
    next_after: int | None              # the `after` of the next page; null: nothing left


class TidyParams(Params):
    after: int = Field(default=0, ge=0, le=100_000)


class TidyDecideParams(Params):
    project: int = Field(ge=0)          # 0: for all projects
    n: int = Field(ge=1, le=2**31)


class TidyDecideRequest(Model):
    press: Press


class TidyDecideResponse(Model):
    id: int


def _projects(p: Row) -> list[int | None]:
    """The projects of the entries a proposal changes, as permissions.py reads them."""
    return list(dict.fromkeys(p["before"][i]["project_id"] for i in decision_compaction.changed_ids(p)))


def _section(p: Row) -> int | None:
    projects = _projects(p)
    return projects[0] if len(projects) == 1 else None


def _seen(conn: sqlite3.Connection, reader: read_views.Reader, p: Row) -> bool:
    """May the reader see every entry the suggestion quotes, as it was and as it is?"""
    now = [d for i in p["before"] if (d := store.get_decision_entry(conn, i)) is not None]
    return len(decisions.visible([*p["before"].values(), *now], reader)) == len(p["before"]) + len(now)


def build(conn: sqlite3.Connection, reader: read_views.Reader, after: int) -> TidyResponse:
    seen = [p for p in store.decision_proposals(conn) if _seen(conn, reader, p)]
    keys = {int(p["id"]): _section(p) for p in seen}
    others = decisions.visible(store.list_decision_entries(conn, rules.CURRENT), reader)
    sections: list[TidySection] = []
    cards: list[tuple[int | None, Row]] = []
    for project in sorted(set(keys.values()), key=lambda x: x or 0):
        found = decision_compaction.page(
            conn, shown=lambda p: p["id"] in keys and keys[p["id"]] == project, others=others)
        if not found["open"] and not found["approved"] and not found["total"]:
            continue
        sections.append(TidySection(project=project, done=found["done"], total=found["total"],
                                    saved=found["saved"], last=found["last"]))
        cards += [(project, c) for c in (*found["open"], *found["approved"])]
    items: list[TidyItem] = []
    size = 0
    for project, card in cards[after:]:
        data = {"decided_at": None, "by_code": False, **card, "project": project,
                "full": [{**t, "text": _CHAT.sub("a chat", t["text"])} for t in card["full"]]}
        del data["repeats"]
        item = TidyItem.model_validate_json(json.dumps(data))
        size += len(item.model_dump_json().encode()) + 1
        if size > PAGE_BYTES and items:
            break
        items.append(item)
    end = after + len(items)
    return TidyResponse(sections=sections, items=items, next_after=end if end < len(cards) else None)


def _proposal(conn: sqlite3.Connection, reader: read_views.Reader, number: int) -> Row:
    """The suggestion a press names, if the reader sees it on the page."""
    p = next((x for x in store.decision_proposals(conn) if x["id"] == number), None)
    withdrawn = p is not None and p["status"] == "rejected" and p["decided_by"] == decision_compaction.DUPLICATE_BY
    waits = p is not None and p["status"] != "approved" and decision_compaction.waiting_confirmation(p)
    if p is None or withdrawn or waits or not _seen(conn, reader, p):
        raise ApiError(404, "not_found", "not found")
    return p


async def tidy(call: Call) -> Reply:
    reader = await call.visible_projects()
    params = call.typed_params(TidyParams)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, reader, params.after)))


async def _scope(call: Call) -> int | None:
    """The project the dispatcher checks the editor's role on. For all projects: owners only, and said as 403,
    since everyone with a grant sees those suggestions."""
    reader = await call.visible_projects()
    params = call.typed_params(TidyDecideParams)
    p = await login._db(call.ctx.db_path, lambda conn: _proposal(conn, reader, params.n))
    if params.project != (_section(p) or 0):
        raise ApiError(404, "not_found", "not found")
    projects = _projects(p)
    if None in projects:
        if not read_views.is_owner(reader):
            raise ApiError(403, "forbidden", "Only an owner decides what holds for all projects.")
        return None
    for project in projects[1:]:
        await call.require_project(project, "editor")
    return projects[0]


async def tidy_decide(call: Call) -> Reply:
    press = call.json_body(TidyDecideRequest).press
    number = call.typed_params(TidyDecideParams).n

    def moved(conn: sqlite3.Connection) -> str | None:
        """An entry that went to another project since: undo would pull it back (actions.py compares texts)."""
        p = next(x for x in store.decision_proposals(conn) if x["id"] == number)
        if p["status"] != "approved":
            return None
        return next((i for i in decision_compaction.changed_ids(p)
                     if (d := store.get_decision_entry(conn, i)) is not None
                     and d["project_id"] != p["before"][i]["project_id"]), None)

    if press == "undo" and (did := await login._db(call.ctx.db_path, moved)) is not None:
        raise ApiError(409, "conflict", f"{did} was moved after the approval: undo would lose that change")
    await writes.perform(call, f"decision.compact_{press}", {"proposal": number})
    return Reply(TidyDecideResponse(id=number))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("tidy", "GET", "/api/v1/tidy", "session", None, TidyResponse, tidy,
             "The tidy-up suggestions the reader may see, by section.", role="viewer", params=TidyParams),
    Endpoint("tidy_decide", "POST", "/api/v1/projects/{project}/tidy/{n}", "session", TidyDecideRequest,
             TidyDecideResponse, tidy_decide, "Yes, no or undo for one tidy-up suggestion.", role="editor",
             project=_scope, params=TidyDecideParams, idempotent=True),
)
