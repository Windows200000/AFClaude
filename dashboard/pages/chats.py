"""Chats and run-now requests (docs/phase6c_plan.md §4.6, §5 S8). Reading only: answering a stopped chat, Run now
and standing rules stay for phases 7a and 7b.

Stopped chats and rules are the owner's own (D-299): for anyone else they are not read and the field is null.
A chat AFClaude is in is its project's; one without a project, and a continued chat of the owner's, is for owners.
What a chat is doing comes from the status snapshot; where that can't be used it is "unknown" (D-235)."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import Field

import store
from dashboard import login, read_views
from dashboard.api_types import Model, PageParams, Params
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply

TEXT_MAX = 200                      # a title or a folder
LINE_MAX = 500                      # a line of a hand-off
LINES_MAX = 20                      # of each of its lists; what is left out is counted in a last line
STOPPED_MAX = 200
FINISHED_BYTES = 200 * 1024         # a page of finished chats stays below routes.RESPONSE_MAX
RC_APP_ONLY = "app-only"            # dispatcher.note_rc: a Remote Control chat it leaves to the app (a test compares)

Verdict = Literal["continue", "ignore"]
SessionState = Literal["working", "saving", "waiting", "done", "unknown"]
# names.KINDS as the view knows them (a test compares): a "request" session works on a project as its
# task-manager does
_KINDS: Mapping[str, Literal["manager", "stall", "review"]] = {
    "task-manager": "manager", "request": "manager", "stall": "stall", "review": "review"}


class StoppedOut(Model):
    id: str
    title: str
    folder: str
    stopped_at: str
    reset_at: str | None                # null: the notice named no time
    remote: bool                        # open in Remote Control: AFClaude never takes it over
    decision: Verdict | None            # the one-off answer for this stop
    now: bool                           # Run now was asked for and is still open


class RuleOut(Model):
    id: int
    scope: Literal["session", "project"]
    match: str
    decision: Verdict


class OwnerOut(Model):
    stopped: tuple[StoppedOut, ...]     # newest stop first
    more_stopped: int                   # stopped chats beyond the newest STOPPED_MAX
    rules: tuple[RuleOut, ...]


class ProjectOut(Model):
    id: int
    name: str
    color: str
    highlighted: bool


class HandoffOut(Model):
    at: str
    summary: str
    done: tuple[str, ...]
    doing: tuple[str, ...]
    next: tuple[str, ...]


class SessionOut(Model):
    id: str
    name: str
    claude_name: str
    kind: Literal["manager", "stall", "review"]
    project: ProjectOut | None
    state: SessionState
    started_at: str
    last_at: str
    url: str | None
    handoff: HandoffOut | None


class ChatsResponse(Model):
    """GET /api/v1/chats: what still runs, and for an owner what stopped."""
    owner: OwnerOut | None              # null: not an owner
    sessions: tuple[SessionOut, ...]
    paused: bool
    unread: tuple[Literal["running"], ...]      # a state could not be read


class FinishedResponse(Model):
    """GET /api/v1/chats/finished: the chats whose work is over, latest begun first, paged."""
    sessions: tuple[SessionOut, ...]
    next_before: int | None


def _lines(value: object) -> tuple[str, ...]:
    found = [str(line)[:LINE_MAX] for line in value] if isinstance(value, list) else []
    if len(found) > LINES_MAX:
        found = [*found[:LINES_MAX], f"{len(found) - LINES_MAX} more lines are not shown here."]
    return tuple(found)


def _handoff(conn: sqlite3.Connection, row: Mapping[str, Any]) -> HandoffOut | None:
    sid = str(row["session_id"])
    found = store.latest_handoff(conn, sid, unconsumed=False)
    # after a hand-off and /clear a task-manager goes on under a new id (D-328)
    if found is None and row["ended_at"] is None and row["kind"] == "task-manager" and row["project_id"] is not None:
        found = store.last_given_back_handoff(conn, sid, row["project_id"])
    if found is None:
        return None
    body = found["body"]
    return HandoffOut(at=str(found["created_at"]), summary=str(body.get("summary") or "")[:4 * LINE_MAX],
                      done=_lines(body.get("done")), doing=_lines(body.get("in_progress")),
                      next=_lines(body.get("next_steps")))


def _title(conn: sqlite3.Connection, session_id: str, prompts: Mapping[str, str]) -> str:
    """A chat's title, else its first words where given; "" where it has neither."""
    found = store.get_session(conn, session_id)
    return str((found or {}).get("title") or prompts.get(session_id) or "")[:TEXT_MAX]


