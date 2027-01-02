"""The permission matrix: who may call which action (phase 5a A3, docs/phase5a_plan.md §0, §2, §3.4, §3.7).

One table (`MATRIX`) holds a `Perm` per action; `check()` resolves the caller's principal (roles.parse_actor,
its grants, the project it manages or works in) and the target's project(s) and returns a `Verdict`:
allowed, proposal (an agent's write that becomes a proposal for the task-manager, actions.perform A4) or refused.
`check()` only reads. actions.perform() acts on the verdict: allowed runs, proposal is stored, refused raises
RoleRefusal (always; there is no other rule besides the actions' own checks).

Owner decisions it carries out: D-149/D-172 (global = owner only, several owners), D-184/D-190/D-192 (manager =
editor + forcing a run + granting editor/viewer; editors and managers make project decisions), D-186 (the
message box wakes for owners and managers only: delivery, not a permission), D-196 (viewers read questions, never
answer), D-160/D-182/D-185 (agents: direct writes, proposals, refusals), D-195/D-198 (a machine user is a user
with grants, none until given; a session AFClaude drives is task-manager or agent whatever token it carries),
D-283 (the task-manager clears a pause), D-299 (stalled sessions and rules are global, owner only), D-106 (the
AFClaude task-manager's deploy steps), D-290/D-330 (the host's own sessions are the owner `cli`).

Advisory, not authentication (plan A3): the actor string comes from identity.py, which every caller on this
host can influence; only the machine token is a credential.

No import of actions.py (it imports this module): the scope resolvers and predicates read the tables through
store.py. mypy --strict.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Final, Literal, Optional

import afclaude_config
import host
import roles
import store

Outcome = Literal["allowed", "proposal", "refused", "filtered"]
TmMode = Literal["no", "own_project", "self_project", "if"]
AgentMode = Literal["refuse", "propose", "direct_if"]
Params = Mapping[str, Any]
Scope = tuple[Optional[int], ...]

SCOPE_GLOBAL: Scope = (None,)


class Unresolved(Exception):
    """The target (task, decision, ...) can't be found: the action raises its own NotFound, the check leaves it."""


@dataclass(frozen=True)
class Perm:
    """One action's permission entry (§3.4).
    scope          a key of SCOPES: the project(s) the call touches (None in the result = global)
    human          the least role on every touched project (`owner` for global things; None = an internal step
                   no role-bearing user takes: runners and the host's own hand-run)
    force          a forcing write (a run past usage, D-184/D-190): needs manager, an editor may not
    task_manager   no | own_project (a project it manages) | self_project (AFClaude's own task-manager: deploy
                   steps, the install-wide resume) | if (no project needed, `tm_if` decides)
    tm_if          a PREDICATES name that must also hold for a task-manager
    agent          refuse | propose (a proposal in its own project) | direct_if (`agent_if` holds: a direct
                   write; else a proposal, or a refusal with agent_miss="refuse")
    runner         a runner component (runner:<component>) may call it
    credential     no principal: the credential in the params is the check (machine.register, machine.seen)
    kinds          principal kinds allowed outright (the login flow: user, setup), `kinds_if` narrows them
    """
    scope: str = "global"
    human: Optional[roles.Role] = "owner"
    force: bool = False
    task_manager: TmMode = "no"
    tm_if: Optional[str] = None
    agent: AgentMode = "refuse"
    agent_if: Optional[str] = None
    agent_miss: Literal["propose", "refuse"] = "propose"
    runner: bool = False
    credential: bool = False
    kinds: tuple[str, ...] = ()
    kinds_if: Optional[str] = None
    note: str = ""


@dataclass(frozen=True)
class Verdict:
    outcome: Outcome
    reason: str
    projects: Scope = ()
    role: Optional[str] = None


@dataclass(frozen=True)
class Who:
    """The caller as the matrix needs it. `kind`: host | user | machine | task-manager | agent | runner | setup |
    login (the dashboard's login endpoint, before there is a user) | web (the web process itself) | other; `family`: the session's /clear chain (task-manager, agent); `managed`: projects the session is the
    task-manager of; `working`: projects an agent works in (driven_sessions.project_id, or its task-manager's);
    `self_tm`: it is AFClaude's own task-manager."""
    kind: str
    actor: str
    session: Optional[str] = None
    user_id: Optional[int] = None
    active: bool = True
    grants: tuple[roles.GrantRow, ...] = ()
    family: tuple[str, ...] = ()
    managed: frozenset[int] = frozenset()
    working: frozenset[int] = frozenset()
    self_tm: bool = False


# ---------------------------------------------------------------- the caller

def afclaude_project_id(conn: sqlite3.Connection) -> Optional[int]:
    """AFClaude's own project: the one whose path is this repository (plan §0, D-283/D-106). That is the
    host checkout (`host.repo_dir()`; in the image the code is at /app, K1), as projects.path holds it."""
    here = os.path.realpath(host.repo_dir())
    for r in conn.execute("SELECT id, path FROM projects WHERE path IS NOT NULL"):
        if os.path.realpath(os.path.expanduser(r["path"])) == here:
            return int(r["id"])
    return None


def _in(sql: str, ids: tuple[str, ...]) -> str:
    return sql.replace("{marks}", ",".join("?" * len(ids)))


def who_is(conn: sqlite3.Connection, actor: str, session: Optional[str] = None) -> Who:
    p = roles.parse_actor(actor)
    kind: str = p.kind
    if p.kind == "other":
        kind = ("runner" if actor in ("dispatcher", "keepalive") else actor if actor in ("setup", "login", "web")
                else "other")
    if p.has_grants and p.user_id is not None:
        u = store.get_user(conn, p.user_id)
        grants = tuple(roles.GrantRow(g["user_id"], g["scope"], g["project_id"], g["level"], g["source"])
                       for g in store.list_grants(conn, p.user_id))
        # the actor's kind must be the row's: user:<id> of a machine's row is nobody (a machine has no login)
        active = (u is not None and u["revoked_at"] is None
                  and u["kind"] == ("machine" if p.kind == "machine" else "person"))
        return Who(kind, actor, session, p.user_id, active, grants)
    sid = p.session or session
    if kind in ("task-manager", "agent") and sid and sid != "unknown":
        fam = tuple(store.session_family(conn, sid))
        managed = frozenset(int(r[0]) for r in conn.execute(
            _in("SELECT id FROM projects WHERE manager_session IN ({marks})", fam), fam))
        driven = frozenset(int(r[0]) for r in conn.execute(
            _in("SELECT project_id FROM driven_sessions WHERE project_id IS NOT NULL AND session_id IN ({marks})",
                fam), fam))
        own = afclaude_project_id(conn)
        return Who(kind, actor, sid, None, True, (), fam, managed, managed | driven,
                   own is not None and own in managed)
    return Who(kind, actor, session)


def role_on(who: Who, project: Optional[int]) -> Optional[str]:
    return roles.effective_role(who.grants, project)


