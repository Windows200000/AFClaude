#!/usr/bin/env python3
"""
AFClaude MCP server (stdio): the task store for any Claude Code session on
this host. Sessions add, query, prioritize and answer tasks, and decide
stalled sessions, by calling these tools only when the user explicitly asks
for AFClaude ("add an AFClaude task to do X", "what's waiting for me in
AFClaude?"), or when an AFClaude task prompt tells them to report. A task
added here is the same as one added in the UI/CLI: no approval step.

    .venv/bin/python mcp_server.py        (Claude Code starts it; see mcp_register.md)

Reads through store.py (schema v4, same DB as tasks.py: $AFCLAUDE_DB or data/afclaude.db);
every write goes through actions.py (validation, one transaction, an audit row as the
caller's principal, identity.py: machine:<id>, task-manager:<session>, agent:<session>[:<subagent>]; an autonomous AFClaude session, CLAUDE_GUARD_DISABLE=1 or a
session AFClaude drives, may not decide sessions or change rules)
and the official MCP Python SDK (mcp 2.x, MCPServer), installed in .venv/
(Python 3.12; the system python3 is 3.9, too old for the SDK).

The calling session's directory ("project" default, and "." in arguments):
  1. the client's MCP roots (first file:// root), if it declares roots
  2. $CLAUDE_PROJECT_DIR, if set in the server's environment
  3. the server's cwd: Claude Code starts a stdio server per session, in
     that session's working directory
"/" and $HOME count as "no project". Results name the source (roots/env/cwd).
created_by_session is $CLAUDE_CODE_SESSION_ID, when the client passes it on.

Env: AFCLAUDE_DB (database), AFCLAUDE_PROJECTS_DIR (transcripts root for the
stalled-session scan, default ~/.claude/projects). Results are compact JSON;
times are Europe/Berlin. Expected failures (unknown id, wrong state, bad
value) come back as tool errors with a one-line message; a database error
(docs/dashboard_design/07_data_model.md §7.8) as a tool error holding a JSON object
{"error": {error_class, kind, message, not_saved, escalation, next_step}}.
"""
import contextvars
import functools
import json
import logging
import os
import sqlite3
import sys
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import Any, Literal, Optional, ParamSpec
from urllib.parse import unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import store  # noqa: E402  (reads)
import actions  # noqa: E402  (every write)
import start_list  # noqa: E402  (the reminder for a decision category not loaded, D-705)
import decisions  # noqa: E402  (pure: the entry text, the writing rules)
import delivery  # noqa: E402  (phase 5a A5: run summaries into the task-manager's context)
import identity  # noqa: E402  (who is calling: machine user, task-manager or agent, phase 5a A2)
import mcp_http  # noqa: E402  (the HTTP transport's token identity, phase 5b K5)
import prompts  # noqa: E402  (the prompt registry: read-only view, phase 4a P4)
import tasks as cli  # noqa: E402  (berlin(), resolve_session(), session_json())

from mcp.server.mcpserver import Context, MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

Priority = Literal["high", "medium", "low"]
P = ParamSpec("P")
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False)

# Owner decision (29.09.2026, dashboard design Q3): tasks added through MCP are treated
# exactly like tasks created in the UI (no approval step), so the tools may only be used
# when the user explicitly asks for AFClaude. Said in the server instructions and, short,
# at the start of every tool description (clients may drop the instructions).
USE_ONLY = "Only when the user explicitly asks for AFClaude (or an AFClaude task prompt says so). "
INSTRUCTIONS = (
    "AFClaude task store on this host. Use these tools ONLY when the user explicitly asks for AFClaude "
    "(adding, listing, reprioritizing or answering AFClaude tasks, its projects, what is waiting for them, "
    "stalled-session decisions or rules), or when the AFClaude task prompt this session was started with tells "
    "you to report through them. Never on your own initiative, e.g. not as your own todo list. A task added here "
    "counts exactly like one the user added in the UI: there is no approval step, and the project's task-manager "
    "works it on its own in its next run (runs begin at the nightly session-window starts). Tasks are stages of ranked projects; execution order is all "
    "high stages (by project rank, then stage), then medium, then low. Times are Europe/Berlin. "
    "The server resolves who calls (D-195, D-330): a machine user (one per machine, granted by an owner), a "
    "task-manager or an agent session; until this host's machine user is registered, its interactive sessions "
    "(and their subagents, D-336) count as the owner. An agent's write beyond its own task, hand-off and alerts is stored as a proposal for "
    "its project's task-manager and answers {\"proposed\": true, \"proposal_id\": N, \"status\": \"proposed\", "
    "\"message\": \"proposed as P-N, waiting for the task-manager's review (nothing was changed): ...\"}: not an "
    "error. " + decisions.HOW_CORE)

# The identity hook's stamp on the call being served (identity_hook.py adds `_afc` to the arguments of every
# afclaude call; the SDK would drop the unknown argument before a tool runs, so call_tool takes it out first).
STAMP: contextvars.ContextVar[Mapping[str, Any] | None] = contextvars.ContextVar("afclaude_stamp", default=None)
# The machine behind an HTTP call (mcp_http.remote_machine), None on stdio: a remote caller is identified by its
# token and its stamp only, never by this process's env (the server's, not the caller's).
REMOTE: contextvars.ContextVar[Mapping[str, Any] | None] = contextvars.ContextVar("afclaude_remote", default=None)
log = logging.getLogger("afclaude.mcp")
UNSTAMPED_NOTE = ("an afclaude call arrived without the identity hook's stamp (the hooks in .claude/settings.json "
                  "are missing or failed): the server's own env names the session, so a subagent counts as "
                  "its parent")
unstamped_noted = False