def _sessions(conn: sqlite3.Connection, reader: read_views.Reader, ended: bool) -> list[sqlite3.Row]:
    """The driven sessions the reader may see, latest begun first, with their rowid as `seq`."""
    rows: list[sqlite3.Row] = conn.execute(
        f"SELECT rowid AS seq, * FROM driven_sessions WHERE ended_at IS {'NOT NULL' if ended else 'NULL'} "
        "ORDER BY rowid DESC").fetchall()
    return [row for row in rows if row["kind"] in _KINDS
            and read_views.sees(reader, None if row["kind"] == "stall" else row["project_id"])]


def _session_out(conn: sqlite3.Connection, row: sqlite3.Row, refs: Mapping[int, read_views.ProjectRef],
                 states: Mapping[str, SessionState], prompts: Mapping[str, str]) -> SessionOut:
    r = dict(row)
    sid, kind = str(r["session_id"]), _KINDS[r["kind"]]
    ref = refs.get(r["project_id"]) if r["project_id"] is not None else None
    project = None if ref is None else ProjectOut(id=ref.id, name=ref.name, color=ref.color,
                                                  highlighted=ref.highlighted)
    # only an owner's own chats are named by their first words (D-299)
    title = _title(conn, sid, prompts if kind == "stall" else {})
    if kind == "manager":
        name = f"{project.name} task-manager" if project else title or "Task-manager"
    else:
        name = "Usage review" if kind == "review" else title or "A continued chat"
    return SessionOut(
        id=sid, name=name, claude_name=str((title if kind == "stall" else "") or r["tmux"] or sid), kind=kind,
        project=project, state="done" if r["ended_at"] else states.get(sid, "unknown"),
        started_at=str(r["started_at"]), last_at=str(r["ended_at"] or r["last_seen"] or r["started_at"]),
        url=r["rc_url"] or None, handoff=_handoff(conn, r))


def _states(conn: sqlite3.Connection, now: datetime) -> dict[str, SessionState]:
    found = read_views.section(conn, "runtime", now)
    sessions = found.payload.get("sessions") if found.payload is not None else None
    return {str(s["session_id"]): s["state"] for s in sessions or []
            if s.get("state") in ("working", "saving", "waiting", "done")}


def _app_only(conn: sqlite3.Connection) -> set[str]:
    """The stalls (by their reference) the dispatcher leaves to the Claude app."""
    out: set[str] = set()
    for path, payload in store.state_rows(conn, "dispatcher").items():
        keys = json.loads(path)
        if keys[:1] != ["rc_held"]:
            continue
        value = json.loads(payload)
        entries = {keys[1]: value} if len(keys) > 1 else value
        out |= {key for key, held in entries.items() if isinstance(held, dict) and held.get("state") == RC_APP_ONLY}
    return out


def _owner(conn: sqlite3.Connection) -> OwnerOut:
    prompts = store.first_prompts(conn)
    held = _app_only(conn)
    rules = store.list_rules(conn)
    # a rule on a project directory's name (not a folder) is applied here, as the stop's own answer: the
    # page applies the rules it is sent to folders only
    by_name = {f"project_rule:{r['id']}" for r in rules
               if r["scope"] == "project" and not str(r["match"]).startswith("/")}
    stalls = [s for s in store.stalled_decisions(conn) if not s.get("own")]
    stopped = []
    for s in stalls[:STOPPED_MAX]:
        sid = str(s["session_id"])
        source = str(s["decision_source"] or "")
        stopped.append(StoppedOut(
            id=sid, title=str(s.get("title") or prompts.get(sid) or "Untitled chat")[:TEXT_MAX],
            folder=str(s.get("cwd") or s.get("project_dir") or "")[:TEXT_MAX],
            stopped_at=str(s.get("stalled_since") or s.get("last_hit") or s.get("last_activity")),
            reset_at=s.get("stall_reset_at"),
            remote=str(s.get("stall_uuid") or s.get("stalled_since")) in held,
            decision=s["decision"] if source == "session" or source in by_name else None,
            now=store.open_request(conn, "continue_now", sid) is not None))
    return OwnerOut(stopped=tuple(stopped), more_stopped=max(0, len(stalls) - STOPPED_MAX),
                    rules=tuple(RuleOut(id=r["id"], scope=r["scope"], match=r["match"], decision=r["decision"])
                                for r in rules))