# ---------------------------------------------------------------- scope resolvers: params -> projects

Resolver = Callable[[sqlite3.Connection, Params], Scope]


def _project_ref(conn: sqlite3.Connection, ref: Any, create_is_global: bool = False) -> Optional[int]:
    """A `project` param (name, id or directory; None = no project) -> its id; None for no project and, with
    create_is_global, for a name that doesn't exist (task.add creates it: creating a project is global). Read
    exactly as the actions read it: the text "1" is a name, never project 1."""
    if ref is None or (isinstance(ref, str) and not ref.strip()):
        return None
    try:
        p = store.get_project(conn, ref)
    except ValueError as e:
        raise Unresolved(str(e)) from None
    if p is None:
        if create_is_global:
            return None
        raise Unresolved(f"no project {ref!r}")
    return int(p["id"])


def _r_project(conn: sqlite3.Connection, p: Params) -> Scope:
    return (_project_ref(conn, p.get("project"), create_is_global=True),)


def _r_project_strict(conn: sqlite3.Connection, p: Params) -> Scope:
    return (_project_ref(conn, p.get("project")),)


def _task_project(conn: sqlite3.Connection, task_id: Any) -> Optional[int]:
    if isinstance(task_id, bool) or not isinstance(task_id, int):
        raise Unresolved("task id is not a number")
    t = store.get_task(conn, task_id)
    if t is None:
        raise Unresolved(f"no task #{task_id}")
    return None if t["project_id"] is None else int(t["project_id"])


def _r_task(conn: sqlite3.Connection, p: Params) -> Scope:
    out = [_task_project(conn, p.get("task_id"))]
    if "project" in p:                             # task.edit's project field: the target counts too (None: no project)
        out.append(_project_ref(conn, p["project"], create_is_global=True))
    return tuple(dict.fromkeys(out))


FOR_ALL = "none"                     # the `project` word for "for all projects" where None means "not said"


def _no_home(conn: sqlite3.Connection, why: str) -> str:
    """The refusal of a new decision whose project nothing says."""
    names = ", ".join(p["name"] for p in store.list_projects(conn)) or "none yet"
    return (f"NOT SAVED: {why}name the project (--project; MCP project): its name for what concerns that project "
            f"only, {FOR_ALL} only for a rule every project follows. Projects: {names}")


def decision_home(conn: sqlite3.Connection, project: Any, supersedes: Any) -> Optional[int]:
    """The project (None = for all) a new decision goes to, read by the matrix and by decision.add alike: the
    one named (FOR_ALL = for all); else that of the entries it supersedes, which must agree; else refused
    (ValueError): an entry is never for all projects by omission."""
    if project == FOR_ALL:
        return None
    if project is not None:
        p = store.get_project(conn, project, nearest=False)
        if p is None:
            raise store.NotFound(f"no project {project!r}")
        return int(p["id"])
    homes: dict[Optional[int], list[str]] = {}
    for i in ([] if supersedes is None else supersedes if isinstance(supersedes, list) else [supersedes]):
        d = store.get_decision_entry(conn, i)
        if d is None:
            raise store.NotFound(f"no decision {i}")
        homes.setdefault(d["project_id"], []).append(d["id"])
    if len(homes) > 1:
        raise ValueError(_no_home(conn, "the superseded decisions are in different projects ("
                                  + ", ".join(i for ids in homes.values() for i in ids) + "): "))
    if not homes:
        raise ValueError(_no_home(conn, ""))
    return next(iter(homes))


def _r_decision(conn: sqlite3.Connection, p: Params) -> Scope:
    """A decision's project; an install-wide one (project NULL) is global: owner only for humans (D-184 keeps
    global configuration out of project roles, plan §0). check() maps it to AFClaude's own project for a
    task-manager and an agent (`_afclaude_scope`): AFClaude's own task-manager writes install-wide decisions
    and agents propose to it."""
    if "decision" in p:
        d = store.get_decision_entry(conn, p["decision"])
        if d is None:
            raise Unresolved(f"no decision {p['decision']}")
        pid = d.get("project_id")
    else:
        try:
            pid = decision_home(conn, p.get("project"), p.get("supersedes"))
        except (ValueError, store.NotFound) as e:
            raise Unresolved(str(e)) from None
    return SCOPE_GLOBAL if pid is None else (int(pid),)


def _r_decision_move(conn: sqlite3.Connection, p: Params) -> Scope:
    """Every moved decision's project and the target: rights are needed on the old and the new one. Anything
    the action refuses anyway (no ids, an unknown id or project) is Unresolved."""
    ids = p.get("ids")
    if not isinstance(ids, list) or not ids:
        raise Unresolved("no decision ids")
    scope: list[Optional[int]] = []
    for i in ids:
        try:
            d = store.get_decision_entry(conn, i)
        except ValueError as e:
            raise Unresolved(str(e)) from None
        if d is None:
            raise Unresolved(f"no decision {i}")
        scope.append(d["project_id"])
    scope.append(_project_ref(conn, p.get("project")))
    return tuple(dict.fromkeys(scope))


def _r_decision_question(conn: sqlite3.Connection, p: Params) -> Scope:
    """A decision question is held to the decision's project (the one for all projects: owners), whatever project
    the question sits in; any other task to its own (the action refuses it)."""
    t = _task(conn, p)
    d = None if t is None or not t.get("decision_id") else store.get_decision_entry(conn, t["decision_id"])
    if d is None:
        return _r_task(conn, p)
    return SCOPE_GLOBAL if d["project_id"] is None else (int(d["project_id"]),)


def _r_tidy_entry(conn: sqlite3.Connection, p: Params) -> Scope:
    """The projects of the entries a tidy-up proposal takes away (`by` only stays)."""
    x = next((x for x in store.decision_proposals(conn) if x["id"] == p.get("proposal")), None)
    if x is None:
        raise Unresolved(f"no tidy-up proposal {p.get('proposal')}")
    scope = [d["project_id"] for i, d in x["before"].items() if i != x["after"].get("by")]
    return tuple(dict.fromkeys(scope))


def _afclaude_scope(conn: sqlite3.Connection, perm: Perm, scope: Scope) -> Scope:
    """What a task-manager or agent is held to: an install-wide decision or a dismissed notice (scope NULL) counts as a thing of
    AFClaude's own project, so only a task-manager that manages it (or an agent working in it) qualifies."""
    if perm.scope not in ("decision", "decision_move", "notice_dismiss", "tidy_entry") or None not in scope:
        return scope
    own = afclaude_project_id(conn)
    return tuple(own if p is None else p for p in scope)


def _session_projects(conn: sqlite3.Connection, sid: Any) -> Scope:
    """Every project the session is the task-manager of (one session may run several: a write to it reaches them all),
    else the one it was started for, else none (global)."""
    if not isinstance(sid, str):
        return SCOPE_GLOBAL
    return tuple(store.session_projects(conn, sid.strip())) or SCOPE_GLOBAL


