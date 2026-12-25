"""A stored picture's bytes (docs/phase6c_plan.md §3.2; D-428, D-435): for whoever may read the item it belongs to
(§3.6), 404 for everyone else. The pages that show one (Home, a project's page) link to it (web: api FILES)."""
from __future__ import annotations

import sqlite3
from typing import ClassVar

from pydantic import Field

import permissions
import store
from dashboard import login
from dashboard.api_types import BytesReply, Params
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply
from pictures import MAX_BYTES


class PictureParams(Params):
    id: int = Field(ge=1, le=2**63 - 1)


class PictureReply(BytesReply):
    media_types: ClassVar[tuple[str, ...]] = ("image/png", "image/jpeg", "image/webp")   # pictures.sniff
    max_bytes: ClassVar[int] = MAX_BYTES


def _gone() -> ApiError:
    return ApiError(404, "not_found", "not found")


def _one(conn: sqlite3.Connection, sql: str, key: object) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute(sql, (key,)).fetchone()
    if row is None:
        raise _gone()
    return row


def _question_project(conn: sqlite3.Connection, question_id: int) -> int | None:
    """None (owners only) also for a question about a decision: a proposal to confirm is the owner's (§4.1)."""
    q = _one(conn, "SELECT project_id, decision_id FROM tasks WHERE id=?", question_id)
    return None if q["decision_id"] is not None else q["project_id"]


def _notice_project(conn: sqlite3.Connection, notice_id: int) -> int | None:
    project: int | None = _one(conn, "SELECT project_id FROM notices WHERE id=?", notice_id)["project_id"]
    return project


def item_project(conn: sqlite3.Connection, picture_id: int) -> int | None:
    """The project whose readers may see the picture, None: owners only. A message of a thread goes by what the
    thread is about (a notice, a question); one about neither is AFClaude's own project's (§1: a message has no
    project)."""
    p = _one(conn, "SELECT task_id, notice_id, inbox_id FROM pictures WHERE id=?", picture_id)
    if p["task_id"] is not None:
        return _question_project(conn, p["task_id"])
    if p["notice_id"] is not None:
        return _notice_project(conn, p["notice_id"])
    message = _one(conn, "SELECT id, parent_id, question_id FROM inbox_messages WHERE id=?", p["inbox_id"])
    root = _one(conn, "SELECT notice_id, question_id FROM inbox_messages WHERE id=?",
                message["parent_id"] or message["id"])
    if root["notice_id"] is not None:
        return _notice_project(conn, root["notice_id"])
    question = message["question_id"] or root["question_id"]
    if question is not None:
        return _question_project(conn, question)
    return permissions.afclaude_project_id(conn)


async def picture_project(call: Call) -> int | None:
    wanted = call.typed_params(PictureParams).id
    return await login._db(call.ctx.db_path, lambda conn: item_project(conn, wanted))


async def picture(call: Call) -> Reply:
    wanted = call.typed_params(PictureParams).id
    found = await login._db(call.ctx.db_path, lambda conn: store.get_picture(conn, wanted))
    if found is None:       # removed since the project check (picture.prune)
        raise _gone()
    return Reply(PictureReply(mime=found[0], data=found[1]))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("picture", "GET", "/api/v1/pictures/{id}", "session", None, PictureReply, picture,
             "A picture of a question, a notice or a reply, as stored (png, jpeg or webp). 404: none, or not yours "
             "to see.", params=PictureParams, role="viewer", project=picture_project),
)
