"""Making room (D-733; docs/phase7_plan.md §3.4a): what takes the space (owners), and the two presses that free some:
compress named files and pictures (losslessly; owners) and remove them (who manages their project; the rows stay and
say so). Nothing happens by itself. The work is files.py and actions.py file.compress and file.remove."""
from __future__ import annotations

import sqlite3
from typing import Literal

from pydantic import Field
from starlette.concurrency import run_in_threadpool

import files
import store
from dashboard import login, writes
from dashboard.api_types import Model
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply

ITEMS_MAX = 100         # named in one press


class StoredItem(Model):
    kind: Literal["file", "picture"]
    id: int
    name: str                       # a picture's caption, "" without one
    mime: str
    bytes: int
    at: str                         # when it was sent (UTC)
    by: str
    project_id: int | None          # None: belongs to no project, or not sent yet
    project: str                    # its name, "" without one
    sent_in: Literal["message", "question", "notice", "unsent"]
    sent_id: int | None
    saves: int | None               # bytes compressing would free; None: it can only be removed
    ids: tuple[int, ...]            # every row with this content (a file sent more than once is listed once)
    times: int                      # how many messages have it


class StorageResponse(Model):
    """GET /api/v1/storage: the disk of the data folder and the biggest files and pictures, biggest first."""
    free: int
    floor: int                      # uploads are refused below this
    tight: bool
    items: tuple[StoredItem, ...]


class CompressRequest(Model):
    files: list[int] = Field(default=[], max_length=ITEMS_MAX)
    pictures: list[int] = Field(default=[], max_length=ITEMS_MAX)


class CompressResponse(Model):
    saved: int                      # bytes; the old ones stay in older backups until those go
    note: str


class RemoveRequest(Model):
    files: list[int] = Field(default=[], max_length=ITEMS_MAX)
    pictures: list[int] = Field(default=[], max_length=ITEMS_MAX)
    reason: str = Field(min_length=1, max_length=writes.LENGTHS["reason"])


class RemoveResponse(Model):
    files: tuple[int, ...]
    pictures: tuple[int, ...]
    kept: tuple[int, ...]           # removed files whose bytes stay: another message still has them
    note: str


def _read(conn: sqlite3.Connection) -> StorageResponse:
    names = {p["id"]: str(p["name"]) for p in conn.execute("SELECT id, name FROM projects")}
    return StorageResponse(**files.space(conn), items=tuple(
        StoredItem(**i, project=names.get(i["project_id"], "")) for i in files.biggest(conn)))


async def storage(call: Call) -> Reply:
    return Reply(await login._db(call.ctx.db_path, _read))


def _sweep(conn: sqlite3.Connection) -> None:
    files.sweep(conn)       # the bytes no row names any more; during a backup the daily sweep does it


async def compress(call: Call) -> Reply:
    body = call.json_body(CompressRequest)
    try:
        directory, made = await login._db(call.ctx.db_path,
                                          lambda conn: (files.folder(conn), files.compressed(conn, body.files)))
    except files.NoRoom as e:
        raise ApiError(413, "payload_too_large", files.NO_ROOM) from e
    except ValueError as e:
        raise ApiError(409, "conflict", str(e)) from e
    try:
        out = await writes.perform(call, "file.compress", {"files": made, "pictures": body.pictures})
    finally:
        await run_in_threadpool(files.discard, directory, made)
    await login._db(call.ctx.db_path, _sweep)
    return Reply(CompressResponse(saved=out["saved"], note="Backups made before today still hold the old copies."))


async def remove(call: Call) -> Reply:
    body = call.json_body(RemoveRequest)
    out = await writes.perform(call, "file.remove", {"files": body.files, "pictures": body.pictures,
                                                     "reason": body.reason})
    await login._db(call.ctx.db_path, _sweep)
    return Reply(RemoveResponse(files=tuple(out["files"]), pictures=tuple(out["pictures"]),
                                kept=tuple(out["kept"]), note=out["note"]))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("storage", "GET", "/api/v1/storage", "session", None, StorageResponse, storage,
             "What takes the space: the biggest files and pictures (D-733)."),
    Endpoint("storage_compress", "POST", "/api/v1/storage/compress", "session", CompressRequest, CompressResponse,
             compress, "Compress named files and pictures (D-733)."),      # a repeat finds nothing left to shrink
    Endpoint("storage_remove", "POST", "/api/v1/storage/remove", "session", RemoveRequest, RemoveResponse, remove,
             "Remove named files and pictures; their messages say so (D-733).", role="manager",
             no_project_data=True, idempotent=True),
)