def _r_project_edit(conn: sqlite3.Connection, p: Params) -> Scope:
    """project.edit: the project, and those a session named as its task-manager already runs: taking over another
    project's session would open that session's inbox and hand-offs."""
    pid = _project_ref(conn, p.get("project"))
    return tuple(dict.fromkeys((pid, *(x for x in _session_projects(conn, p.get("manager_session")) if x is not None))))


def _r_handoff(conn: sqlite3.Connection, p: Params) -> Scope:
    """The project named and the session's own: the hand-off is given back to the session, whatever project it names."""
    own = _session_projects(conn, p.get("session_id"))
    if p.get("project") is None:
        return own
    return tuple(dict.fromkeys((_project_ref(conn, p["project"]), *(x for x in own if x is not None))))


def _r_inbox_post(conn: sqlite3.Connection, p: Params) -> Scope:
    """Where a message goes: its project, else its session's project, else the first task-manager's (D-064). A reply
    to a notice (D-409) is held to the notice's own scope: who may dismiss it may reply (an install-wide one is
    global: the owner). A follow-up (`parent`, D-324) goes to its thread's session."""
    if p.get("notice") is not None:
        return _r_notice(conn, {"notice_id": p["notice"]})
    if p.get("decision") is not None:     # X3: the decision's project; a new one's, where none means all
        if p["decision"] == "new":
            return (None,) if p.get("project") is None else (_project_ref(conn, p["project"]),)
        d = store.get_decision_entry(conn, p["decision"])
        if d is None:
            raise Unresolved(f"no decision {p['decision']!r}")
        return (d["project_id"],)
    if p.get("parent") is not None:
        return _r_inbox_message(conn, {"message_id": p["parent"]})
    if p.get("project") is not None:
        return (_project_ref(conn, p["project"]),)
    if p.get("session_id") is not None:
        return _session_projects(conn, p["session_id"])
    tms = store.manager_sessions(conn)
    if not tms:
        raise Unresolved("no task-manager session exists")
    return (int(tms[0]["project_id"]),)


def _r_inbox_message(conn: sqlite3.Connection, p: Params) -> Scope:
    mid = p.get("message_id")
    m = store.get_inbox(conn, mid) if isinstance(mid, int) and not isinstance(mid, bool) else None
    if m is None:
        raise Unresolved(f"no inbox message {mid!r}")
    return _session_projects(conn, m["session_id"])


def _r_notice(conn: sqlite3.Connection, p: Params) -> Scope:
    if "notice_id" in p:
        nid = p["notice_id"]
        n = store.get_notice(conn, nid) if isinstance(nid, int) and not isinstance(nid, bool) else None
        if n is None:
            raise Unresolved(f"no notice {nid!r}")
        return (None if n["project_id"] is None else int(n["project_id"]),)
    pid = p.get("project")                              # notice.post: a project id (or none: install-wide)
    return (None if pid is None else _project_ref(conn, pid),)


def _r_request(conn: sqlite3.Connection, p: Params) -> Scope:
    """work_on_now targets a project; continue_now (a stalled session, D-299) and review_now are global."""
    if p.get("kind") == "work_on_now" and p.get("target") is not None:   # (a sprint spends the account's week: global)
        return (_project_ref(conn, p["target"]),)
    return SCOPE_GLOBAL


def _r_grant(conn: sqlite3.Connection, p: Params) -> Scope:
    """The owner role is global; a level on a project is that project's (its managers grant editor/viewer)."""
    if p.get("scope") == "project" and p.get("project") is not None:
        return (_project_ref(conn, p["project"]),)
    return SCOPE_GLOBAL


def _r_proposal(conn: sqlite3.Connection, p: Params) -> Scope:
    """A proposal belongs to the project it was proposed in (A4); one that can't be found is the action's NotFound."""
    pid = p.get("proposal_id")
    if isinstance(pid, bool) or not isinstance(pid, int):
        raise Unresolved("proposal id is not a number")
    row = store.get_proposal(conn, pid)
    if row is None:
        raise Unresolved(f"no proposal P-{pid}")
    return (row["project_id"],)


def _r_refusal(conn: sqlite3.Connection, p: Params) -> Scope:
    """A kind of refused call belongs to the project it was refused in (D-425)."""
    cid = p.get("cause_id")
    row = store.get_refusal_cause(conn, cid) if isinstance(cid, int) and not isinstance(cid, bool) else None
    if row is None:
        raise Unresolved(f"no refused kind of call #{cid}")
    return (row["project_id"],)


def sent_projects(conn: sqlite3.Connection, table: str, row: Mapping[str, Any]) -> Scope:
    """The projects of where a file or picture was sent (a row of `files` or `pictures`): what its thread is about
    (a notice, a question), else its chat's; (None,) for none, and for an upload not sent yet."""
    keys = row.keys()
    if table == "pictures" and row["task_id"] is not None:
        t = conn.execute("SELECT project_id FROM tasks WHERE id=?", (row["task_id"],)).fetchone()
        return (None if t is None or t[0] is None else int(t[0]),)
    if table == "pictures" and "notice_id" in keys and row["notice_id"] is not None:
        return _r_notice(conn, {"notice_id": row["notice_id"]})
    if row["inbox_id"] is None:
        return SCOPE_GLOBAL
    m = conn.execute("SELECT id, parent_id, question_id, session_id FROM inbox_messages WHERE id=?",
                     (row["inbox_id"],)).fetchone()
    if m is None:
        return SCOPE_GLOBAL
    root = conn.execute("SELECT notice_id, question_id FROM inbox_messages WHERE id=?",
                        (m["parent_id"] or m["id"],)).fetchone()
    if root["notice_id"] is not None:
        return _r_notice(conn, {"notice_id": root["notice_id"]})
    question = m["question_id"] or root["question_id"]
    if question is not None:
        return sent_projects(conn, "pictures", {"task_id": question, "inbox_id": None})
    return _session_projects(conn, m["session_id"])


def _r_attachments(conn: sqlite3.Connection, p: Params) -> Scope:
    """The projects of the named files and pictures; None (global) for one without a project."""
    out: list[Optional[int]] = []
    for table in ("files", "pictures"):
        for number in p.get(table) or []:
            row = (conn.execute(f"SELECT * FROM {table} WHERE id=?", (number,)).fetchone()
                   if type(number) is int else None)
            if row is None:
                raise Unresolved(f"no {table[:-1]} {number!r}")
            out += sent_projects(conn, table, row)
    if not out:
        raise Unresolved("no file or picture named")
    return tuple(dict.fromkeys(out))


