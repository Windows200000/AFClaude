"""The postbox and putting a notice away (D-634 to D-637), per user. The two writes here are the new dashboard's
first; they go through actions.py (audited), with the dispatcher's session, origin and CSRF checks.

An entry is one audit_log row of another user: a decision they added, changed or confirmed, or a question they
answered. Who that was is the row's actor (`user:<id>`), or, when Claude recorded a decision for a user, the writer
of the inbox message it rests on (the row's `evidence`). Where neither names a signed-in user (the terminal, a
chat's transcript, the temporary dashboard, which all write as "owner"), nothing says it was somebody else, so
there is no entry (docs/phase6c_plan.md "Who did it"). What the reader may see is decided here, at each read."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from starlette.concurrency import run_in_threadpool

import actions
import store
from dashboard import login, read_views
from dashboard.api_types import Model, PageParams
from dashboard.errors import ApiError
from dashboard.pages.home import notice_rows, sized
from dashboard.routes import Call, Endpoint, Reply

ITEMS_LIMIT_DEFAULT = 50
TITLE_MAX = 300
# question.decide writes the entry's own edit / confirm / delete rows just before its own: one press, one entry
SAME_PRESS = timedelta(seconds=5)
DECIDED = {"approve": "Approved", "edit": "Reworded", "reject": "Rejected"}
USER_ACTOR_RE = re.compile(r"^user:([1-9][0-9]{0,17})\Z")
EVIDENCE_RE = re.compile(r"^inbox:([1-9][0-9]{0,17})\Z")


class PostboxParams(PageParams):
    limit: int = ITEMS_LIMIT_DEFAULT


class ChangeOut(Model):
    before: str
    after: str


class PostEntryOut(Model):
    id: int                                 # the audit row: a later change is a new entry
    who: str
    what: Literal["decided", "changed", "answered"]
    project: int | None                     # null: about no single project
    at: str
    title: str                              # the decision's title, or the question
    change: ChangeOut | None
    answer: str | None


class PostProject(Model):
    id: int
    name: str
    color: str
    highlighted: bool


class PostboxResponse(Model):
    """GET /api/v1/postbox: what other users decided or answered and the reader hasn't put away, newest first."""
    items: tuple[PostEntryOut, ...]
    next_before: int | None
    projects: tuple[PostProject, ...]       # the reader's, for the entries' colours


class PostboxPutAwayRequest(Model):
    id: int


class NoticePutAwayRequest(Model):
    id: int
    seen_at: str | None                     # the newest message the card showed; null: now


class PutAwayResponse(Model):
    id: int


@dataclass(frozen=True)
class Entry:
    id: int
    what: Literal["decided", "changed", "answered"]
    user: int
    project: int | None
    at: str
    title: str
    change: ChangeOut | None = None
    answer: str | None = None


def _json(text: object) -> Mapping[str, Any]:
    found = json.loads(text) if isinstance(text, str) and text else None
    return found if isinstance(found, dict) else {}


def who_did(conn: sqlite3.Connection, actor: str, after: Mapping[str, Any]) -> int | None:
    """The signed-in user behind an audit row, None where nothing says who (module docstring)."""
    found = USER_ACTOR_RE.match(actor)
    evidence = after.get("evidence")
    if found is None and isinstance(evidence, str) and (message := EVIDENCE_RE.match(evidence)) is not None:
        row = conn.execute("SELECT created_by FROM inbox_messages WHERE id=?", (int(message.group(1)),)).fetchone()
        found = None if row is None else USER_ACTOR_RE.match(str(row["created_by"]))
    return None if found is None else int(found.group(1))


def change_of(before: Mapping[str, Any], after: Mapping[str, Any]) -> ChangeOut | None:
    """The words before and now, of the first of these the edit changed."""
    for key in ("words", "summary", "title"):
        if key in after:
            return ChangeOut(before=str(before.get(key) or ""), after=str(after.get(key) or ""))
    return None