class AFClaudeServer(MCPServer[Any]):
    """MCPServer that moves the hook's `_afc` stamp out of the arguments into STAMP for the tool run, and the
    machine an HTTP call's token authenticated into REMOTE."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        tokens: list[tuple[contextvars.ContextVar[Any], contextvars.Token[Any]]] = []
        try:
            tokens.append((STAMP, STAMP.set(arguments.pop(identity.STAMP_KEY, None))))
            remote = mcp_http.remote_machine(context)
            if remote is None and mcp_http.REQUIRE_REMOTE:
                raise PermissionError("a tool call without an authenticated machine token in the HTTP server")
            tokens.append((REMOTE, REMOTE.set(remote)))
            if name == "afclaude_decisions" and "maybe" in arguments:    # the SDK would drop it silently
                raise ToolError("maybe was removed (D-661): there are no 'maybe' marks. Save the owner's words "
                                "exactly as said, leave the parameter out")
            return await super().call_tool(name, arguments, context)
        finally:
            for var, tok in reversed(tokens):
                var.reset(tok)


# token_verifier + auth settings are what the HTTP transport (`serve`) uses (the SDK wants both at construction;
# `serve` replaces the placeholder settings, which read no env); the stdio server ignores them.
server = AFClaudeServer(
    name="afclaude",
    instructions=INSTRUCTIONS,
    log_level="WARNING",
    token_verifier=mcp_http.MachineTokenVerifier(),
    auth=mcp_http.auth_settings(mcp_http.placeholder_url()),
)


# ---------------------------------------------------------------- helpers

def db() -> sqlite3.Connection:
    return store.connect(os.environ.get("AFCLAUDE_DB") or store.DB_PATH)


def out(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def bt(s: str | None) -> str | None:
    """UTC ISO -> '2026-09-29 12:00 CEST' (None stays None)."""
    return cli.berlin(s, "%Y-%m-%d %H:%M %Z") if s else None


def compact(d: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None and v != ""}


def title_warning(title: Optional[str]) -> dict[str, str]:
    """{"warning": ...} for a phase step's name that is too long (store.stage_name_warning), else {}."""
    w = store.stage_name_warning(title) if title is not None else None
    return {"warning": w} if w else {}


def task_brief(t: Mapping[str, Any]) -> dict[str, Any]:
    return compact({"id": t["id"], "title": t["title"], "status": t["status"], "priority": t["priority"],
                    "project": t["project"], "stage": t["stage_seq"],
                    "kind": t["kind"] if t["kind"] != "task" else None,
                    "estimated_sessions": t.get("estimated_sessions"),
                    "waits_for": t.get("waits_for"),
                    "options": t.get("options"), "decision": t.get("decision_id"),
                    "question": t["blocked_question"] if t["status"] == "blocked" else None,
                    "updated": bt(t["updated_at"])})


