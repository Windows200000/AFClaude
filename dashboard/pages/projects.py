"""Projects, a project's page and the colours (docs/phase6c_plan.md §4.2, §4.4, §5 S7), over read_views. Reading
only: every writing button stays for phases 7a and 7b. A project without a grant is in no list and no count and
answers 404; documents are listed by title (opening one: pages/docs.py).

`projects` is the list (blocks and the colours); `projects/{project}` adds goals, documents and suggestions;
what can grow without end (what was done, the conversations) pages on its own endpoints."""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Literal, cast

from pydantic import Field

import permissions
import store
from dashboard import login, read_views, snapshot_models as sm
from dashboard.api_types import Model, PageParams, Params
from dashboard.pages.docs import doc_title, file_time, file_title, hidden
from dashboard.routes import Call, Endpoint, Reply, page

Activity = Literal["working", "you", "turn", "idle"]
Unread = Literal["running", "eta", "holds"]          # a part of the status snapshot that can't be used now (D-235)
THREADS_BYTES = 200 * 1024                  # a page of conversations stays below routes.RESPONSE_MAX
THREADS_LIMIT_DEFAULT = 20


class ProjectParams(Params):
    project: int = Field(ge=1, le=2**63 - 1)


class ProjectPageParams(PageParams):
    project: int = Field(ge=1, le=2**63 - 1)


class ThreadPageParams(ProjectPageParams):
    limit: int = Field(default=THREADS_LIMIT_DEFAULT, ge=1, le=50)


class SubtaskOut(Model):
    id: str
    title: str
    state: read_views.PhaseState


class PhaseOut(Model):
    id: str
    name: str
    state: read_views.PhaseState
    eta_ms: int | None                  # cumulative (D-213); null: no estimate
    subtasks: tuple[SubtaskOut, ...]


class ProjectCard(Model):
    id: int
    name: str
    color: str
    default_color: str                  # what it has while nobody chose one (§4.2)
    highlighted: bool
    can_write: bool
    can_manage: bool                    # of this project, whatever the reader is elsewhere
    built_in: bool                      # AFClaude's own project
    about: str
    activity: Activity
    paused: bool                        # the project's own pause
    for_you: int                        # questions and conversations waiting for the reader
    phases: tuple[PhaseOut, ...]
    decisions: int


class ProjectsResponse(Model):
    """GET /api/v1/projects."""
    projects: tuple[ProjectCard, ...]
    unread: tuple[Unread, ...]


class GoalOut(Model):
    id: str
    text: str
    state: Literal["done", "doing", "open"]


class ReportOut(Model):
    id: str
    title: str
    at: str


FilesUnread = Literal["", "folder", "part"]         # what of the project's folder the last look could not read


class SuggestionOut(Model):
    id: str
    text: str


class ClearingOut(Model):
    """The project's task-manager chat (D-603, D-608, D-618): what its own sessions measured, never another's.
    "unread": no current reading; "error": the reading of it failed."""
    state: Literal["ok", "unread", "error"]
    context: int | None                 # tokens; null: nothing measured since the last clear
    threshold: int | None               # its clearing point, red from here
    amber: int | None
    fresh_session: float | None         # percent of a session; null: no clear yet
    fresh_amber: float | None           # null: too few clears for a usual cost
    fresh_red: float | None
    fresh_clears: int                   # earlier clears the usual cost is taken from


class ProjectResponse(Model):
    """GET /api/v1/projects/{project}: what the list doesn't hold."""
    goals: tuple[GoalOut, ...]
    reports: tuple[ReportOut, ...]      # every document of the project (D-084), newest first
    suggestions: tuple[SuggestionOut, ...]
    files_unread: FilesUnread
    files_more: int                     # files left out that aren't even listed
    clearing: ClearingOut | None        # owners only (D-298); null too without a task-manager chat


class DoneOut(Model):
    id: int
    at: str
    text: str


class LatelyResponse(Model):
    """GET /api/v1/projects/{project}/lately: what was done, newest first."""
    items: tuple[DoneOut, ...]
    next_before: int | None


class PictureOut(Model):
    id: int
    label: str
    width: int
    height: int