SCOPES: dict[str, Resolver] = {
    "attachments": _r_attachments,
    "global": lambda conn, p: SCOPE_GLOBAL,
    "some_project": lambda conn, p: tuple(int(r[0]) for r in conn.execute("SELECT id FROM projects")),
    "project": _r_project,
    "project_strict": _r_project_strict,
    "project_edit": _r_project_edit,
    "task": _r_task,
    "decision": _r_decision,
    "decision_question": _r_decision_question,
    "decision_move": _r_decision_move,
    "tidy_entry": _r_tidy_entry,
    "doc": _r_project_strict,
    "handoff": _r_handoff,
    "inbox_post": _r_inbox_post,
    "inbox_message": _r_inbox_message,
    "notice": _r_notice, "notice_dismiss": _r_notice,
    "request": _r_request,
    "grant": _r_grant,
    "proposal": _r_proposal,
    "refusal": _r_refusal,
}


# ---------------------------------------------------------------- predicates (agents' direct writes, the exceptions)

Predicate = Callable[[sqlite3.Connection, Who, Params], bool]


def _p_pause_clear(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """D-283: a task-manager only clears a pause (after investigating); setting one stays the owner's."""
    return p.get("paused") is False


def _p_own_session(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    sid = p.get("session_id")
    return isinstance(sid, str) and sid.strip() in who.family


def _task(conn: sqlite3.Connection, p: Params) -> Optional[Mapping[str, Any]]:
    tid = p.get("task_id")
    return store.get_task(conn, tid) if isinstance(tid, int) and not isinstance(tid, bool) else None


def _p_assigned_task(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """The task is assigned to the caller's session (task.start sets it): own status and notes (§3.7)."""
    t = _task(conn, p)
    return t is not None and t["assigned_session"] is not None and str(t["assigned_session"]) in (*who.family,
                                                                                                  who.actor)


def _p_start_pending(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    t = _task(conn, p)
    return t is not None and t["status"] == "pending" and t["project_id"] is not None


def _p_alerts_doc(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """A failure escalation (§7.8): an append to the project's own `alerts` doc."""
    return p.get("name") == "alerts"


def _p_review_session(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """D-291: the usage review session writes its own prediction numbers directly."""
    if not who.family:
        return False
    return conn.execute(_in("SELECT 1 FROM driven_sessions WHERE kind='review' AND session_id IN ({marks}) LIMIT 1",
                            who.family), who.family).fetchone() is not None


USAGE_REVIEW_PROMPT = "usage_review"     # the prompt that marks a nightly task as the monthly usage review (usage_review.MONTHLY_PROMPTS)
REVIEW_REPORT_RE = re.compile(r"^review:\d{4}-\d{2}-\d{2}$")      # the name usage_review.report_doc gives the report
NIGHT_RUN_SPAN = afclaude_config.SESSION_LENGTH + timedelta(hours=1)   # nightly_tasks.RUN_SPAN: a night run's length
NIGHT_RUN_RESULTS = ("continued-in-place", "no-reply-within-timeout")   # keepalive.RUN_RESULTS: fires that started a run


def _ts(s: object) -> Optional[datetime]:
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00")) if isinstance(s, str) and s else None
    except ValueError:
        return None
    return t if t is not None and t.tzinfo is not None else None      # a naive time can't be compared: malformed


def _worker_id(who: Who) -> Optional[str]:
    """The agent id of a subagent of AFClaude's own task-manager (the nightly tasks run in this checkout's night
    starts): its actor is agent:<session>:<agent id>, the session the task-manager's. None for anyone else."""
    return who.actor.split(":")[2] if who.self_tm and who.actor.count(":") == 2 else None


def _night_start(conn: sqlite3.Connection, name: str, since: datetime) -> Optional[datetime]:
    """The latest night start (a keep-alive handled entry that started a run) that took the task `name` along
    since it was due: the same data nightly_tasks.carried reads."""
    best: Optional[datetime] = None
    for path, payload in store.state_rows(conn, "keepalive").items():
        keys = json.loads(path)
        if not (isinstance(keys, list) and len(keys) == 2 and keys[0] == "handled"):
            continue
        h = json.loads(payload)
        at = _ts(h.get("at")) if isinstance(h, dict) else None
        if (at is not None and at >= since and h.get("result") in NIGHT_RUN_RESULTS
                and name in (h.get("nightly_tasks") or []) and (best is None or at > best)):
            best = at
    return best


def _review_tasks(conn: sqlite3.Connection, who: Who) -> list[tuple[str, datetime]]:
    """The usage-review nightly tasks the worker `who` is working on right now -> (report doc, due_from).
    The task is the one usage_review.py scheduled (added by a runner, `by` is set once by add, and its row last
    written by a runner: the CLI an agent can run can't open this window, and a later runner re-save of its row
    doesn't make it a runner's), pending, due, with the date-named report doc; a night start took it along and
    its run (RUN_SPAN) isn't over; and the caller's own open agent_runs row (the SubagentStart hook's) began
    after that start. A malformed row is skipped (no right), not an error."""
    agent = _worker_id(who)
    if agent is None:
        return []
    now = datetime.now(timezone.utc)
    out: list[tuple[str, datetime]] = []
    rows = conn.execute("SELECT path, payload, actor FROM runner_state WHERE account_id=? AND component=?",
                        (store.DEFAULT_ACCOUNT, "nightly_tasks")).fetchall()
    for path, payload, actor in rows:
        try:
            keys, task = json.loads(path), json.loads(payload)
        except ValueError:
            continue
        if not (isinstance(keys, list) and len(keys) == 2 and keys[0] == "tasks" and isinstance(task, dict)
                and isinstance(actor, str) and actor.startswith("runner:")
                and isinstance(task.get("by"), str) and task["by"].startswith("runner:")):
            continue
        due, report, prompts = _ts(task.get("due_from")), task.get("report"), task.get("prompts")
        if (task.get("status") != "pending" or due is None or due > now or not isinstance(prompts, list)
                or USAGE_REVIEW_PROMPT not in prompts or not isinstance(report, str)
                or not REVIEW_REPORT_RE.match(report) or not isinstance(task.get("name"), str)):
            continue
        start = _night_start(conn, task["name"], due)
        if start is None or now > start + NIGHT_RUN_SPAN:           # the window ends with the night run
            continue
        run = conn.execute(_in("SELECT started_at FROM agent_runs WHERE session_id IN ({marks}) AND agent_id=? "
                               "AND ended_at IS NULL ORDER BY id DESC LIMIT 1", who.family),
                           (*who.family, agent)).fetchone()
        began = _ts(run["started_at"]) if run is not None else None
        if began is not None and began >= start:
            out.append((report, due))
    return out


def _p_review_task_worker(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """D-291 under D-254: the monthly usage review is a nightly task done by a worker subagent of AFClaude's
    task-manager, not a session of its own: in a night run that took the task along, its workers write the
    review's own prediction numbers directly, until the report doc is written (the report is the last step)."""
    own = afclaude_project_id(conn)
    for report, due in _review_tasks(conn, who):
        doc = store.get_doc(conn, own, report) if own is not None else None
        written = _ts(doc["updated_at"]) if doc else None
        if written is None or written < due:
            return True
    return False


def _p_review_writer(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """The usage models' writer: a one-off review session (D-291) or the monthly review's worker."""
    return _p_review_session(conn, who, p) or _p_review_task_worker(conn, who, p)


def _p_review_report(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """D-291: the review writes its report doc directly: the doc the running usage-review task names as its
    report, in AFClaude's own project."""
    name, own = p.get("name"), afclaude_project_id(conn)
    if not isinstance(name, str) or own is None:
        return False
    try:
        if _project_ref(conn, p.get("project")) != own:
            return False
    except Unresolved:
        return False
    return name.strip() in [r for r, _ in _review_tasks(conn, who)]


def may_create_project(conn: sqlite3.Connection, grants: Sequence[roles.GrantRow]) -> bool:
    """D-732: owners always; managers too where the setting says so. Read at the press, and by the pages for
    their button."""
    if roles.is_owner(grants):
        return True
    if not any(g.scope == "project" and g.level == "manager" for g in grants):
        return False
    import actions      # late: actions imports this module
    return bool(actions.get_setting(conn, "project_create_by") == "managers")


def _p_project_creator(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """A manager's New project: only what the dashboard's form sends (no path, no rank). The colour is the new
    project's own, which whoever makes it chooses for everyone (D-496); no other project's (D-473)."""
    return (p.get("setup") is True and set(p) <= {"name", "description", "setup", "color"}
            and may_create_project(conn, who.grants))


def _p_self_user(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """A user acts on their own account (the login's group sync, 6b)."""
    return who.user_id is not None and p.get("user_id") == who.user_id


def _p_first_owner_link(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """The setup page, inside the transaction that spends a first-owner link (setup.claim_code marks it),
    while no person is an owner."""
    link = store.spending_link(conn) if conn.in_transaction else None
    return link is not None and link["kind"] == "first_owner" and not store.has_person_owner(conn)


def _p_first_owner_grant(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    return p.get("scope") == "owner" and _p_first_owner_link(conn, who, p)


def _p_self_or_link(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """A user's own factors; or the setup page writing them while it spends a link: the first owner's, or
    on a reset link only that user's."""
    if who.kind != "setup":
        return _p_self_user(conn, who, p)
    link = store.spending_link(conn) if conn.in_transaction else None
    if link is not None and link["kind"] == "reset":
        return bool(p.get("user_id") == link["user_id"])
    return _p_first_owner_link(conn, who, p)


def _p_self_or_login(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """A user's own passkey, or the login page switching one off after a failed check (6b)."""
    return who.kind == "login" or _p_self_user(conn, who, p)


def _p_own_login_session(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """A user ends their own browser sessions: one (`session_id`), or all of theirs (`user_id`)."""
    sid = p.get("session_id")
    if sid is None:
        return _p_self_user(conn, who, p)
    row = store.get_auth_session_by_id(conn, sid) if isinstance(sid, int) else None
    return row is not None and who.user_id is not None and row["user_id"] == who.user_id


def _p_tidy_proposal(conn: sqlite3.Connection, who: Who, p: Params) -> bool:
    """D-706: any agent adds tidy-up proposals (they change nothing until the owner approves each one)."""
    return True


PREDICATES: dict[str, Predicate] = {
    "tidy_proposal": _p_tidy_proposal,
    "pause_clear": _p_pause_clear, "own_session": _p_own_session, "assigned_task": _p_assigned_task,
    "start_pending": _p_start_pending, "alerts_doc": _p_alerts_doc, "review_session": _p_review_session,
    "review_writer": _p_review_writer, "review_report": _p_review_report, "self_user": _p_self_user, "project_creator": _p_project_creator,
    "own_login_session": _p_own_login_session, "first_owner_link": _p_first_owner_link,
    "first_owner_grant": _p_first_owner_grant, "self_or_link": _p_self_or_link,
    "self_or_login": _p_self_or_login,
}
# Predicates that make a direct write only inside the agent's own project (the scope check follows them).
PROJECT_BOUND = ("alerts_doc", "start_pending", "assigned_task", "review_report")


# ---------------------------------------------------------------- the table

# Project things: an editor writes (D-184/D-190), the project's task-manager writes, an agent proposes (§3.7).
def _proj(scope: str = "project_strict", human: roles.Role = "editor", **kw: Any) -> Perm:
    kw.setdefault("task_manager", "own_project")
    kw.setdefault("agent", "propose")
    return Perm(scope=scope, human=human, **kw)


OWNER = Perm()                                                       # global, owner only: nobody else
# Who may change the sign-in provider (the owner's decision is open): True = only a signed-in human owner on the
# dashboard; False = whoever the matrix counts as owner (Claude chats acting as owner too).
OIDC_CONFIG_HUMAN_ONLY: Final = True

SELF = Perm(human=None, kinds=("user",), kinds_if="self_user", note="a person's own account")
LINK_FACTOR = Perm(human=None, kinds=("user", "setup"), kinds_if="self_or_link",
                   note="a person's own account, or the setup page spending a link for it")
CHALLENGE = Perm(human=None, kinds=("user", "login", "setup"),
                 note="a sign-in ceremony: the action binds its purpose to the actor")
DEPLOY = Perm(task_manager="self_project", runner=True, note="a deploy step (D-106)")
INTERNAL = Perm(human=None, runner=True, note="a runner's own step")
# The metadata list is the daily runner job's; the web process fetches it once, for a first registration (and
# holds that fetch for a retry when it fails for a transient cause).
MDS = Perm(human=None, runner=True, kinds=("web",), note="a runner's step, or the web process's first fetch")
OWNER_RUNNER = Perm(runner=True, note="the owner and a runner: no task-manager, no agent")

MATRIX: dict[str, Perm] = {
    # --- tasks (project of the task; a task with no project is global)
    "task.add": _proj("project"),
    "task.ask": _proj("project"),
    "task.edit": _proj("task"),
    "task.priority": _proj("task"),
    "task.move": _proj("task"),
    "task.cancel": _proj("task"),
    "task.reopen": _proj("task"),
    "task.block": _proj("task", agent="direct_if", agent_if="assigned_task"),
    "task.answer": _proj("task", agent="refuse"),
    "task.start": _proj("task", agent="direct_if", agent_if="start_pending"),
    "task.finishing": _proj("task", agent="direct_if", agent_if="assigned_task"),    # D-394, like task.finish
    "task.finish": _proj("task", agent="direct_if", agent_if="assigned_task"),
    "task.update": _proj("task", agent="direct_if", agent_if="assigned_task"),
    # --- questions (D-196: editors and up answer, viewers read)
    "question.answer": _proj("task", agent="refuse", task_manager="no"),
    "question.decide": _proj("decision_question", agent="refuse", task_manager="no"),   # as decision.confirm
    "question.close": _proj("task"),
    "question.import": DEPLOY,
    # --- projects (creation and rank are global, §0)
    "project.add": Perm(kinds=("user",), kinds_if="project_creator", note="D-732: managers too, by a setting"),
    "project.move": OWNER,
    "project.delete": OWNER,
    "project.manager_launch": OWNER,
    "project.edit": _proj("project_edit", human="manager", agent="refuse", runner=True),
    "project.priority": _proj(),
    # --- stalled sessions and standing rules: global, owner only (D-299)
    "session.decide": OWNER,
    "session.clear": OWNER,
    "rule.add": OWNER,
    "rule.remove": OWNER,
    # --- settings, windows, prompts: owner only (D-149, D-193)
    "setting.set": OWNER,
    "setting.reset": OWNER,
    "window.set": OWNER,
    "goal.set": OWNER,                 # the week full by a set date (D-681): the owner's, like the settings
    "goal.clear": OWNER_RUNNER,        # the runner's when the goal's week is over
    "goal.moved": INTERNAL,
    "setting.import": DEPLOY,
    "automation.set": Perm(task_manager="self_project", tm_if="pause_clear", runner=True,
                           note="D-283: the AFClaude task-manager clears the install-wide pause"),
    "automation.set_project": Perm(scope="project_strict", human="manager", task_manager="own_project",
                                   tm_if="pause_clear", runner=True,
                                   note="D-335: the project's manager pauses and resumes it, owners as always; "
                                        "D-283: its task-manager only clears"),
    "install.stamp": DEPLOY,
    "install.legacy_root": DEPLOY,      # 5d X1: the deploy step that records this install's legacy working root
    "install.claude_config": DEPLOY,    # 5d X2: records what the provisioning of AFClaude's own Claude config dir applied
    "install.setup_step": OWNER,        # 5d X3: one step of the setup done (the CLI and the wizard)
    "install.working_root": OWNER,      # 5d X3: the working root the setup chose (origin setup | restore)
    "install.path_map": OWNER,          # 5d X5: the restore into a new working root maps the database's paths
    "install.setup_setting": OWNER,     # 5d X3b: the Claude plan / time zone of the setup's answers file
    "install.restored": DEPLOY,
    "install.validation": OWNER_RUNNER,   # 5d X6: the post-restore validation's result: the owner's CLI (the cut-over driver); the runner may record part c (nothing does yet)
    "install.moved": DEPLOY,
    "install.unfenced": OWNER,         # D-383: ends a move fence (two installs could drive one Claude login): a human owner only
    "models.forget": Perm(task_manager="self_project",
                          note="D-408: back from an adopted Claude model that fails; the owner and AFClaude's own "
                               "task-manager, never a runner"),
    "masterkey.rotate": OWNER,   # D-154: `afclaude key rotate`, a human owner only (as install.unfenced, D-383)
    "writers.set": Perm(task_manager="self_project",
                        note="K5 part 2b (D-344): the owner and AFClaude's own task-manager set who writes the "
                             "database; no runner sets it, an agent is refused"),
    "start_insert.set": Perm(task_manager="self_project",
                             note="5e: a one-time system line for a session's next start (the cut-over's new paths): "
                                  "the owner and AFClaude's own task-manager, like writers.set; no editor, agent or runner"),
    "start_insert.consume": INTERNAL,   # the keep-alive, once the start carrying it went out
    "masterkey.check": INTERNAL,
    "backup.record": INTERNAL,            # 5c B3: the grants are the actions' own (actions.backup_grant, D-287)
    "backup.prune": INTERNAL,
    "backup.problem_set": INTERNAL,       # D-350: the grant is the action's own (actions.backup_problem_grant)
    "backup.problem_clear": INTERNAL,
    "prompt.set": OWNER,
    "prompt.reset": OWNER,
    "prompt.defaults_sync": DEPLOY,
    "prompt_var.set": _proj(),
    "prompt_var.reset": _proj(),
    "prompt_var.migrate": DEPLOY,
    # --- run requests: work_on_now is a forced run (manager), the rest is global (continue_now, review_now)
    "request.add": Perm(scope="request", human="manager", force=True),
    "sprint.start": INTERNAL,             # sprint mode S1: the runner's request job writes the row (owner's request)
    "sprint.update": INTERNAL,
    "sprint.end": INTERNAL,
    "request.start": INTERNAL,
    "request.finish": INTERNAL,
    "request.wake": INTERNAL,             # A5: the inbox job wakes a task-manager for a proposal (D-194)
    # --- the runner's own bookkeeping
    "driven.set": INTERNAL,
    "driven.launched": INTERNAL,
    "driven.link": INTERNAL,
    "session.cleared": INTERNAL,
    "handoff.consume": INTERNAL,
    "inbox.triage": INTERNAL,
    "inbox.triage_hold": INTERNAL,
    "inbox.hold": INTERNAL,
    "inbox.redeliver": INTERNAL,
    "inbox.defer": INTERNAL,
    "inbox.deliver": INTERNAL,
    "inbox.include": INTERNAL,
    "inbox.fail": INTERNAL,
    "typed.record": INTERNAL,
    "log.prune": INTERNAL,
    "host.renew": Perm(task_manager="self_project", note="the host part's renewal: owners (D-718), our task-manager (D-712)"),
    "host.renew_claim": INTERNAL,
    "runner.prune": INTERNAL,
    "file.prune": INTERNAL,
    # an upload is nobody's project yet (the message that takes it is checked): E+ in some project
    "file.add": Perm(scope="some_project", human="editor"),
    "file.remove": Perm(scope="attachments", human="manager", task_manager="own_project", agent="propose",
                        note="Claude may remove what has served its purpose (D-733)"),
    "file.compress": Perm(note="making room: a person's press (D-733)"),
    # --- hand-offs (§3.7: an agent's own, direct)
    "handoff.write": Perm(scope="handoff", human="editor", task_manager="if", tm_if="own_session",
                          agent="direct_if", agent_if="own_session", agent_miss="refuse"),
    # --- the owner's message box
    "inbox.post": Perm(scope="inbox_post", human="editor", note="who wakes the task-manager is delivery, D-186"),
    "inbox.reply": Perm(scope="inbox_message", human="editor", task_manager="own_project"),
    "inbox.retry": Perm(scope="inbox_message", human="editor"),
    "inbox.dismiss": Perm(scope="inbox_message", human="editor"),
    "colors.share": OWNER,                                          # the colours everyone sees (D-473)
    "user.set_preference": SELF,
    "inbox.put_away": Perm(human=None, kinds=("user",),    # the endpoint checks that they may read it
                           note="for oneself, whoever may read it, viewers too (D-731)"),
    "notice.post": _proj("notice"),
    "notice.dismiss": Perm(scope="notice_dismiss", human="editor", task_manager="own_project",
                           note="out-of-date ones, with a reason (D-564)"),
    "notice.put_away": Perm(scope="notice", human="viewer", note="for oneself, whoever may see it (D-635)"),
    "postbox.put_away": Perm(human=None, kinds=("user",), note="a person's own postbox (D-634)"),
    "notice.post_once": INTERNAL,      # a runner's notice, once per source (D-382)
    "refusal.import": INTERNAL,        # the hook's log of refused permission prompts (D-425)
    "refusal.followed": INTERNAL,
    "refusal.solve": _proj("refusal"),
    "refusal.reopen": _proj("refusal"),
    # --- the task-manager's review of agents' proposals (§3.7; owners, managers and editors from 7a, D-190)
    "run.open": INTERNAL,
    "run.close": INTERNAL,
    "run.deliver": INTERNAL,
    "health.tell": INTERNAL,
    "proposal.alert": INTERNAL,
    "task.forward": _proj("task", agent="refuse"),
    "proposal.review": Perm(scope="proposal", human="editor", task_manager="own_project"),
    # --- docs
    "doc.append": _proj("doc", agent="direct_if", agent_if="alerts_doc", runner=True),
    "doc.set": _proj("doc", agent="direct_if", agent_if="review_report"),   # D-291: the usage review's own report
    "doc.sync": Perm(scope="doc", human="editor", task_manager="own_project", runner=True),
    "docs.mirror": INTERNAL,    # the copy of a project's Markdown files: only the scheduled import writes it
    # --- decisions (editors and managers make project decisions, D-192; the owner confirms changes to its own)
    "decision.add": _proj("decision"),
    "decision.edit": _proj("decision"),
    "decision.delete": _proj("decision"),
    "decision.expire": _proj("decision"),
    "decision.keywords": _proj("decision"),
    "decision.topics": _proj("decision"),
    "decision.link": _proj("decision"),
    "decision.resolve": _proj("decision"),
    "decision.judge": _proj("decision"),
    "decision.ask": _proj("decision"),
    "decision.covered": _proj("decision"),
    "decision.move": _proj("decision_move"),
    "decision.undo": Perm(scope="decision", human="editor"),      # X3: a person's press, who may write there
    "decision.confirm": Perm(scope="decision", human="editor"),   # whoever may write there; for all projects: owners
    # D-706/D-707: agents add proposals (nothing changes by that); approve, reject and undo are the owner's
    "decision.compact_add": Perm(task_manager="if", agent="direct_if", agent_if="tidy_proposal"),
    "decision.compact_close": Perm(task_manager="if", agent="direct_if", agent_if="tidy_proposal"),
    "decision.compact_duplicates": Perm(task_manager="if", agent="direct_if", agent_if="tidy_proposal"),
    # the sentences the owner reads (D-722): only AFClaude's own task-manager rewrites them, never a worker
    "decision.compact_sentences": Perm(task_manager="self_project"),
    "decision.compact_by": Perm(task_manager="self_project"),           # D-726: the same, what replaces a cut
    # D-715: the second reading of a contained proof is the project's task-manager's, never a worker's
    "decision.compact_confirm": Perm(scope="tidy_entry", task_manager="own_project"),
    "decision.compact_decline": Perm(scope="tidy_entry", task_manager="own_project"),
    "decision.compact_approve": Perm(scope="tidy_entry", human="editor"),   # D-735; all projects: owners (D-708)
    "decision.compact_reject": Perm(scope="tidy_entry", human="editor"),
    "decision.compact_undo": Perm(scope="tidy_entry", human="editor"),
    "decision.import": DEPLOY,
    "decision.seed": DEPLOY,
    "decision.activate_own": DEPLOY,
    # --- the usage models (D-291: the usage review writes its numbers directly)
    "user_model.set": Perm(runner=True, agent="direct_if", agent_if="review_writer", agent_miss="refuse"),
    "cost_model.set": Perm(runner=True, agent="direct_if", agent_if="review_writer", agent_miss="refuse"),
    "usage.correct": Perm(task_manager="self_project",
                          note="a recount of rows that counted transcripts twice: the owner and AFClaude's own task-manager"),
    # --- users, grants, machines (A1; managers grant editor and viewer, enforced in the action too)
    "grant.set": Perm(scope="grant", human="manager", kinds=("setup",), kinds_if="first_owner_grant"),
    "grant.remove": Perm(scope="grant", human="manager"),
    "grant.sync_groups": Perm(human=None, kinds=("user",), kinds_if="self_user",
                              note="the OIDC login's own call (6b), for the user logging in"),
    "user.rename": OWNER,
    "user.revoke": OWNER,
    "machine.rename": OWNER,
    "machine.revoke": OWNER,
    "machine.code": OWNER,
    "machine.register": Perm(credential=True, note="no principal: the registration code is the credential"),
    "machine.seen": Perm(credential=True, note="the token check's own write"),
    # --- the dashboard's login flow (6a)
    "auth.session_login": Perm(human=None, kinds=("user",)),
    "auth.session_rotate": Perm(human=None, kinds=("user",)),
    "auth.session_logout": Perm(human=None, kinds=("user",)),
    "auth.session_revoke": Perm(kinds=("user",), kinds_if="own_login_session", note="an owner, or one's own"),
    # the local login (phase 6a S4): a person's factors are their own (the host owner's too); machines, agents,
    # task-managers and runners never
    "user.create_person": Perm(kinds=("setup",), kinds_if="first_owner_link"),
    "user.set_display_tz": SELF,
    "auth.oidc_link": SELF,               # the callback of a `link` flow the person began (dashboard/oidc_login.py)
    "auth.oidc_unlink": SELF,
    "auth.set_password": LINK_FACTOR,
    "auth.rehash_password": SELF,
    "auth.set_totp": LINK_FACTOR,
    "auth.use_totp_step": SELF,
    "auth.set_recovery_codes": LINK_FACTOR,
    "auth.use_recovery_code": SELF,
    "auth.remember_device": SELF,
    "auth.forget_devices": Perm(kinds=("user",), kinds_if="self_user", note="an owner, or one's own"),
    # phase 6b P5: the sign-in provider (narrowed in actions.py by OIDC_CONFIG_HUMAN_ONLY) and its sign-in's steps
    "auth.oidc_configure": OWNER,
    "auth.sso_only_off": Perm(human=None, note="admin sso-only off, on the host"),
    "auth.oidc_begin": Perm(human=None, kinds=("login",)),
    "auth.oidc_claim_flow": Perm(human=None, kinds=("login",)),
    "auth.oidc_identity": Perm(human=None, kinds=("login",)),
    "auth.oidc_refused": Perm(human=None, kinds=("login",)),
    "auth.oidc_backchannel_logout": Perm(human=None, kinds=("login",)),
    "auth.reset_user": OWNER,                   # narrowed in actions.py to an owner signed in on the dashboard (D-439)
    "auth.clear_factors": Perm(human=None, note="admin reset-auth, on the host"),
    "auth.clear_failures": Perm(human=None, note="admin reset-auth, on the host"),
    "auth.record_failure": Perm(human=None, kinds=("login",)),
    "auth.mds_store": MDS,
    "auth.mds_retry": MDS,
    "auth.challenge_begin": CHALLENGE,
    "auth.challenge_claim": CHALLENGE,
    "passkey.register": LINK_FACTOR,
    "passkey.confirm": LINK_FACTOR,
    "passkey.rename": SELF,
    "passkey.remove": SELF,
    "passkey.used": SELF,
    "passkey.disable": Perm(human=None, kinds=("user", "login"), kinds_if="self_or_login"),
    "setup.mint_code": OWNER,
    "setup.claim_code": Perm(human=None, kinds=("setup",)),
}


def mismatch(names: Iterable[str]) -> list[str]:
    """Actions with no entry, entries with no action: deny by default, a test fails on either."""
    have = set(names)
    return sorted(have - set(MATRIX)) + sorted(set(MATRIX) - have)


# ---------------------------------------------------------------- the check

_ORDER = {"viewer": 1, "editor": 2, "manager": 3, "owner": 4}


def _needed(perm: Perm) -> Optional[roles.Role]:
    if perm.human is None:
        return None
    if perm.force and _ORDER[perm.human] < _ORDER["manager"]:
        return "manager"
    return perm.human


def _refuse(reason: str, scope: Scope = ()) -> Verdict:
    return Verdict("refused", reason, scope)


def _all_in(scope: Scope, have: frozenset[int]) -> bool:
    return bool(scope) and all(p is not None and p in have for p in scope)


def _pred(name: Optional[str], conn: sqlite3.Connection, who: Who, params: Params) -> bool:
    return True if name is None else PREDICATES[name](conn, who, params)


def check(conn: sqlite3.Connection, name: str, params: Params, actor: str,
          session: Optional[str] = None) -> Verdict:
    """May `actor` call action `name` with `params`? Reads only. An action with no entry is refused."""
    perm = MATRIX.get(name)
    if perm is None:
        return _refuse(f"{name} has no permission entry (deny by default)")
    who = who_is(conn, actor, session)
    if perm.credential:
        return Verdict("allowed", "no principal: the credential in the request is the check")
    if who.kind == "host":
        return Verdict("allowed", "the host owner")
    try:
        scope = SCOPES[perm.scope](conn, params)
    except Unresolved as e:
        return Verdict("allowed", f"target not found ({e}): the action refuses it itself")
    if who.kind in perm.kinds and who.active and _pred(perm.kinds_if, conn, who, params):
        return Verdict("allowed", f"{who.kind} (login flow)", scope)
    if who.kind == "runner":
        return (Verdict("allowed", "a runner's step", scope) if perm.runner
                else _refuse(f"{name} is not a runner step", scope))
    if who.kind in ("user", "machine"):
        return _human(perm, who, name, scope)
    if who.kind == "task-manager":
        return _task_manager(conn, perm, who, name, params, _afclaude_scope(conn, perm, scope))
    if who.kind == "agent":
        return _agent(conn, perm, who, name, params, _afclaude_scope(conn, perm, scope))
    return _refuse(f"{who.actor} is not a principal with a role", scope)


def _human(perm: Perm, who: Who, name: str, scope: Scope) -> Verdict:
    if not who.active:
        return _refuse(f"{who.actor} is revoked or unknown", scope)
    need = _needed(perm)
    if need is None:
        return _refuse(f"{name} is an internal step: no user role takes it", scope)
    if perm.scope == "some_project":    # any one of them is enough; None: a role everywhere
        role = next((r for pid in (None, *scope) if roles.at_least(r := role_on(who, pid), need)), None)
        return (Verdict("allowed", f"{role} grant", (), role) if role is not None
                else _refuse(f"{name} needs {need} on a project", scope))
    lowest = "owner"
    for pid in scope:
        role = role_on(who, pid)
        here = "owner" if pid is None else need
        if not roles.at_least(role, here):
            what = "global: owner only" if pid is None else f"needs {need}{' (forcing)' if perm.force else ''}"
            return _refuse(f"{name} {what} (this is {role or 'no grant'})", scope)
        if role is not None and _ORDER[role] < _ORDER[lowest]:
            lowest = role
    return Verdict("allowed", f"{lowest} grant", scope, lowest)


def _task_manager(conn: sqlite3.Connection, perm: Perm, who: Who, name: str, params: Params, scope: Scope) -> Verdict:
    mode = perm.task_manager
    if mode == "no":
        return _refuse(f"{name} is not a task-manager's", scope)
    if not _pred(perm.tm_if, conn, who, params):
        return _refuse(f"{name}: a task-manager only does it under {perm.tm_if}", scope)
    if mode == "if":
        return Verdict("allowed", "a task-manager's own", scope)
    if mode == "self_project":
        return (Verdict("allowed", "AFClaude's own task-manager", scope) if who.self_tm
                else _refuse(f"{name} is for AFClaude's own task-manager", scope))
    if _all_in(scope, who.managed):
        return Verdict("allowed", "the task-manager of the project", scope)
    return _refuse(f"{name} is outside the projects this task-manager manages", scope)


def _agent(conn: sqlite3.Connection, perm: Perm, who: Who, name: str, params: Params, scope: Scope) -> Verdict:
    if perm.agent == "refuse":
        return _refuse(f"{name} is not an agent's", scope)
    if perm.agent == "direct_if" and perm.agent_if is not None and _pred(perm.agent_if, conn, who, params):
        if perm.agent_if in PROJECT_BOUND and not _all_in(scope, who.working):
            return _refuse(f"{name}: outside the project this agent works in", scope)
        return Verdict("allowed", f"an agent's direct write ({perm.agent_if})", scope)
    if perm.agent == "direct_if" and perm.agent_miss == "refuse":
        return _refuse(f"{name}: an agent only does it under {perm.agent_if}", scope)
    if _all_in(scope, who.working):
        return Verdict("proposal", "an agent's write in its project: a proposal for the task-manager", scope)
    return _refuse(f"{name}: no project of this agent's to propose to", scope)


# ---------------------------------------------------------------- reads (plan §3.4)

def visible_projects(conn: sqlite3.Connection, actor: str, session: Optional[str] = None) -> Optional[frozenset[int]]:
    """The projects a caller's listings may show: None = all (the host owner, a runner, an owner grant), else the
    set (a user or machine user: any grant; a task-manager: the projects it manages; an agent: the project it
    works in; anything else: none). Viewers see what editors see; the answer action is the write check's."""
    who = who_is(conn, actor, session)
    if who.kind in ("host", "runner"):
        return None
    if who.kind in ("user", "machine"):
        if not who.active:
            return frozenset()
        ids = [int(r[0]) for r in conn.execute("SELECT id FROM projects")]
        return None if roles.is_owner(who.grants) else roles.visible_projects(who.grants, ids)
    if who.kind == "task-manager":
        return who.managed
    if who.kind == "agent":
        return who.working
    return frozenset()