def task_full(t: Mapping[str, Any], events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    d = task_brief(t)
    d.update(compact({
        "description": t["description"], "project_rank": t["project_rank"], "created": bt(t["created_at"]),
        "created_by_session": t["created_by_session"], "assigned_session": t["assigned_session"],
        "question": t["blocked_question"], "asked": bt(t["blocked_at"]),
        "answer": t["answer"], "answered": bt(t["answered_at"]),
        "result": t["result_summary"], "done": bt(t["done_at"])}))
    d["history"] = [compact({"at": bt(e["ts"]), "event": e["event"], "detail": e["detail"]}) for e in events]
    return d


def project_brief(p: Mapping[str, Any]) -> dict[str, Any]:
    return compact({"rank": p["rank"], "name": p["name"], "open": p.get("open"), "ready": p.get("ready"),
                    "path": p["path"], "description": p["description"],
                    "manager_session": p.get("manager_session"), "manager_model": p.get("manager_model"),
                    "manager_effort": p.get("manager_effort")})


def session_brief(s: Mapping[str, Any]) -> dict[str, Any]:
    d = cli.session_json(s)
    return compact({"session_id": d["session_id"], "title": d["title"], "cwd": d["cwd"],
                    "limit": d["stall_kind"], "stalled_since": bt(d["stalled_since"]),
                    "resets": bt(d["stall_reset_at"]), "hits": d["hits"],
                    "decision": d["decision"], "decision_source": d["decision_source"]})


def session_id_env() -> str | None:
    """The server's own session id (stdio); a remote caller has none here."""
    return None if REMOTE.get() is not None else os.environ.get("CLAUDE_CODE_SESSION_ID") or None


def who(conn: sqlite3.Connection) -> identity.Identity:
    """The caller as identity.py resolves it: the hook's stamp (the session id Claude Code says now and the
    subagent id) against the server's own env (the id it started with; a /clear goes on in the same process)."""
    global unstamped_noted
    stamp = STAMP.get()
    if stamp is None and not unstamped_noted:
        unstamped_noted = True
        log.warning(UNSTAMPED_NOTE)
    remote = REMOTE.get()
    if remote is not None:       # HTTP: the verified machine and the stamp; the process's env is not the caller's
        return identity.resolve(conn, {}, stamp=stamp, transport="mcp", machine=remote)
    return identity.resolve(conn, os.environ, stamp=stamp, transport="mcp")


def current_session_id(conn: sqlite3.Connection | None = None) -> str | None:
    """The calling session's id as it is now (D-328): $CLAUDE_CODE_SESSION_ID is fixed when the
    process starts, and a /clear goes on in the same process (this server included) under a new
    id; with a connection, the hook's stamp and the "cleared" chain give its newest id (identity.resolve_session)."""
    return who(conn).session if conn is not None else session_id_env()


def actor(conn: sqlite3.Connection | None = None) -> str:
    """The audit actor of the caller (identity.py: machine:<id>, task-manager:<session>, agent:<session>[:<id>]).
    Without a connection (the DB error path, where no classification is possible) the old mcp[:<session>]."""
    if conn is not None:
        return who(conn).actor
    sid = session_id_env()
    return f"mcp:{sid}" if sid and actions.ACTOR_RE.match(f"mcp:{sid}") else "mcp"


def visible(conn: sqlite3.Connection, what: str, rows: Iterable[Any], project_of: Callable[[Any], int | None],
            public_global: bool = False) -> list[Any]:
    """A listing as the caller's principal may see it (actions.read_filter, phase 5a A3)."""
    w = who(conn)
    return actions.read_filter(conn, w.actor, w.session, what, rows, project_of, public_global=public_global)


def act(conn: sqlite3.Connection, action: str, /, **params: Any) -> Any:
    """One write through the shared write path, as the caller's principal. `autonomous` marks a session
    AFClaude launched or drives (the guard-hook bypass, whatever its id)."""
    w = who(conn)
    return actions.perform(conn, action, params, actor=w.actor, via="mcp", autonomous=w.autonomous,
                           session=w.session)


def _no_project_dir(path: str) -> bool:
    home = os.path.expanduser("~")
    return path in ("/", os.path.normpath(home)) if home else path == "/"


async def caller_dir(ctx: Optional[Context]) -> tuple[str | None, str]:
    """(directory, source) of the calling session; directory None if unknown."""
    try:
        caps = ctx.client_capabilities if ctx is not None else None
        if ctx is not None and caps is not None and caps.roots is not None:
            import anyio
            import warnings
            with warnings.catch_warnings(), anyio.fail_after(3):
                warnings.simplefilter("ignore")
                res = await ctx.session.list_roots()
            for r in res.roots:
                u = urlparse(str(r.uri))
                if u.scheme == "file" and u.path:
                    p = os.path.normpath(unquote(u.path))
                    return (None if _no_project_dir(p) else p), "roots"
    except Exception:           # no request context, no back-channel, timeout, bad reply: fall through
        pass
    if REMOTE.get() is not None:    # the server's env and cwd are not the remote caller's
        return None, "none"
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env and os.path.isabs(env):
        p = os.path.normpath(env)
        return (None if _no_project_dir(p) else p), "env"
    p = os.getcwd()
    return (None if _no_project_dir(p) else p), "cwd"


async def resolve_dir_arg(ctx: Optional[Context], value: str | None) -> str | None:
    """'.' -> the caller's directory; './x', '../x' relative to it; '~/x' expanded; else unchanged."""
    if value is None:
        return None
    v = value.strip()
    if v == "." or v == ".." or v.startswith(("./", "../")):
        base, _ = await caller_dir(ctx)
        if base is None:
            raise ValueError("'.' needs the calling session's directory, which is unknown here "
                             "(pass a project name or absolute path)")
        return os.path.normpath(os.path.join(base, v))
    if v.startswith("~"):
        return os.path.expanduser(v)
    return v


# What a schema mismatch tells the calling session. A server process that stays up across an update
# keeps its old code: when the database moved to a newer schema (the explicit migrate step ran), that
# old code is refused here (SchemaTooNew) and can't be fixed in place: a reconnect starts the new one.
SCHEMA_MESSAGES = {
    True: "AFClaude was updated: reconnect the afclaude MCP server (/mcp) or restart the session",
    False: "AFClaude's database is waiting for its migration (the container's start step runs it): "
           "retry in a minute; if it stays, tell the owner (the owner was alerted by the migrate step)",
}


def db_error(e: BaseException, tool_name: str, params: Mapping[str, Any]) -> ToolError:
    """A database error -> the structured hand-back (§7.8, D-171) as the tool error: JSON
    {"error": {error_class, kind, message, not_saved, escalation, next_step}}. A write that
    failed was already recorded and escalated by actions.perform; any other DB error (a read,
    opening the DB) is reported here."""
    err = store.as_db_error(e)
    if err.escalation is None:
        store.report_db_error(err, actor=actor(), action=f"mcp:{tool_name}", params=params, write=False,
                              db_path=os.environ.get("AFCLAUDE_DB") or store.DB_PATH)
    h = store.handback(err)
    if isinstance(err, store.SchemaMismatch):    # not a fault to retry: say what the caller does
        h["message"] = h["next_step"] = SCHEMA_MESSAGES[isinstance(err, store.SchemaTooNew)]
    return ToolError(json.dumps({"error": h}, ensure_ascii=False))


def run_notice() -> str:
    """Phase 5a A5 (§3.8): "\n" + the one-line notice of finished subagent runs not delivered yet, when the caller is
    the project's task-manager (each run is delivered once); "" for none (one query when no run waits). A failure
    is the notice text itself, never swallowed (D-235), and does not fail the call that already ran. An unstamped
    call (no identity hook: it could be a subagent's) gets none, so no subagent claims its task-manager's notice."""
    if STAMP.get() is None:
        return ""
    try:
        conn = db()
        try:
            line = delivery.notice(conn, who(conn)) if store.any_undelivered_run(conn) else ""
        finally:
            conn.close()
    except Exception as e:      # noqa: BLE001 - reported in the result: the tool call itself succeeded
        line = f"error: the run-summary notice failed: {type(e).__name__}: {e}"
        log.error(line)
    return "\n" + line if line else ""


def tool_errors(fn: Callable[P, Awaitable[str]]) -> Callable[P, Awaitable[str]]:
    """Caller errors -> ToolError with a one-line message (no traceback); database errors ->
    the structured hand-back (db_error)."""
    @functools.wraps(fn)
    async def wrapper(*a: P.args, **kw: P.kwargs) -> str:
        try:
            return await fn(*a, **kw) + run_notice()
        except ToolError:
            raise
        except actions.Proposed as e:                    # an agent's write stored as a proposal: an answer, not an error
            return out(e.to_json())
        except LookupError as e:                         # store.NotFound
            raise ToolError(e.args[0] if e.args else str(e)) from None
        except store.InvalidTransition as e:
            raise ToolError(f"invalid transition: {e}") from None
        except ValueError as e:
            raise ToolError(str(e)) from None
        except (store.DBError, sqlite3.Error) as e:      # incl. the schema guard (SchemaMismatch)
            raise db_error(e, getattr(fn, "__name__", "tool"), {k: v for k, v in kw.items() if k != "ctx"}) from None
    return wrapper


def tool(description: str, read_only: bool = False
         ) -> Callable[[Callable[P, Awaitable[str]]], Callable[P, Awaitable[str]]]:
    def deco(fn: Callable[P, Awaitable[str]]) -> Callable[P, Awaitable[str]]:
        wrapped = tool_errors(fn)
        server.add_tool(wrapped, name=fn.__name__, description=USE_ONLY + description, structured_output=False,
                        annotations=READ_ONLY if read_only else None)
        return wrapped
    return deco


# ---------------------------------------------------------------- tools

@tool("Add an AFClaude task (a stage appended to a project). project: name or directory; default = the calling "
      "session's directory (its project, created if new). priority default high. Returns the task.")
async def afclaude_add_task(title: str, description: str = "", priority: Priority = "high",
                            project: Optional[str] = None, ctx: Optional[Context] = None) -> str:
    source = "explicit"
    if project is None or not project.strip():
        project, source = await caller_dir(ctx)
        if project is None:
            source = "none"
    else:
        project = await resolve_dir_arg(ctx, project)
    conn = db()
    try:
        t = act(conn, "task.add", title=title, description=description or None, project=project,
                priority=priority, created_by_session=current_session_id(conn))
    finally:
        conn.close()
    return out(dict(task_brief(t), project_source=source, **title_warning(title)))


@tool("List AFClaude tasks in execution order. status: open (default: pending/in_progress/finishing/blocked), "
      "ready (the run queue), all, or one status. project: name, directory, or '.' (caller's project).", read_only=True)
async def afclaude_list_tasks(status: str = "open", project: Optional[str] = None, limit: int = 20,
                              ctx: Optional[Context] = None) -> str:
    st = {"open": list(store.OPEN_STATUSES), "ready": "pending", "all": None}.get(status, status)
    project = await resolve_dir_arg(ctx, project)
    conn = db()
    try:
        rows = visible(conn, "tasks", store.list_tasks(conn, status=st, project=project), lambda t: t["project_id"])
    finally:
        conn.close()
    limit = max(1, min(int(limit), 200))
    return out({"total": len(rows), "tasks": [task_brief(t) for t in rows[:limit]]})


@tool("Get one AFClaude task with description, Q&A and full event history.", read_only=True)
async def afclaude_get_task(id: int) -> str:
    conn = db()
    try:
        t = store.get_task(conn, id)
        if t is None:
            raise store.NotFound(f"no task #{id}")
        if not visible(conn, "task", [t], lambda x: x["project_id"]):
            raise store.NotFound(f"no task #{id}")
        return out(task_full(t, store.task_events(conn, id)))
    finally:
        conn.close()


@tool("Change an AFClaude task. Fields: title, description, priority, project (moves it to the end of that "
      "project), stage (position in its project, 1 = first). status: done (note = summary), cancelled (note = "
      "reason), pending (reopen), in_progress, finishing (note = what its last piece waits for), "
      "blocked (note = the question for the user). estimated_sessions: how many full session windows the stage still needs (the stage ETA, D-213). One call is atomic.")
async def afclaude_update_task(id: int, title: Optional[str] = None, description: Optional[str] = None,
                               priority: Optional[Priority] = None, project: Optional[str] = None,
                               stage: Optional[int] = None,
                               status: Optional[Literal["pending", "in_progress", "finishing", "blocked",
                                                        "done", "cancelled"]] = None,
                               note: Optional[str] = None, estimated_sessions: Optional[float] = None,
                               ctx: Optional[Context] = None) -> str:
    fields: dict[str, str | float | None] = {k: v for k, v in (("title", title), ("description", description),
                                                               ("priority", priority)) if v is not None}
    if estimated_sessions is not None:
        fields["estimated_sessions"] = estimated_sessions
    if project is not None:
        fields["project"] = await resolve_dir_arg(ctx, project) if project.strip() else None
    if not fields and stage is None and status is None:
        raise ValueError("nothing to change (give title/description/priority/project/stage/status/"
                         "estimated_sessions)")
    conn = db()
    try:
        t = act(conn, "task.update", task_id=id, fields=fields or None, stage=stage, status=status, note=note,
                session=current_session_id(conn))
        return out(dict(task_brief(t), **title_warning(title)))
    finally:
        conn.close()


@tool("Answer a blocked AFClaude task's question; it becomes pending (ready for the next run) again. Not for a "
      "question to the owner (afclaude_ask): the owner answers those.")
async def afclaude_answer_task(id: int, answer: str) -> str:
    conn = db()
    try:
        t = act(conn, "task.answer", task_id=id, answer=answer)
    finally:
        conn.close()
    return out(dict(task_brief(t), question=t["blocked_question"], answer=t["answer"]))


@tool("Ask the user a question you can't decide yourself: it becomes a blocked AFClaude task (kind question) in "
      "their inbox; their answer closes it (read it with afclaude_get_task). project: name or directory; default = "
      "the calling session's directory. options: short answer choices (the owner can always type their own). "
      "UI to review: link a hosted HTML preview with mock data; screenshots only for small, specific points (D-437). "
      "Returns the task.")
async def afclaude_ask(question: str, project: Optional[str] = None, options: Optional[list[str]] = None,
                       ctx: Optional[Context] = None) -> str:
    if project is None or not project.strip():
        project, _ = await caller_dir(ctx)
    else:
        project = await resolve_dir_arg(ctx, project)
    conn = db()
    try:
        t = act(conn, "task.ask", question=question, project=project, options=options,
                created_by_session=current_session_id(conn))
    finally:
        conn.close()
    return out(task_brief(t))


@tool("AFClaude projects, a ranked list (1 = top). action: list; add (name, optional rank, path, description); "
      "move (name, rank); prio (name, priority: sets every open stage of the project); edit (name, new_name/"
      "description/path/manager_session). name may be '.' = the caller's project; path '.' = the caller's "
      "directory. manager_session (session id or unique prefix; '' = none) makes the project managed: that "
      "session (the project's task-manager) works its stages itself. launch (name, model and/or effort; "
      "owner-only, D-260): the model / effort of the project's task-manager session from its next start or "
      "resume; 'default' clears one.")
async def afclaude_project(action: Literal["list", "add", "move", "prio", "edit", "launch"], name: Optional[str] = None,
                           rank: Optional[int] = None, priority: Optional[Priority] = None,
                           description: Optional[str] = None, new_name: Optional[str] = None,
                           path: Optional[str] = None, manager_session: Optional[str] = None,
                           model: Optional[str] = None, effort: Optional[str] = None,
                           ctx: Optional[Context] = None) -> str:
    conn = db()
    try:
        if action == "list":
            return out({"projects": [project_brief(p) for p in
                                     visible(conn, "projects", store.list_projects(conn), lambda p: p["id"])]})
        if not name or not name.strip():
            raise ValueError(f"{action} needs name")
        path = await resolve_dir_arg(ctx, path)
        if action == "add":
            p = act(conn, "project.add", name=name, description=description, path=path, rank=rank)
            return out(project_brief(p))
        ref = await resolve_dir_arg(ctx, name)
        if action == "move":
            if rank is None:
                raise ValueError("move needs rank")
            p = act(conn, "project.move", project=ref, rank=rank)
        elif action == "prio":
            if priority is None:
                raise ValueError("prio needs priority")
            r = act(conn, "project.priority", project=ref, priority=priority)
            return out({"project": r["project"], "priority": r["priority"], "changed_tasks": r["changed"]})
        elif action == "launch":
            p = act(conn, "project.manager_launch", project=ref, model=model, effort=effort)
        else:
            f: dict[str, str | None] = {k: v for k, v in (("name", new_name), ("description", description),
                                                          ("path", path)) if v is not None}
            if manager_session is not None:
                f["manager_session"] = (cli.resolve_session(conn, manager_session.strip())
                                        if manager_session.strip() else None)
            if not f:
                raise ValueError("edit needs new_name, description, path or manager_session")
            p = act(conn, "project.edit", project=ref, **f)
        return out(project_brief(p))
    finally:
        conn.close()


def _scan() -> str | None:
    """Incremental stalled-session scan (stalled.py) in its own connection; error text or None."""
    try:
        import stalled
        conn = db()
        try:
            stalled.scan(conn, os.environ.get("AFCLAUDE_PROJECTS_DIR") or None)
        finally:
            conn.close()
        return None
    except Exception as e:      # a broken transcript must not hide the blocked tasks
        return f"{type(e).__name__}: {e}"


async def _scan_async() -> str | None:
    import anyio
    return await anyio.to_thread.run_sync(_scan)


@tool("What is waiting for the user: blocked AFClaude tasks (answer with afclaude_answer_task) and stalled "
      "Claude Code sessions with no continue/ignore decision (afclaude_decide_session). Scans transcripts first.",
      read_only=True)
async def afclaude_inbox() -> str:
    err = await _scan_async()
    conn = db()
    try:
        box = store.pending_user_input(conn)
        box = dict(box, blocked_tasks=visible(conn, "inbox", box["blocked_tasks"], lambda t: t["project_id"]),
                   undecided_sessions=visible(conn, "stalled", box["undecided_sessions"], lambda s: None))
    finally:
        conn.close()
    res: dict[str, Any] = {"blocked_tasks": [dict(task_brief(t), asked=bt(t["blocked_at"]))
                                             for t in box["blocked_tasks"]],
           "undecided_sessions": [session_brief(s) for s in box["undecided_sessions"]]}
    if err:
        res["scan_error"] = err
    return out(res)


@tool("Answer a message from the owner's dashboard box (id from the message sent to you): it becomes a thread "
      "card. needs_input: true only when the answer asks the owner something or waits for their decision "
      "(it then shows under Needs your input). options: answer buttons; say with a verb what each approves.")
async def afclaude_reply(id: int, answer: str, needs_input: bool = False,
                         options: Optional[list[str]] = None) -> str:
    conn = db()
    try:
        m = act(conn, "inbox.reply", message_id=id, answer=answer, needs_input=needs_input, options=options)
    finally:
        conn.close()
    return out({"id": m["id"], "status": m["status"], "needs_input": bool(m["needs_input"])})


@tool("Decide a stalled Claude Code session (id or unique prefix): continue (resume it in the nightly window), "
      "ignore, or clear the decision. Applies to its current stall only; use afclaude_rule for standing rules.")
async def afclaude_decide_session(session: str, decision: Literal["continue", "ignore", "clear"],
                                  note: Optional[str] = None) -> str:
    err = await _scan_async()
    conn = db()
    try:
        sid = cli.resolve_session(conn, session.strip())
        if decision == "clear":
            act(conn, "session.clear", session_id=sid)
        else:
            act(conn, "session.decide", session_id=sid, decision=decision, note=note)
        dec, src = store.effective_decision(conn, sid)
    finally:
        conn.close()
    return out(compact({"session_id": sid, "decision": dec or "undecided", "source": src, "scan_error": err}))


@tool("Standing continue/ignore rules for stalled sessions. action: list; add (scope session|project, match, "
      "decision); rm (id). match: session id/prefix, or for project a directory ('.' = caller's; covers "
      "subdirs) or a ~/.claude/projects dir name.")
async def afclaude_rule(action: Literal["add", "list", "rm"], scope: Optional[Literal["session", "project"]] = None,
                        match: Optional[str] = None, decision: Optional[Literal["continue", "ignore"]] = None,
                        id: Optional[int] = None, note: Optional[str] = None,
                        ctx: Optional[Context] = None) -> str:
    conn = db()
    try:
        if action == "list":
            return out({"rules": [compact(dict(r, created_at=bt(r["created_at"])))
                                  for r in visible(conn, "rules", store.list_rules(conn), lambda r: None)]})
        if action == "rm":
            if id is None:
                raise ValueError("rm needs id")
            act(conn, "rule.remove", rule_id=id)
            return out({"removed": id})
        if scope is None or not match or decision is None:
            raise ValueError("add needs scope, match and decision")
        m: str | None = match.strip()
        if scope == "session":
            m = cli.resolve_session(conn, match.strip())
        else:
            m = await resolve_dir_arg(ctx, m)
        r = act(conn, "rule.add", scope=scope, match=m, decision=decision, note=note)
        return out(compact(dict(r, created_at=bt(r["created_at"]))))
    finally:
        conn.close()


@tool("Write your hand-off (D-144/D-328): when the AFClaude keep-alive asks you to save your work before "
      "a /clear, record a SHORT structured note for your cleared self; it is given back right after. summary (2-3 sentences, required); done, in_progress, next_steps (lists of "
      "short items); categories (when the save prompt asks, at least one: the decision topics you are working in, their "
      "decisions are loaded after the /clear); owner_messages (verbatim); in_flight (exact branches, worktrees, commits, paths); "
      "held_workers (D-340: '<agent id>: <task>, branch <b>' each); lessons; "
      "working_notes (exact commands, gotchas; carried over, drop_working_notes: numbers of obsolete ones; a "
      "`tests:` note is required); open_question_ids (AFClaude task ids of open "
      "questions); notes. session: your "
      "full session id (default: this session's, when the client passes it). A newer hand-off replaces the "
      "older one. Returns the stored hand-off's id.")
async def afclaude_handoff(summary: str, done: Optional[list[str]] = None, in_progress: Optional[list[str]] = None,
                           next_steps: Optional[list[str]] = None, owner_messages: Optional[list[str]] = None,
                           in_flight: Optional[list[str]] = None, lessons: Optional[list[str]] = None,
                           working_notes: Optional[list[str]] = None, open_question_ids: Optional[list[int]] = None,
                           notes: Optional[str] = None, session: Optional[str] = None,
                           project: Optional[str] = None, drop_working_notes: Optional[list[int]] = None,
                           held_workers: Optional[list[str]] = None, categories: Optional[list[str]] = None,
                           ctx: Optional[Context] = None) -> str:
    body: dict[str, Any] = {"summary": summary, "done": done or [], "in_progress": in_progress or [],
                            "next_steps": next_steps or [], "categories": categories or [], "owner_messages": owner_messages or [],
                            "in_flight": in_flight or [], "held_workers": held_workers or [], "lessons": lessons or [],
                            "working_notes": working_notes or [], "open_question_ids": open_question_ids or [],
                            "notes": notes, "drop_working_notes": drop_working_notes or []}
    project = await resolve_dir_arg(ctx, project)
    conn = db()
    try:
        sid = (session or "").strip() or current_session_id(conn)
        if not sid:
            raise ValueError("session is unknown here: pass your full session id as session")
        if len(sid) != 36:
            sid = cli.resolve_session(conn, sid)
        h = act(conn, "handoff.write", session_id=sid, body=body, project=project)
        size = store.handoff_size(conn, h)
    finally:
        conn.close()
    return out(compact({"id": h["id"], "session_id": h["session_id"], "project_id": h["project_id"],
                        "created": bt(h["created_at"]), "working_notes": len(h["body"]["working_notes"]), "size": size,
                        "saved": "HANDOFF SAVED"}))


@tool("A project's docs in the AFClaude DB (D-161): progress, exceptions, alerts (logs: entries are appended), "
      "goals and review:<name> (whole documents, each change a new version). action: list (the project's docs); "
      "show (name; a log shows its newest `entries` entries, default 10, a document its whole text); append "
      "(name, text: one entry for a log, a newline is added if missing); set (name, text: the whole new text, "
      "optional version = the one you read). project: name or directory, default the calling session's. "
      "The DB is the source: the files (PROGRESS.md, GOALS.md, EXCEPTIONS.md) are imported every 10 min "
      "(hand edits) and regenerated by `tasks.py doc export`; alerts and reviews exist only here.")
async def afclaude_doc(action: Literal["list", "show", "append", "set"], name: Optional[str] = None,
                       text: Optional[str] = None, project: Optional[str] = None, entries: int = 10,
                       version: Optional[int] = None, ctx: Optional[Context] = None) -> str:
    if project is None or not project.strip():
        project, _ = await caller_dir(ctx)
        if project is None:
            raise ValueError("the calling session's project is unknown here: pass project")
    else:
        project = await resolve_dir_arg(ctx, project)
    conn = db()
    try:
        p = store.get_project(conn, project)
        if p is None or (action in ("list", "show") and not visible(conn, "docs", [p], lambda x: x["id"])):
            raise store.NotFound(f"no project {project!r}")
        if action == "list":
            return out({"project": p["name"], "docs": [
                compact({"name": d["name"], "kind": d["kind"], "entries": d["entries"], "version": d["version"],
                         "updated": bt(d["updated_at"]), "updated_by": d["updated_by"]})
                for d in store.list_docs(conn, p["id"])]})
        if not name:
            raise ValueError(f"{action} needs name")
        if action == "show":
            doc = store.get_doc(conn, p["id"], name)
            if doc is None:
                raise store.NotFound(f"no doc {name!r} for {p['name']}")
            base = {"project": p["name"], "name": name, "kind": doc["kind"], "version": doc["version"]}
            if doc["kind"] == "log":
                rows = store.doc_entries(conn, doc["id"], max(1, min(int(entries), 200)))
                return out(dict(base, entries=[compact({"id": e["id"], "op": e["op"], "at": bt(e["ts"]),
                                                        "by": e["author"], "text": e["body"]}) for e in rows]))
            return out(dict(base, text=store.doc_render(conn, doc["id"])))
        if text is None:
            raise ValueError(f"{action} needs text")
        if action == "append":
            r = act(conn, "doc.append", project=p["name"], name=name, text=text if text.endswith("\n") else text + "\n")
        else:
            r = act(conn, "doc.set", project=p["name"], name=name, text=text, version=version)
        return out(compact(r))
    finally:
        conn.close()


DECISION_HITS = 10           # entries a find returns (the rest: their ids under "more")
EXPAND_NOTICE = ("Titles and topics name the subject only: expand an entry (full=true, or action show) and read it "
                 "before acting on it or passing it on (D-176).")
FULL_NOTICE = ("This is the entry to act on; a title, list line or summary names the topic only, and an "
               "interpretation is not binding (D-176).")


def decision_line(d: Mapping[str, Any]) -> dict[str, Any]:
    """What a find lists without full: id, title, state, topics and links (D-284); no rule text."""
    return compact({"id": d["id"], "title": d["title"] + store.decision_tags(d), "state": d["state"],
                    "topics": d["topics"] or None,
                    "links": [store.link_text(x) for x in d["links"]] or None})


def decision_full(d: Mapping[str, Any]) -> dict[str, Any]:
    return compact({"id": d["id"], "title": d["title"] + store.decision_tags(d), "state": d["state"],
                    "status": d["status"], "marks": store.decision_marks(d) or None,
                    "topics": d["topics"] or None, "keywords": d["effective_keywords"],
                    "links": [store.link_text(x) + " " + x["title"] for x in d["links"]] or None, "entry": d["body"]})


def touched(conn: sqlite3.Connection, entries: Sequence[Mapping[str, Any]] = (), topics: Sequence[str] = ()) -> Optional[str]:
    """start_list.category_note for the caller: the categories it touches and has not loaded (D-705), or None."""
    w = who(conn)
    return start_list.category_note(conn, w.session, w.agent_id, entries, topics)


def kept(conn: sqlite3.Connection, *ids: str) -> list[dict[str, Any]]:
    """The decisions with these ids that are still there."""
    return [d for d in (store.get_decision_entry(conn, i) for i in ids) if d is not None]


@tool("The owner's decisions (D-242). find (keywords/topics; all: also done, superseded, proposed): lines only, "
      "NOT enough to act on: full=true or show (id) first. area (topics): current entries, short, in pages (page, after). propose "
      "(title, topics, project, words?, keywords?, supersedes?): your own, active at once (waits for the owner if "
      "it supersedes theirs). record (title, topics, project, words = the owner's quote(s) from one message of this "
      "session; ref if several match, or inbox:N of their answer click, words = the option's text): the "
      "owner's. project: its name; none only for rules of all. Close entries not judged are listed: "
      "repeat with judged={id: verdict}, or none_touch=why plus shown=[ids]. The same words of one message are refused "
      "twice (summary: which other point). resolve (id, other, keep = id|both, words = the owner's), "
      "ask (id, other, note): an open conflict. judge (id newer, judged={older: verdict}): two saved. " + decisions.HOW_FULL)
async def afclaude_decisions(action: Literal["find", "show", "propose", "record", "resolve", "judge", "ask", "area"],
                             keywords: Optional[list[str]] = None,
                             id: Optional[str] = None, full: bool = False, all: bool = False,
                             title: Optional[str] = None, topics: Optional[list[str]] = None,
                             words: Optional[str | list[str]] = None, scope: Optional[str] = None,
                             summary: Optional[str] = None,
                             interpretation: Optional[str] = None, project: Optional[str] = None,
                             supersedes: Optional[list[str]] = None, ref: Optional[str] = None,
                             judged: Optional[dict[str, str]] = None, none_touch: Optional[str] = None,
                             shown: Optional[list[str]] = None,
                             other: Optional[str] = None, keep: Optional[str] = None,
                             note: Optional[str] = None, page: int = 1, after: Optional[str] = None) -> str:
    conn = db()
    try:
        judging: dict[str, Any] = {"judged": judged, "none_touch": none_touch, "shown": shown}
        if action == "resolve":
            if not id or not other or not keep:
                raise ValueError("resolve needs id, other and keep")
            r = act(conn, "decision.resolve", decision=id, other=other, keep=keep, words=words, ref=ref)
            return out(compact(dict(r, categories=touched(conn, kept(conn, id, other)))))
        if action == "judge":
            if not id or not judged or len(judged) != 1:
                raise ValueError("judge needs id (the newer entry) and judged={older id: verdict}, one pair")
            (old, verdict), = judged.items()
            r = act(conn, "decision.judge", decision=id, other=old, verdict=verdict)
            return out(compact(dict(r, categories=touched(conn, kept(conn, id)))))
        if action == "ask":
            if not id or not other:
                raise ValueError("ask needs id and other")
            return out(act(conn, "decision.ask", decision=id, other=other, note=note))
        if action == "area":
            if not topics:
                raise ValueError("area needs topics")
            seen = visible(conn, "decisions", store.list_decision_entries(conn), lambda x: x.get("project_id"),
                           public_global=True)
            unknown = [t for t in topics if not any(t in d["topics"] for d in seen)]
            if unknown:
                raise ValueError(f"no decision has the topic {', '.join(unknown)}")
            w = who(conn)
            read, problem = start_list.seen_by(conn, w.session, w.agent_id)
            return decisions.area_text(seen, topics, page, after, read) + (f"\n{problem}" if problem else "")
        if action == "propose":
            if not title:
                raise ValueError("propose needs title")
            r = act(conn, "decision.add", title=title, topics=topics, author="task-manager", words=words,
                    scope=scope, interpretation=interpretation, keywords=keywords, project=project,
                    supersedes=supersedes, **judging)
            return out(compact({"id": r["id"], "title": r["title"], "state": r["state"], "topics": r["topics"],
                                "replaced": r.get("replaced"), "conflict_questions": r.get("conflict_questions"),
                                "supersedes": r["supersedes"], "where": r["where"], "new_topics": r.get("new_topics"),
                                "topic_note": r.get("topic_note"), "categories": touched(conn, topics=r["topics"]),
                                "note": ("Proposed: it changes an owner's decision, so it waits for the owner's "
                                         "confirmation." if r["state"] == "proposed"
                                         else "Recorded as your own decision, active at once (D-322).")}))
        if action == "record":
            if not title or not words:
                raise ValueError("record needs title and words (the owner's exact quote)")
            r = act(conn, "decision.add", title=title, topics=topics, author="owner", words=words,
                    summary=summary, scope=scope, interpretation=interpretation, keywords=keywords, project=project, ref=ref,
                    **judging)
            return out(compact({"id": r["id"], "title": r["title"], "state": r["state"], "date": r["date"],
                                "replaced": r.get("replaced"), "conflict_questions": r.get("conflict_questions"),
                                "source": r["source"], "topics": r["topics"], "where": r["where"],
                                "uncovered": r.get("uncovered"),
                                "new_topics": r.get("new_topics"),
                                "topic_note": r.get("topic_note"), "categories": touched(conn, topics=r["topics"]),
                                "note": "Recorded as the owner's decision, active, against their message."}))
        if action == "show":
            if not id:
                raise ValueError("show needs id")
            d = store.get_decision_entry(conn, id)
            gone = None
            if d is None and (gone := store.decision_successor(conn, id)) and gone["new"]:   # D-706
                d = store.get_decision_entry(conn, gone["new"])
            if d is None or not visible(conn, "decisions", [d], lambda x: x.get("project_id"), public_global=True):
                raise store.NotFound(f"no decision {id}" + (" (a one-off that is over, tidied away)" if gone else ""))
            res_show: dict[str, Any] = dict(decision_full(d), note=FULL_NOTICE)
            if gone:
                res_show["replaced"] = gone
            return out(res_show)
        hits = visible(conn, "decisions", store.find_decision_entries(conn, keywords or [],
                                                                      None if all else ("active", "partial")),
                       lambda x: x.get("project_id"), public_global=True)
        listed = hits[:DECISION_HITS]
        res: dict[str, Any] = {"hits": [decision_full(d) if full else decision_line(d) for d in listed]}
        if len(hits) > len(listed):
            res["more"] = [d["id"] for d in hits[len(listed):]]
        res["note"] = FULL_NOTICE if full else EXPAND_NOTICE
        return out(res)
    finally:
        conn.close()


def prompt_preview(conn: sqlite3.Connection, project: Optional[str], declared: set[str],
                   values: Optional[Mapping[str, str]]) -> tuple[Optional[dict[str, str]], dict[str, Any]]:
    """(the project's variable values, the system variables) for a preview: the project's own, its
    tool paths, the session_stop_pct setting, `values`; any other system variable shows as <name>."""
    pvals, path = None, None
    if project is not None and project.strip():
        p = store.get_project(conn, int(project) if project.isdigit() else project)
        if p is None or not visible(conn, "prompts", [p], lambda x: x["id"]):
            raise store.NotFound(f"no project {project!r}")
        pvals, path = prompts.project_values(conn, p["id"]), p["path"] or None
    system = prompts.preview_system(path, dict(values or {}), declared)
    return pvals, {v: system.get(v, f"<{v}>") for v in declared}


@tool("The prompts AFClaude sends (read-only; an owner override replaces the default system-wide). list: prompts "
      "and bundles, with each override's flags. bundle (name = kind) / render (name = prompt): the text a sender "
      "sends, for a project's variable values; values: system variables, the rest show as <name>. bundle: manager=false "
      "(a neutral session), hooked=true (a session the hook gave the rules) change the rules tail.", read_only=True)
async def afclaude_prompts(action: Literal["list", "bundle", "render"], name: Optional[str] = None,
                           project: Optional[str] = None, values: Optional[dict[str, str]] = None,
                           manager: bool = True, hooked: bool = False, ctx: Optional[Context] = None) -> str:
    conn = db()
    try:
        try:
            if action == "list":
                status = {r["name"]: r for r in prompts.override_status(conn)}
                return out({"prompts": [compact({
                    "name": n, "system": sorted(sp.system), "project": sorted(sp.project), "used_by": sp.used_by,
                    "bundles": prompts.bundles_using(n),
                    "override": compact({k: status[n][k] for k in ("version", "updated_at", "updated_by", "base_outdated",
                                                                    "default_changed", "fits")}) if n in status else None})
                    for n, sp in sorted(prompts.PROMPTS.items())],
                    "bundles": [{"kind": k, "parts": [part.prompt or ("insert" if part.insert else "rules")
                                                      for part in b.parts], "flat": b.flat, "used_by": b.used_by}
                                for k, b in sorted(prompts.BUNDLES.items())]})
            if not name:
                raise ValueError(f"{action} needs name")
            if project is not None:
                project = await resolve_dir_arg(ctx, project)
            if action == "bundle":
                kind = prompts.check_bundle(name)
                pvals, system = prompt_preview(conn, project, prompts.bundle_system(kind), values)
                b = prompts.BUNDLES[kind]
                return out({"kind": kind, "flat": b.flat,
                            "parts": [part.prompt or ("insert: " + part.insert if part.insert else "rules")
                                      for part in b.parts],
                            "text": prompts.bundle_in(conn, kind, pvals, system, hooked=hooked,
                                                       manager=manager)})
            prompt_name = prompts.check_name(name)
            pvals, system = prompt_preview(conn, project, set(prompts.PROMPTS[prompt_name].system), values)
            return out({"name": prompt_name, "text": prompts.render_in(conn, prompt_name, pvals, system)})
        except prompts.UnknownPrompt as e:
            raise store.NotFound(str(e)) from None
        except prompts.UnknownBundle as e:
            raise store.NotFound(str(e)) from None
        except prompts.StaleOverride as e:
            raise ValueError(str(e)) from None
    finally:
        conn.close()


def notice_brief(n: Mapping[str, Any]) -> dict[str, Any]:
    return compact({"id": n["id"], "title": n["title"], "text": n["text"], "project": n["project_name"],
                    "posted": bt(n["created_at"]), "by": n["created_by"], "source": n["source"],
                    "dismissed": bt(n["dismissed_at"])})


@tool("Notices for the owner on the AFClaude dashboard (D-306), shown until dismissed. post: title (one line), "
      "text (the full content, no file pointers), optional project, replaces (+ reason). list (all: also dismissed). "
      "dismiss, only when it no longer holds: reason, and solved (fully over) or replaced_by.")
async def afclaude_notice(action: Literal["post", "list", "dismiss"], title: Optional[str] = None,
                          text: Optional[str] = None, project: Optional[str] = None, all: bool = False,
                          notice_id: Optional[int] = None, reason: Optional[str] = None, solved: bool = False,
                          replaced_by: Optional[int] = None, replaces: Optional[int] = None,
                          ctx: Optional[Context] = None) -> str:
    conn = db()
    try:
        if action == "list":
            return out({"notices": [notice_brief(n) for n in visible(
                conn, "notices", store.list_notices(conn, include_dismissed=all), lambda n: n["project_id"])]})
        if action == "dismiss":
            given = {"reason": reason, "solved": solved or None, "replaced_by": replaced_by}
            n = act(conn, "notice.dismiss", notice_id=notice_id, **{k: v for k, v in given.items() if v is not None})
            return out(notice_brief(n))
        params: dict[str, Any] = {"title": title, "text": text}
        params.update({k: v for k, v in (("replaces", replaces), ("reason", reason)) if v is not None})
        if project is not None and project.strip():
            ref = await resolve_dir_arg(ctx, project)
            p = store.get_project(conn, ref)
            if p is None:
                raise store.NotFound(f"no project {project!r}")
            params["project"] = p["id"]
        return out(notice_brief(act(conn, "notice.post", **params)))
    finally:
        conn.close()



def proposal_brief(p: Mapping[str, Any], names: Mapping[int, str], full: bool = False) -> dict[str, Any]:
    d = compact({"id": p["id"], "project": names.get(p["project_id"]), "agent": p["actor"], "action": p["action"],
                 "summary": p["summary"], "status": p["status"], "proposed": bt(p["created_at"]),
                 "decided": bt(p["decided_at"]), "reviewer": p["reviewer"], "note": p["note"],
                 "version_seen": p["version_seen"], "run": p["run_id"],
                 "shadow": "applied in the shadow week" if p["shadow"] else None})
    if full:
        d["payload"] = p["payload"]
    return d


@tool("Agents' proposals for the task-manager. status: open (default: proposed + postponed), all (incl. decided and "
      "shadow-mode ones, already applied), or one status; id: one with its full payload. Decide with afclaude_review.",
      read_only=True)
async def afclaude_proposals(status: str = "open", project: Optional[str] = None, id: Optional[int] = None,
                             ctx: Optional[Context] = None) -> str:
    project = await resolve_dir_arg(ctx, project)
    conn = db()
    try:
        names = {int(p["id"]): str(p["name"]) for p in store.list_projects(conn)}
        if id is not None:
            p = store.get_proposal(conn, id)
            if p is None or not visible(conn, "proposals", [p], lambda r: r["project_id"]):
                raise store.NotFound(f"no proposal P-{id}")
            return out(proposal_brief(p, names, full=True))
        pr = None
        if project:
            proj = store.get_project(conn, project)
            if proj is None:
                raise store.NotFound(f"no project {project!r}")
            pr = int(proj["id"])
        rows = store.list_proposals(conn, project_id=pr, status=None if status in ("open", "all") else status,
                                    open_only=status == "open", include_shadow=status != "open")
        rows = visible(conn, "proposals", rows, lambda r: r["project_id"])
    finally:
        conn.close()
    return out({"proposals": [proposal_brief(r, names) for r in rows]})


@tool("Review an agent's proposal (id from afclaude_proposals): approve (applies it as you), edit (with `payload`: "
      "fields laid over the proposed ones), reject (needs a note) or postpone (stays open for your next start). "
      "A stale version is a conflict: edit or reject.")
async def afclaude_review(id: int, decision: Literal["approve", "edit", "reject", "postpone"],
                          note: Optional[str] = None, payload: Optional[dict[str, Any]] = None) -> str:
    conn = db()
    try:
        r = act(conn, "proposal.review", proposal_id=id, decision=decision, note=note, payload=payload)
    finally:
        conn.close()
    return out(r)


@tool("Run now, no window/budget gate: work (project), continue (stalled session), review, "
      "sprint_start (project, mode week-full|extra-reset) / sprint_stop")
async def afclaude_request(kind: Literal["work", "continue", "review", "sprint_start", "sprint_stop"],
                           target: Optional[str] = None, mode: Optional[str] = None,
                           ctx: Optional[Context] = None) -> str:
    import runner
    conn = db()
    try:
        if kind == "continue":
            target = cli.resolve_session(conn, (target or "").strip())
        elif kind in ("work", "sprint_start", "sprint_stop") and target is not None:
            target = await resolve_dir_arg(ctx, target)
        usage = cli.run_now_usage()       # phase 3b S5 risk: it spends budget outside the plan
        extra = {} if mode is None else {"mode": mode}
        r = act(conn, "request.add", kind=cli.RUN_NOW_KINDS.get(kind, kind), target=target, **extra)
    finally:
        conn.close()
    runner.wake()
    return out(dict(request_brief(r), usage=usage))


def request_brief(r: Mapping[str, Any]) -> dict[str, Any]:
    res = json.loads(r["result"]) if r.get("result") else {}
    return compact({"id": r["id"], "kind": r["kind"], "target": r["target"], "status": r["status"],
                    "at": bt(r["ts"]), "by": r["actor"], "tmux": res.get("tmux"), "reason": res.get("reason")})

def main(argv: list[str]) -> int:
    """`mcp_server.py [stdio]` (what Claude Code starts, one process per session) or `serve` / `health`: the MCP
    service's HTTP transport (`afclaude mcp serve|health`, mcp_service.py, the one serve path, D-343)."""
    cmd = argv[0] if argv else "stdio"
    if cmd == "stdio":
        try:
            mcp_http.check_stdio_env(os.environ)
        except mcp_http.Refused as e:
            print(f"afclaude mcp: {e}", file=sys.stderr)
            return 1
        server.run("stdio")
        return 0
    if cmd in ("serve", "health"):
        import mcp_service
        return mcp_service.main(argv)
    sys.exit(f"usage: mcp_server.py [stdio|serve|health] (got {cmd!r})")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
