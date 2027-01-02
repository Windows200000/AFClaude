"""A stored picture's bytes (docs/phase6c_plan.md §3.2; D-428, D-435): for whoever may read the item it belongs to
(§3.6), 404 for everyone else. The pages that show one (Home, a project's page) link to it (web: api FILES)."""
from __future__ import annotations

import sqlite3
from typing import ClassVar

from pydantic import Field

import store
from dashboard import login, read_views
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


def item_project(conn: sqlite3.Connection, picture_id: int) -> int | None:
    """The project whose readers may see the picture, None: owners only: its item's (read_views)."""
    p: sqlite3.Row | None = conn.execute("SELECT task_id, notice_id, inbox_id FROM pictures WHERE id=?",
                                         (picture_id,)).fetchone()
    if p is None:
        raise _gone()
    if p["task_id"] is not None:
        return read_views.question_project(conn, p["task_id"])
    if p["notice_id"] is not None:
        return read_views.notice_project(conn, p["notice_id"])
    return read_views.message_project(conn, p["inbox_id"])


def also_of(conn: sqlite3.Connection, picture_id: int) -> tuple[int | None, ...]:
    """The further projects of a picture in a chat that runs several: its reader may see those too."""
    p: sqlite3.Row | None = conn.execute("SELECT inbox_id FROM pictures WHERE id=?", (picture_id,)).fetchone()
    if p is None or p["inbox_id"] is None:
        return ()
    return read_views.message_projects(conn, p["inbox_id"])[1:]


async def picture_project(call: Call) -> int | None:
    wanted = call.typed_params(PictureParams).id
    return await login._db(call.ctx.db_path, lambda conn: item_project(conn, wanted))


async def picture(call: Call) -> Reply:
    wanted = call.typed_params(PictureParams).id
    for project in await login._db(call.ctx.db_path, lambda conn: also_of(conn, wanted)):
        await call.require_project(project, "viewer")
    found = await login._db(call.ctx.db_path, lambda conn: store.get_picture(conn, wanted))
    if found is None:       # removed since the project check (picture.prune)
        raise _gone()
    return Reply(PictureReply(mime=found[0], data=found[1]))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("picture", "GET", "/api/v1/pictures/{id}", "session", None, PictureReply, picture,
             "A picture of a question, a notice or a reply, as stored (png, jpeg or webp). 404: none, or not yours "
             "to see.", params=PictureParams, role="viewer", project=picture_project),
)
