"""Opening a project's document (docs/phase6c_plan.md §4.4, §5 S7b): a doc of the project (progress, goals, a
review and so on) or a mirrored Markdown file of its folder (project_docs.py), rendered by dashboard.markdown.
Reading only.

A document is named "d<id>" (docs) or "f<id>" (project_files). It is sent in pages of at most PAGE_BYTES, the
end first: `before` of the answer asks for the page before it. A name the project has no document under
answers as a project the reader may not see does."""
from __future__ import annotations

import posixpath
import re
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import unquote

from pydantic import Field

import store
from dashboard import login, markdown, read_views
from dashboard.api_types import DocNode, Model, Params
from dashboard.routes import Call, Endpoint, Reply

PAGE_BYTES = 180 * 1024                 # of nodes: a response stays below routes.RESPONSE_MAX
CACHE_MAX = 6                           # rendered documents kept, so a long one is rendered once for its pages
LeftOut = Literal["large", "text", "unreadable", "cap"]
_NAME = re.compile(r"([df])([0-9]{1,18})")
_TITLES = {"progress": "Progress", "goals": "Goals", "alerts": "Alerts", "exceptions": "Exceptions"}
_DOC_FILES = {"progress": "PROGRESS.md", "goals": "GOALS.md", "alerts": "ALERTS.md", "exceptions": "EXCEPTIONS.md"}
_cache: OrderedDict[tuple[str, str, int, str], list[markdown.Tree]] = OrderedDict()
_lock = threading.Lock()


class DocParams(Params):
    project: int = Field(ge=1, le=2**63 - 1)
    name: str
    before: int | None = Field(default=None, ge=1)


class DocResponse(Model):
    """GET /api/v1/projects/{project}/docs/{name}: one page of a document."""
    title: str
    at: str
    left_out: LeftOut | None            # the file is listed without its text
    nodes: tuple[str | DocNode, ...]
    next_before: int | None             # null: this page is the document's first


def doc_title(name: str) -> str:
    if name.startswith("review:"):
        return f"Review {name.removeprefix('review:')}"
    return _TITLES.get(name, name)


def file_title(path: str) -> str:
    """As the temp dashboard's list names a file (export_quickview.all_docs)."""
    fixed = {"README.md": "README", "BACKLOG.md": "Future projects (backlog)"}
    return fixed.get(path) or path.removesuffix(".md").replace("_", " ").replace("/", ": ")


def file_time(mtime_ns: int) -> str:
    return datetime.fromtimestamp(mtime_ns / 1e9, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _no_frontmatter(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            after = text.find("\n", end + 1)
            return "" if after < 0 else text[after + 1:]
    return text


def hidden(reader: read_views.Reader, path: str) -> bool:
    """BACKLOG.md and backlog/ at a project's top are the owner's own local notes (D-065): for anyone else the
    project has no such file (not listed, opening answers as an unknown name, a link is its words)."""
    return (path == "BACKLOG.md" or path.startswith("backlog/")) and not read_views.is_owner(reader)


def _targets(conn: sqlite3.Connection, reader: read_views.Reader, project_id: int) -> dict[str, str]:
    """Where a link to a file of the project's folder leads: {relative path: document name}."""
    found = {str(f["path"]): f"f{f['id']}" for f in store.project_files(conn, project_id)
             if f["left_out"] is None and not hidden(reader, str(f["path"]))}
    for d in store.list_docs(conn, project_id):
        name = str(d["name"])
        path = _DOC_FILES.get(name) or (f"data/reviews/{name.removeprefix('review:')}.md"
                                        if name.startswith("review:") else None)
        if path is not None:
            found[path] = f"d{d['id']}"
    return found


def _linker(base: str, targets: dict[str, str]) -> Callable[[str], str | None]:
    """The target of a relative link in a document that lies in the folder `base`."""
    def link(href: str) -> str | None:
        path = unquote(href.split("#", 1)[0].split("?", 1)[0])
        if not path or path.startswith("/"):
            return None
        name = targets.get(posixpath.normpath(posixpath.join(base, path)))
        return None if name is None else f"#doc-{name}"
    return link


def _rendered(key: tuple[str, str, int, str], text: str, base: str, targets: dict[str, str]) -> list[markdown.Tree]:
    with _lock:
        found = _cache.get(key)
        if found is not None:
            _cache.move_to_end(key)
            return found
    made = markdown.pages(markdown.tree(text, _linker(base, targets)), PAGE_BYTES)
    with _lock:
        _cache[key] = made
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return made


def _answer(title: str, at: str, pages: list[markdown.Tree], before: int | None,
            left_out: LeftOut | None = None) -> DocResponse:
    index = len(pages) - 1 if before is None else min(before, len(pages)) - 1
    return DocResponse(title=title, at=at, left_out=left_out, nodes=tuple(pages[index]),
                       next_before=index if index > 0 else None)


def build_doc(conn: sqlite3.Connection, reader: read_views.Reader, params: DocParams) -> DocResponse:
    read_views.project_ref(conn, reader, params.project)
    found = _NAME.fullmatch(params.name)
    number = int(found.group(2)) if found else 0
    if found is None or number >= 2**63:
        raise read_views.not_found()
    targets = _targets(conn, reader, params.project)
    # the targets are the reader's own, so a rendering with an owner's links is never another reader's
    links = str(hash(frozenset(targets.items())))
    where = str(conn.execute("PRAGMA database_list").fetchone()[2])
    if found.group(1) == "d":
        row = conn.execute("SELECT id, name, updated_at, version FROM docs WHERE id=? AND project_id=?",
                           (number, params.project)).fetchone()
        if row is None:
            raise read_views.not_found()
        name = str(row["name"])
        key = (where, f"d{number}", int(row["version"]), links)
        base = "data/reviews" if name.startswith("review:") else ""
        pages = _rendered(key, store.doc_render(conn, number), base, targets)
        return _answer(doc_title(name), str(row["updated_at"]), pages, params.before)
    row = next((f for f in store.project_files(conn, params.project) if f["id"] == number), None)
    if row is None or hidden(reader, str(row["path"])):
        raise read_views.not_found()
    path = str(row["path"])
    if row["left_out"] is not None:
        return _answer(file_title(path), file_time(int(row["mtime_ns"])), [[]], None, row["left_out"])
    text = str(conn.execute("SELECT body FROM project_files WHERE id=?", (number,)).fetchone()["body"])
    key = (where, f"f{number}", 0, links + str(row["sha256"]))
    pages = _rendered(key, _no_frontmatter(text), posixpath.dirname(path), targets)
    return _answer(file_title(path), file_time(int(row["mtime_ns"])), pages, params.before)


async def doc(call: Call) -> Reply:
    params = call.typed_params(DocParams)
    reader = await call.visible_projects()
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_doc(conn, reader, params)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("project_doc", "GET", "/api/v1/projects/{project}/docs/{name}", "session", None, DocResponse, doc,
             "One page of a project's document, rendered. 404: none, or not yours to see.",
             params=DocParams, role="viewer", project="project"),
)
