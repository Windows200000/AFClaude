"""The top bar (docs/phase6c_plan.md §3.1, §5 S3): paused, what the runner is doing, the Claude login and backup
problems and the "for you" count, over read_views."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Literal

from dashboard import login, read_views
from dashboard.api_types import Model
from dashboard.routes import Call, Endpoint, Reply


class TopBarResponse(Model):
    """GET /api/v1/topbar."""
    paused: bool                            # the install-wide pause
    runner: Literal["working", "idle", "problem"]
    why: read_views.Why | None              # with "problem"
    for_you: int
    can_pause: bool                         # may pause and resume everything (owners; writing is phase 7)
    login_expired_since: str | None         # everyone's (D-436)
    backup_failing_since: str | None        # owners' only, else null (D-436)
    state_at: str | None                    # when the runner state was read; null: no snapshot


def build(conn: sqlite3.Connection, reader: read_views.Reader, now: datetime,
          user_id: int | None = None) -> TopBarResponse:
    paused = read_views.pause(conn)
    runner = read_views.runner_state(conn, paused, now)
    return TopBarResponse(
        paused=paused is not None, runner=runner.state, why=runner.why,
        for_you=read_views.for_you(conn, reader, user_id), can_pause=read_views.is_owner(reader),
        login_expired_since=read_views.login_expired_since(conn),
        backup_failing_since=read_views.backup_failing_since(conn, reader), state_at=runner.state_at)


async def topbar(call: Call) -> Reply:
    reader, user = await call.visible_projects(), call.user_id
    now = datetime.now(timezone.utc)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, reader, now, user)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("topbar", "GET", "/api/v1/topbar", "session", None, TopBarResponse, topbar,
             "What the top bar shows: paused, the runner's state, problems and how much waits for the reader.",
             role="viewer"),
)