def entries(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int) -> list[Entry]:
    """The reader's postbox, newest first."""
    since = read_views.first_login(conn, user_id)
    if since is None:
        return []
    away = store.postbox_put_away(conn, user_id)
    anyone = bool(read_views.projects(conn, reader)) or read_views.is_owner(reader)
    rows = conn.execute(
        "SELECT id, ts, actor, action, target_id, before, after FROM audit_log "
        "WHERE target_type IN ('decision', 'task') AND action IN ('decision.add', 'decision.edit', "
        "'decision.confirm', 'question.answer', 'question.decide', 'task.answer') "
        "AND (actor LIKE 'user:%' OR after LIKE '%\"evidence\"%') ORDER BY id DESC").fetchall()
    decided: list[tuple[str, str, datetime]] = []           # (actor, decision id, when) of question.decide
    out: list[Entry] = []
    for row in rows:                                        # newest first: a decide row comes before its parts
        at = store.parse_iso(row["ts"])
        if at is None:
            continue
        action, ident = str(row["action"]), str(row["target_id"])
        task = None
        if action in ("question.answer", "question.decide", "task.answer"):
            task = store.get_task(conn, int(ident))
            if task is None:
                continue
            if action == "question.decide":
                decided.append((str(row["actor"]), str(task["decision_id"]), at))
        elif any(actor == row["actor"] and did == ident and abs(when - at) < SAME_PRESS
                 for actor, did, when in decided):
            continue
        if at < since or int(row["id"]) in away:
            continue
        after = _json(row["after"])
        user = who_did(conn, str(row["actor"]), after)
        if user is None or user == user_id:
            continue
        if task is not None:
            # a question about a decision is the owners' (read_views.open_questions)
            project = None if task["decision_id"] else task["project_id"]
            if not read_views.sees(reader, project):
                continue
            answer = str(after.get("answer") or "")
            if action == "question.decide":
                answer = DECIDED.get(answer, answer)
                if note := after.get("note"):
                    answer += f": {note}"
            out.append(Entry(int(row["id"]), "answered", user, project, str(row["ts"]),
                             str(task["blocked_question"] or task["title"] or "")[:TITLE_MAX], answer=answer))
            continue
        d = store.get_decision_entry(conn, ident)
        if d is None:                                       # deleted since: nothing to lead to
            continue
        project = d["project_id"]
        # the decisions for all projects are everyone's to read (§3.6), as on the past items
        if not (anyone if project is None else read_views.sees(reader, project)):
            continue
        out.append(Entry(int(row["id"]), "decided" if action == "decision.add" else "changed", user, project,
                         str(row["ts"]), str(d["title"]),
                         change=change_of(_json(row["before"]), after) if action == "decision.edit" else None))
    return out


def build(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int,
          params: PostboxParams) -> PostboxResponse:
    names: dict[int, str] = {}

    def out(entry: Entry) -> PostEntryOut:
        if entry.user not in names:
            user = store.get_user(conn, entry.user)
            names[entry.user] = "Someone" if user is None else str(user["label"])
        return PostEntryOut(id=entry.id, who=names[entry.user], what=entry.what, project=entry.project, at=entry.at,
                            title=entry.title, change=entry.change, answer=entry.answer)

    items, next_before = sized(entries(conn, reader, user_id), params.limit, lambda e: e.id, out, params.before)
    return PostboxResponse(items=items, next_before=next_before, projects=tuple(
        PostProject(id=p.id, name=p.name, color=p.color, highlighted=p.highlighted)
        for p in read_views.projects(conn, reader)))


# ---- the endpoints ------------------------------------------------------------------------------

def _user(call: Call) -> int:
    if call.principal is None:
        raise RuntimeError("a session endpoint without a principal")
    return call.principal.user_id


def _perform(db_path: str | None, user_id: int, name: str, params: Mapping[str, Any]) -> None:
    conn = store.connect(db_path)
    try:
        actions.perform(conn, name, params, actor=f"user:{user_id}", via="dashboard")
    finally:
        conn.close()


async def postbox(call: Call) -> Reply:
    params, user = call.typed_params(PostboxParams), _user(call)
    reader = await call.visible_projects()
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, reader, user, params)))


async def postbox_put_away(call: Call) -> Reply:
    body, user = call.json_body(PostboxPutAwayRequest), _user(call)
    reader = await call.visible_projects()

    def mine(conn: sqlite3.Connection) -> bool:
        return body.id in store.postbox_put_away(conn, user) or any(
            e.id == body.id for e in entries(conn, reader, user))

    if not await login._db(call.ctx.db_path, mine):
        raise ApiError(404, "not_found", "not found")
    await run_in_threadpool(_perform, call.ctx.db_path, user, "postbox.put_away", {"entry_id": body.id})
    return Reply(PutAwayResponse(id=body.id))


async def notice_put_away(call: Call) -> Reply:
    body, user = call.json_body(NoticePutAwayRequest), _user(call)
    reader = await call.visible_projects()
    if not await login._db(call.ctx.db_path, lambda conn: any(
            n["id"] == body.id for n in notice_rows(conn, reader, user, dismissed=False))):
        raise ApiError(404, "not_found", "not found")
    if body.seen_at is not None:
        try:
            given = store.parse_iso(body.seen_at)
        except ValueError:
            given = None
        if given is None or given.tzinfo is None:
            raise ApiError(422, "validation", "seen_at is a time with its zone")
    await run_in_threadpool(_perform, call.ctx.db_path, user, "notice.put_away",
                            {"notice_id": body.id, "seen_at": body.seen_at})
    return Reply(PutAwayResponse(id=body.id))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("postbox", "GET", "/api/v1/postbox", "session", None, PostboxResponse, postbox,
             "What other users decided or answered, until the reader puts it away (D-634), paged.",
             params=PostboxParams, role="viewer"),
    Endpoint("postbox_put_away", "POST", "/api/v1/postbox/put-away", "session", PostboxPutAwayRequest,
             PutAwayResponse, postbox_put_away, "Put one postbox entry away, for yourself. 404: not yours to see.",
             role="viewer", no_project_data=True),     # a mark of the caller's own; the handler checks the entry
    Endpoint("notice_put_away", "POST", "/api/v1/home/notices/put-away", "session", NoticePutAwayRequest,
             PutAwayResponse, notice_put_away, "Put one notice away for yourself (D-635). 404: not one up for you.",
             role="viewer", no_project_data=True),
)