class MessageOut(Model):
    mine: bool
    text: str
    at: str
    failed: bool
    noted: bool
    sorting: bool
    suggestions: tuple[str, ...]
    held_until: str | None
    by: str | None                  # another person's name; null: the reader's own or AFClaude's
    pictures: tuple[PictureOut, ...]


class ThreadOut(Model):
    id: int
    needs_you: bool
    quiet: bool
    seen: int                   # how many replies it holds: what a press on the card says it showed
    messages: tuple[MessageOut, ...]


class ThreadsResponse(Model):
    """GET /api/v1/projects/{project}/threads: the conversations, newest first."""
    threads: tuple[ThreadOut, ...]
    next_before: int | None
    unread: tuple[Unread, ...]


# ---- the state rule (plan §4.4) -----------------------------------------------------------------

def activity(*, paused: bool, running: bool, asking: bool, waiting: bool) -> Activity:
    """What a project is doing, in this order: a run going on it; something it asks and waits for; work that
    waits its turn; else nothing to do. A paused project is never working (the pause itself is told apart)."""
    if running and not paused:
        return "working"
    if asking:
        return "you"
    return "turn" if waiting else "idle"


def working_projects(conn: sqlite3.Connection, now: datetime) -> tuple[set[int], bool]:
    """(the projects a run is working on, whether that could be read). Working: a run goes (D-224: the runner
    state) and the snapshot's `runtime` section has a session of the project taking a turn or saving."""
    state = read_views.runner_state(conn, read_views.pause(conn), now)
    if state.why in ("state_unread", "runner_silent"):
        return set(), False
    if state.state != "working":
        return set(), True
    runtime = read_views.section(conn, "runtime", now)
    sessions = runtime.payload.get("sessions") if runtime.payload is not None else None
    if not isinstance(sessions, list):
        return set(), False
    return {int(s["project_id"]) for s in sessions
            if s.get("project_id") is not None and s.get("state") in ("working", "saving")}, True


def _decision_counts(conn: sqlite3.Connection, owner: bool) -> dict[int, int]:
    """Entries per project, as the Decisions page lists them (a proposal is the owner's alone)."""
    sql = "SELECT project_id, COUNT(*) FROM decisions WHERE project_id IS NOT NULL"
    sql += "" if owner else " AND state != 'proposed'"
    return {int(r[0]): int(r[1]) for r in conn.execute(sql + " GROUP BY project_id")}


def build_list(conn: sqlite3.Connection, reader: read_views.Reader, now: datetime,
               user_id: int | None = None) -> ProjectsResponse:
    refs = read_views.projects(conn, reader)
    rows = {int(r["id"]): r for r in store.list_projects(conn)}
    eta = read_views.etas(conn, now)
    running, running_read = working_projects(conn, now)
    paused = {int(r["project_id"]) for r in store.project_pauses(conn)}
    questions = read_views.open_questions(conn, reader)
    threads = read_views.threads(conn, reader, user_id)
    own = permissions.afclaude_project_id(conn)
    decisions = _decision_counts(conn, read_views.is_owner(reader))
    cards: list[ProjectCard] = []
    for ref in refs:
        phases = read_views.project_phases(conn, reader, ref.id, eta)
        asked = [q for q in questions if q.project_id == ref.id]
        talk = [t for t in threads if t.project_id == ref.id and t.needs_you]
        for_you = sum(read_views.can_write(reader, q.project_id) for q in asked) + sum(t.can_write for t in talk)
        cards.append(ProjectCard(
            id=ref.id, name=ref.name, color=ref.color, default_color=read_views.PALETTE[ref.id % len(read_views.PALETTE)],
            highlighted=ref.highlighted, can_write=ref.can_write, can_manage=ref.can_manage,
            built_in=ref.id == own,
            about=str(rows[ref.id]["description"] or ""),
            activity=activity(paused=ref.id in paused, running=ref.id in running, asking=bool(asked or talk),
                              waiting=any(p.state not in ("done", "finishing") for p in phases)),
            paused=ref.id in paused, for_you=for_you,
            phases=tuple(PhaseOut(id=p.id, name=p.name, state=p.state, eta_ms=p.eta_ms,
                                  subtasks=tuple(SubtaskOut(id=s.id, title=s.title, state=s.state)
                                                 for s in p.subtasks)) for p in phases),
            decisions=decisions.get(ref.id, 0)))
    unread: list[Unread] = []
    if not running_read:
        unread.append("running")
    if eta.source.state != "ok":
        unread.append("eta")
    return ProjectsResponse(projects=tuple(cards), unread=tuple(unread))