def build(conn: sqlite3.Connection, reader: read_views.Reader, now: datetime) -> ChatsResponse:
    refs = {p.id: p for p in read_views.projects(conn, reader)}
    states = _states(conn, now)
    prompts = store.first_prompts(conn) if read_views.is_owner(reader) else {}
    sessions = tuple(_session_out(conn, row, refs, states, prompts) for row in _sessions(conn, reader, False))
    return ChatsResponse(owner=_owner(conn) if read_views.is_owner(reader) else None, sessions=sessions,
                         paused=read_views.pause(conn) is not None,
                         unread=("running",) if any(s.state == "unknown" for s in sessions) else ())


def build_finished(conn: sqlite3.Connection, reader: read_views.Reader, params: PageParams) -> FinishedResponse:
    refs = {p.id: p for p in read_views.projects(conn, reader)}
    prompts = store.first_prompts(conn) if read_views.is_owner(reader) else {}
    found = [row for row in _sessions(conn, reader, True) if params.before is None or row["seq"] < params.before]
    shown: list[SessionOut] = []
    size = 0
    for row in found[:params.limit]:
        out = _session_out(conn, row, refs, {}, prompts)
        size += len(out.model_dump_json().encode())
        if shown and size > FINISHED_BYTES:
            break
        shown.append(out)
    left = len(shown) < len(found)
    return FinishedResponse(sessions=tuple(shown), next_before=found[len(shown) - 1]["seq"] if left else None)


# ---- a run-now request (7a and 7b poll it) ------------------------------------------------------

class RequestParams(Params):
    id: int = Field(ge=1, le=2**63 - 1)


class RequestResponse(Model):
    """GET /api/v1/requests/{id}."""
    id: int
    kind: str
    status: str                         # open | started | refused | failed (old rows: done, cancelled)
    asked_at: str
    handled_at: str | None
    tmux: str | None                    # of the chat it started
    reason: str | None                  # why it was refused or failed; for an owner and who asked


_OF_PROJECT = ("work_on_now", "proposal_review", "sprint_start", "sprint_stop")     # target: a project's id


def build_request(conn: sqlite3.Connection, reader: read_views.Reader, user: int, request_id: int) -> RequestResponse:
    """404 both for none and for one the reader may not see: they asked for it, or read its target project."""
    row = store.get_request(conn, request_id)
    if row is None:
        raise ApiError(404, "not_found", "not found")
    asked = row["actor"] == f"user:{user}"
    of_project = (row["kind"] in _OF_PROJECT and str(row["target"]).isdigit()
                  and read_views.sees(reader, int(row["target"])))
    if not (asked or of_project or read_views.is_owner(reader)):
        raise ApiError(404, "not_found", "not found")
    result = json.loads(row["result"]) if row["result"] else {}
    told = asked or read_views.is_owner(reader)
    return RequestResponse(
        id=row["id"], kind=row["kind"], status=row["status"], asked_at=row["ts"], handled_at=row["handled_at"],
        tmux=result.get("tmux"), reason=str(result["reason"])[:LINE_MAX] if told and result.get("reason") else None)


# ---- the endpoints ------------------------------------------------------------------------------

async def chats(call: Call) -> Reply:
    reader = await call.visible_projects()
    now = datetime.now(timezone.utc)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, reader, now)))


async def finished(call: Call) -> Reply:
    params = call.typed_params(PageParams)
    reader = await call.visible_projects()
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_finished(conn, reader, params)))


async def request(call: Call) -> Reply:
    wanted = call.typed_params(RequestParams).id
    reader = await call.visible_projects()
    assert call.principal is not None              # a session endpoint has one
    user = call.principal.user_id
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_request(conn, reader, user, wanted)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("chats", "GET", "/api/v1/chats", "session", None, ChatsResponse, chats,
             "The chats AFClaude is in, of the reader's projects; for owners also the stopped ones and rules.",
             role="viewer"),
    Endpoint("chats_finished", "GET", "/api/v1/chats/finished", "session", None, FinishedResponse, finished,
             "The finished chats the reader may see, paged.", params=PageParams, role="viewer"),
    Endpoint("request", "GET", "/api/v1/requests/{id}", "session", None, RequestResponse, request,
             "The state of a run-now request. 404: none, or not yours to see.", params=RequestParams, role="viewer"),
)
