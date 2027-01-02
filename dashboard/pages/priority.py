"""Priority (docs/phase6c_plan.md §4.5, §5 S8), over read_views: the open work in the order AFClaude takes it, as
the smallest pieces (a task, or a phase or project without any). Reading only: dragging and highlighting stay for
phase 7a, so there are no marks and the task-managers have seen the order as it is. A project without a grant is
left out without a trace."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from dashboard import login, read_views
from dashboard.api_types import Model
from dashboard.pages.projects import can_create
from dashboard.routes import Call, Endpoint, Reply

TITLE_MAX = 200


class ProjectOut(Model):
    id: int
    name: str
    color: str
    highlighted: bool


class PieceOut(Model):
    id: str                             # stays the same while the order changes
    project: int
    phase_id: str | None                # null: a project with nothing open
    phase_name: str | None
    task: str | None                    # null: a phase without subtasks, or such a project


class PriorityResponse(Model):
    """GET /api/v1/priority."""
    projects: tuple[ProjectOut, ...]    # by rank
    pieces: tuple[PieceOut, ...]        # top first
    can_create: bool                    # the New project button (D-732)


def build(conn: sqlite3.Connection, reader: read_views.Reader, now: datetime,
          user_id: int | None = None) -> PriorityResponse:
    """The order has one source (read_views.order, D-594). Work that belongs to no project has no place in a
    list of projects and is not in it. A project with nothing open stands at the bottom (D-504)."""
    projects = read_views.projects(conn, reader)
    known = {p.id for p in projects}
    pieces: list[PieceOut] = []
    for phase in read_views.order(conn, reader, read_views.etas(conn, now)):
        project = phase.project_id
        if project is None or project not in known:
            continue
        name = phase.name[:TITLE_MAX]
        left = [task for task in phase.subtasks if task.state != "done"]
        if not left:
            pieces.append(PieceOut(id=f"{project}/{phase.id}", project=project, phase_id=phase.id,
                                   phase_name=name, task=None))
        pieces += [PieceOut(id=f"{project}/{phase.id}/{task.id}", project=project, phase_id=phase.id,
                            phase_name=name, task=task.title[:TITLE_MAX]) for task in left]
    there = {piece.project for piece in pieces}
    pieces += [PieceOut(id=f"{p.id}/all", project=p.id, phase_id=None, phase_name=None, task=None)
               for p in projects if p.id not in there]
    return PriorityResponse(projects=tuple(ProjectOut(id=p.id, name=p.name, color=p.color, highlighted=p.highlighted)
                                           for p in projects), pieces=tuple(pieces),
                            can_create=can_create(conn, user_id))


async def priority(call: Call) -> Reply:
    reader = await call.visible_projects()
    now = datetime.now(timezone.utc)
    user = call.user_id
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, reader, now, user)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("priority", "GET", "/api/v1/priority", "session", None, PriorityResponse, priority,
             "The reader's open work in the order it is taken, first at the top.", role="viewer"),
)