# ---- a project's page ---------------------------------------------------------------------------

def _clearing(conn: sqlite3.Connection, project_id: int, now: datetime) -> ClearingOut | None:
    project = store.get_project(conn, project_id)
    if project is None or not project.get("manager_session"):
        return None
    nothing = ClearingOut(state="unread", context=None, threshold=None, amber=None, fresh_session=None,
                          fresh_amber=None, fresh_red=None, fresh_clears=0)
    section = sm.read(conn, now).get("contexts")
    if section is None or section.stale or not isinstance(section.data, sm.Contexts):
        return nothing
    found = next((p for p in section.data.projects if p.project_id == project_id), None)
    if found is None:
        return nothing
    if found.error is not None:
        return nothing.model_copy(update={"state": "error"})
    return ClearingOut(state="ok", context=found.context, threshold=found.threshold, amber=found.amber_tokens,
                       fresh_session=found.fresh_cost, fresh_amber=found.fresh_amber, fresh_red=found.fresh_red,
                       fresh_clears=found.fresh_clears)


def build_project(conn: sqlite3.Connection, reader: read_views.Reader, project_id: int,
                  now: datetime) -> ProjectResponse:
    read_views.project_ref(conn, reader, project_id)
    goals_doc = store.get_doc(conn, project_id, "goals")
    parsed = read_views.parse_goals(store.doc_render(conn, int(goals_doc["id"]))) if goals_doc else []
    states: dict[str, Literal["done", "doing", "open"]] = {"x": "done", "~": "doing"}
    reports = [ReportOut(id=f"d{d['id']}", title=doc_title(str(d["name"])), at=str(d["updated_at"]))
               for d in store.list_docs(conn, project_id)]
    reports += [ReportOut(id=f"f{f['id']}", at=file_time(int(f["mtime_ns"])),
                          title=file_title(str(f["path"])) + (" (left out)" if f["left_out"] else ""))
                for f in store.project_files(conn, project_id) if not hidden(reader, str(f["path"]))]
    reports.sort(key=lambda r: r.at, reverse=True)
    unread, more = store.files_state(conn, project_id)
    owner = read_views.is_owner(reader)
    # a proposal about a decision is the owner's to see (§3.6)
    proposals = [p for p in store.list_proposals(conn, project_id, status="proposed")
                 if owner or not str(p["action"]).startswith("decision.")]
    return ProjectResponse(
        goals=tuple(GoalOut(id=str(i), text=text, state=states.get(marker, "open"))
                    for i, (marker, text) in enumerate(parsed)),
        reports=tuple(reports), files_unread=cast(FilesUnread, unread), files_more=more,
        suggestions=tuple(SuggestionOut(id=str(p["id"]), text=str(p["summary"])) for p in proposals),
        clearing=_clearing(conn, project_id, now) if owner else None)


def build_lately(conn: sqlite3.Connection, reader: read_views.Reader, params: ProjectPageParams) -> LatelyResponse:
    read_views.project_ref(conn, reader, params.project)
    # newest done first; done_at can tie and ids don't follow it, so the cursor row's (done_at, id) is compared
    sql = "SELECT id, done_at, title FROM tasks WHERE project_id=? AND status='done' AND kind != ? AND done_at IS NOT NULL"
    args: list[object] = [params.project, store.QUESTION_KIND]
    if params.before is not None:
        sql += " AND (done_at, id) < (SELECT done_at, id FROM tasks WHERE id=? AND project_id=?)"
        args += [params.before, params.project]
    rows = conn.execute(sql + " ORDER BY done_at DESC, id DESC LIMIT ?", (*args, params.limit + 1)).fetchall()
    shown, next_before = page(rows, params.limit, lambda r: int(r["id"]))
    return LatelyResponse(items=tuple(DoneOut(id=int(r["id"]), at=str(r["done_at"]), text=str(r["title"] or ""))
                                      for r in shown), next_before=next_before)


