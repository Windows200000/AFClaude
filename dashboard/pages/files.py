"""Files sent with a message (D-451, D-579; docs/phase7_plan.md §3.4a): the upload, the one write whose body is not
JSON, and a file's bytes for whoever may read its message now (404 for everyone else; an upload not sent yet is its
sender's only). The file logic is files.py; the message takes the ids (pages/talk.py)."""
from __future__ import annotations

import asyncio
import os
import sqlite3
from typing import ClassVar
from urllib.parse import unquote

from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

import files
import store
from dashboard import login, read_views, writes
from dashboard.api_types import FileReply, Model, Params
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply

NAME_HEADER = "x-file-name"     # percent-encoded UTF-8: a header holds ASCII only
IDLE_S = 60.0                   # an upload that sends nothing for this long is ended
STOPPED = "The upload stopped before the whole file arrived, so it wasn't stored."


class FilePath(Params):
    id: int = Field(ge=1, le=2**63 - 1)


class UploadResponse(Model):
    id: int
    name: str           # as stored: cleaned
    mime: str           # from the content
    bytes: int


class FileBytes(FileReply):
    media_types: ClassVar[tuple[str, ...]] = tuple(files.EXT)
    max_bytes: ClassVar[int] = 2**63 - 1       # no size limit of its own (D-733)


def _no_room() -> ApiError:
    return ApiError(413, "payload_too_large", files.NO_ROOM)


def _declared(call: Call) -> int | None:
    sent = call.request.headers.getlist("content-length")
    if not sent:
        return None
    if len(sent) != 1 or not sent[0].isdigit():
        raise ApiError(400, "validation", "bad Content-Length")
    return int(sent[0])


async def _receive(call: Call, incoming: files.Incoming) -> None:
    """Stream the body into `incoming`. No database connection is open meanwhile, a thread only for each write."""
    chunks = call.request.stream().__aiter__()
    while True:
        try:
            chunk = await asyncio.wait_for(chunks.__anext__(), IDLE_S)
        except StopAsyncIteration:
            break
        except (TimeoutError, asyncio.TimeoutError, ClientDisconnect) as e:
            raise ApiError(400, "validation", STOPPED) from e
        if chunk:
            await run_in_threadpool(incoming.write, chunk)
    if incoming.declared is not None and incoming.size != incoming.declared:
        raise ApiError(400, "validation", STOPPED)


async def upload(call: Call) -> Reply:
    name = call.request.headers.get(NAME_HEADER)
    if name is None:
        raise ApiError(400, "validation", "an upload names its file")
    declared = _declared(call)
    directory, floor = await login._db(call.ctx.db_path,
                                       lambda conn: (files.folder(conn), files.floor_bytes(conn)))
    incoming: files.Incoming | None = None
    try:
        incoming = await run_in_threadpool(files.Incoming, directory, floor, declared)
        await _receive(call, incoming)
        done = await run_in_threadpool(incoming.finish)
        row = await writes.perform(call, "file.add", {"name": unquote(name)[:files.NAME_MAX], "mime": done.mime,
                                                      "size": done.size, "sha256": done.sha256,
                                                      "staged": done.staged})
    except files.NoRoom as e:
        raise _no_room() from e
    except OSError as e:
        if e.errno != 28:       # ENOSPC: something else filled the disk meanwhile
            raise
        raise _no_room() from e
    finally:
        if incoming is not None:
            await run_in_threadpool(incoming.discard)
    return Reply(UploadResponse(id=row["id"], name=row["name"], mime=row["mime"], bytes=row["bytes"]))


async def file(call: Call) -> Reply:
    number = call.typed_params(FilePath).id
    reader = await call.visible_projects()
    user = writes.person(call)

    def read(conn: sqlite3.Connection) -> tuple[store.Row, str]:
        row = store.get_file(conn, number)
        if row is None or row["removed_at"]:
            raise read_views.not_found()
        if row["inbox_id"] is None:
            if row["created_by"] != f"user:{user}":
                raise read_views.not_found()
        elif not read_views.sees_message(conn, reader, row["inbox_id"]):
            raise read_views.not_found()
        return row, os.path.join(files.folder(conn), files.blob_name(row))

    row, path = await login._db(call.ctx.db_path, read)
    if not os.path.isfile(path):
        raise RuntimeError(f"file #{number} has a row but no bytes")
    # a PDF is a download for the browser: the page fetches it and draws it itself
    return Reply(FileBytes(mime=row["mime"] if row["mime"] in files.INLINE or row["mime"] == "application/pdf"
                           else "application/octet-stream", path=path, name=row["name"],
                           inline=row["mime"] in files.INLINE))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("file_upload", "POST", "/api/v1/files", "session", None, UploadResponse, upload,
             "Upload a file a message then names (D-451).", role="editor", no_project_data=True, upload=True),
    Endpoint("file", "GET", "/api/v1/files/{id}", "session", None, FileBytes, file,
             "A sent file, for who may read its message.", params=FilePath, role="viewer"),
)