def pictures_out(found: Sequence[read_views.PictureRef]) -> tuple[PictureOut, ...]:
    return tuple(PictureOut(id=p.id, label=p.label, width=p.width, height=p.height) for p in found)


def message_out(m: read_views.Message) -> MessageOut:
    return MessageOut(mine=m.mine, text=m.text, at=m.at, failed=m.failed, noted=m.noted, sorting=m.sorting,
                      suggestions=m.suggestions, held_until=m.held_until, by=m.by, pictures=pictures_out(m.pictures))


def replies_in(rows: Sequence[Mapping[str, object]]) -> int:
    return sum(len(store.inbox_replies(m)) for m in rows)


def thread_out(conn: sqlite3.Connection, thread: read_views.Thread, now: datetime,
               extra: read_views.Extras) -> ThreadOut:
    return ThreadOut(id=thread.root_id, needs_you=thread.needs_you, quiet=read_views.quiet(conn, thread, now),
                     seen=replies_in(thread.messages),
                     messages=tuple(message_out(m) for m in read_views.messages(conn, thread, extra)))


def build_threads(conn: sqlite3.Connection, reader: read_views.Reader, params: ThreadPageParams,
                  now: datetime, user_id: int | None = None) -> ThreadsResponse:
    read_views.project_ref(conn, reader, params.project)
    found: Sequence[read_views.Thread] = [
        t for t in reversed(read_views.threads(conn, reader, user_id))       # newest first
        if t.project_id == params.project and (params.before is None or t.root_id < params.before)]
    extra = read_views.extras(conn, reader, now, found, user_id)
    shown: list[ThreadOut] = []
    size = 0
    for thread in found[:params.limit]:
        out = thread_out(conn, thread, now, extra)
        size += len(out.model_dump_json().encode())
        if shown and size > THREADS_BYTES:
            break
        shown.append(out)
    return ThreadsResponse(threads=tuple(shown), next_before=shown[-1].id if shown and len(shown) < len(found) else None,
                           unread=("holds",) if extra.holds_unread else ())


# ---- the endpoints ------------------------------------------------------------------------------

async def projects(call: Call) -> Reply:
    user = call.user_id
    reader = await call.visible_projects()
    now = datetime.now(timezone.utc)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_list(conn, reader, now, user)))


async def project(call: Call) -> Reply:
    wanted = call.typed_params(ProjectParams).project
    reader = await call.visible_projects()
    now = datetime.now(timezone.utc)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_project(conn, reader, wanted, now)))


async def project_lately(call: Call) -> Reply:
    params = call.typed_params(ProjectPageParams)
    reader = await call.visible_projects()
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_lately(conn, reader, params)))


async def project_threads(call: Call) -> Reply:
    params = call.typed_params(ThreadPageParams)
    reader = await call.visible_projects()
    now = datetime.now(timezone.utc)
    user = call.user_id
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_threads(conn, reader, params, now, user)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("projects", "GET", "/api/v1/projects", "session", None, ProjectsResponse, projects,
             "The reader's projects: what each block and page head shows, and their colours.", role="viewer"),
    Endpoint("project", "GET", "/api/v1/projects/{project}", "session", None, ProjectResponse, project,
             "A project's goals, documents and what its agents propose. 404: none, or not yours to see.",
             params=ProjectParams, role="viewer", project="project"),
    Endpoint("project_lately", "GET", "/api/v1/projects/{project}/lately", "session", None, LatelyResponse,
             project_lately, "What was done in a project, newest first, paged.", params=ProjectPageParams,
             role="viewer", project="project"),
    Endpoint("project_threads", "GET", "/api/v1/projects/{project}/threads", "session", None, ThreadsResponse,
             project_threads, "A project's conversations with their messages, newest first, paged.",
             params=ThreadPageParams, role="viewer", project="project"),
)
