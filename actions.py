#!/usr/bin/env python3
"""
actions.py: the ONE write path into the AFClaude store (dashboard design §3, §4.4-4.6, §5).

tasks.py (CLI), mcp_server.py and, later, the dashboard call

    actions.perform(conn, "task.answer", {"task_id": 7, "answer": "yes"},
                    actor=<who acts>, via="cli", key=None)

and never write through store.py directly. One call is one action:

  - validation (names and types of the parameters, the values via store.py's
    checks, size limits for the dashboard, the autonomous-writer rule);
  - ONE transaction (BEGIN IMMEDIATE; a savepoint inside a caller's transaction)
    holding the change, its audit_log row and the idempotency key;
  - an optional idempotency key: replaying it returns the stored response without
    acting again (a different request under the same key is a Conflict); keys are
    pruned after 7 days;
  - an optional `version` (what the caller saw): a mismatch raises Conflict with
    the current row (the dashboard's 409). Versions are bumped by DB triggers on
    every UPDATE (store.VERSION_TRIGGERS), whoever writes.

A no-op (nothing changed) writes no audit row. Errors: ValueError (bad input),
store.NotFound (LookupError), store.InvalidTransition (wrong state), Conflict
(an InvalidTransition: stale version / reused key / the session stalled again),
Forbidden (a ValueError: an autonomous session may not do this through MCP).
Database errors take the DB error path (store.retrying, design §7.8, D-171): a transient
one (locked, a short I/O error) is retried with backoff; one that persists is a
store.DBError (SchemaMismatch included), and the failed action is recorded in the fallback
file next to the DB (store.report_db_error: actor, action, payload and its hash, time) so it
can be replayed or dropped; the same request failing again alerts the owner, once per episode.

The autonomous-writer rule (§6.2): AFClaude's own sessions (driven_sessions,
data/own_sessions.txt, the manager session, the manager_session of a managed
project, or a caller that says so, e.g. CLAUDE_GUARD_DISABLE=1 in the MCP server)
may add tasks and projects through MCP like anyone (owner decision Q3: no approval
step), but never decide sessions, change rules, settings, prompts or request runs.

Settings (§7.4, D-146) are typed here (SETTINGS): a key without a row (or reset
to null) is its code default (D-169), so an empty table reproduces today's behaviour.
The runners read them through afclaude_config.setting() (effective_setting); the file
tunables of data/afclaude.json, data/dispatcher.json and the pacing keys of
data/user_model.json are imported once (setting.import, actor runner:import).

Types (mypy --strict, D-209): action parameters arrive as untrusted JSON values
(perform() checks only their names), so the action functions take them as Any and
pass them to the checks that validate them (store._text/_enum/_position/_priority,
the setting checks, _check_version) or use them only as lookup keys.
"""
from __future__ import annotations

import base64
import copy
import difflib
import hashlib
import inspect
import ipaddress
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import unicodedata
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import host  # noqa: E402  (repo_dir: the host path of this checkout)
import colors  # noqa: E402  (the ids and what is a colour, X8)
import store  # noqa: E402
import afclaude_config  # noqa: E402
import schedule  # noqa: E402
import manager_launch  # noqa: E402
import remote_control  # noqa: E402
import names  # noqa: E402  (pure: the tmux names, phase 3b S2)
import prompts  # noqa: E402
import decision_compaction  # noqa: E402  (the rules of tidying the decision store, D-706)
import decision_coverage  # noqa: E402  (pure: the parts of an owner message no entry quotes, D-588)
import decision_near  # noqa: E402  (pure: what a new decision is checked against, D-588)
import decisions  # noqa: E402  (pure: the parser and the entry text, phase 4b)
import owner_words  # noqa: E402  (the owner's stored messages as evidence, phase 4b Q2)
import questions  # noqa: E402  (pure: the question import's parser and checks, phase 4b Q3 W3)
import roles  # noqa: E402  (pure: grants, effective roles, the last owner, credentials, phase 5a A1)
import permissions  # noqa: E402  (the permission matrix and its check, phase 5a A3)
import proposals  # noqa: E402  (pure: a proposal's summary line and vocabulary, phase 5a A4)
import failstop  # noqa: E402  (stdlib only at import: the owner alert + pause for a failing roles diagnostic, D-235)
import week_goal  # noqa: E402  (pure: the week full by a set date, D-681)
import workroot  # noqa: E402  (pure: the working-root rules and the launch plan, phase 5d X1)
import plans  # noqa: E402  (pure: the per-plan defaults, phase 5d X3)
import setupstate  # noqa: E402  (pure: the setup steps and the record meta.setup_state, phase 5d X3)
import pathmap  # noqa: E402  (pure: the restore's old-to-new path map, phase 5d X5)
import pictures as pictures_mod  # noqa: E402  (pure: accepted picture types, limits, metadata, D-428)

# `proposal` (A4): a write applied from an approved proposal; only proposal.review sets it, no caller passes it.
VIAS = ("cli", "mcp", "dashboard", "runner", "proposal")
CALLER_VIAS = VIAS[:-1]
# user:<id>: a person signed in to the dashboard (5a's users.id; phase 6a W5's sessions write as it).
# setup: an anonymous browser spending a one-time setup/reset code (phase 6a W7) -- the one write a
# pre-session makes, before there is a user_id to act as.
# web: the web process itself (permissions.py: only storing the metadata list of security keys).
# machine:<id>, task-manager:<session>, agent:<session>[:<agent id>] (phase 5a A2, identity.py): who an
# AFClaude session or a machine user is; the audit row's session column holds the session behind them.
ACTOR_RE = re.compile(r"^(owner|cli|dispatcher|keepalive|setup|login|web|runner(:[a-z0-9_-]{1,32})?"
                      r"|mcp(:[A-Za-z0-9._-]{1,64})?|user:[1-9][0-9]{0,17}|machine:[1-9][0-9]{0,17}"
                      r"|task-manager:[A-Za-z0-9._-]{1,64}|agent:[A-Za-z0-9._-]{1,64}(:[A-Za-z0-9._-]{1,64})?)\Z")       # \Z, not $: that lets a trailing newline through
KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,128}\Z")
IDEMPOTENCY_TTL = timedelta(days=7)
OWN_LIST = os.environ.get("AFCLAUDE_OWN_LIST") or None   # a side list file (tests); None = the live list, the DB (runner_state.own_sessions)
PROMPTS_DIR = os.path.join(HERE, "prompts")
PROMPT_MAX = 16 * 1024
# §6.3 size limits, for writes from the dashboard (the CLI and MCP keep their old behaviour)
DASHBOARD_LIMITS = {"title": 200, "name": 200, "answer": 8192, "question": 8192, "description": 16384,
                    "note": 2000, "reason": 2000, "summary": 8192, "path": 1024, "match": 1024,
                    "text": 65536}


class Conflict(store.InvalidTransition):
    """Stale version, reused idempotency key, or the target changed since the caller
    looked (HTTP 409). `current` is the current row, when there is one."""
    def __init__(self, msg: str, current: Any = None) -> None:
        super().__init__(msg)
        self.current = current


class Forbidden(ValueError):
    """The actor may not do this (an autonomous session writing rules/decisions via MCP)."""


class RoleRefusal(Forbidden):
    """The permission matrix refused a write (phase 5a A7). `perform` records it after
    the rolled-back transaction: an audit row and, once per actor and action per hour, an alert."""
    def __init__(self, message: str, verdict: "permissions.Verdict") -> None:
        super().__init__(message)
        self.verdict = verdict


class Proposed(Exception):
    """An agent's write was stored as a proposal instead of applied (phase 5a A4): nothing
    was changed. Raised by perform() once its transaction has committed; the entry points (MCP tools, tasks.py)
    show `message` as the call's answer, not as a failure. Not a ValueError: the error handlers don't take it."""
    MARK = "__proposed__"

    def __init__(self, proposal_id: int, project_id: int | None, summary: str) -> None:
        self.proposal_id, self.project_id, self.summary = proposal_id, project_id, summary
        self.notice: int | None = None      # A5: the inbox notice it left for the task-manager (wake the runner)
        self.message = proposals.proposed_message(proposal_id, summary)
        super().__init__(self.message)

    def stored(self) -> dict[str, Any]:
        """What the idempotency table keeps, so a replayed key raises the same Proposed."""
        return {self.MARK: self.proposal_id, "project_id": self.project_id, "summary": self.summary}

    def to_json(self) -> dict[str, Any]:
        return {"proposed": True, "proposal_id": self.proposal_id, "project_id": self.project_id,
                "status": "proposed", "message": self.message}

    @classmethod
    def replay(cls, stored: Any) -> "Proposed | None":
        if isinstance(stored, dict) and cls.MARK in stored:
            return cls(int(stored[cls.MARK]), stored.get("project_id"), str(stored.get("summary", "")))
        return None


class Ctx:
    """Who acts: actor (owner | cli | mcp[:<session>] | dispatcher | keepalive | runner[:<job>] | user:<id> |
    machine:<id> | task-manager:<session> | agent:<session>[:<agent id>]), via (cli | mcp | dashboard | runner),
    the idempotency key, and whether the caller knows it is an autonomous AFClaude session. `actor_session`:
    the Claude session behind the actor (the audit row's `session`): given by the caller or read from the
    actor; `session` is the part the old per-session rules use, through MCP only (as before the A2 actors)."""
    def __init__(self, actor: str, via: str, key: str | None = None, autonomous: bool = False,
                 session: str | None = None) -> None:
        self.actor, self.via, self.key, self.autonomous = actor, via, key, bool(autonomous)
        self.actor_session = session or _actor_session(actor)

    @property
    def session(self) -> str | None:
        return self.actor_session if self.via == "mcp" or self.actor.startswith("mcp:") else None


def _actor_session(actor: str) -> str | None:
    """The session an actor string names (mcp:<s>, task-manager:<s>, agent:<s>[:<id>]); `agent:unknown`
    names none."""
    kind, _, rest = actor.partition(":")
    if kind not in ("mcp", "task-manager", "agent") or not rest:
        return None
    sid = rest.split(":", 1)[0] if kind == "agent" else rest
    return None if kind == "agent" and sid == "unknown" else sid


class Result:
    """What an action returns to perform(): the caller's result plus the audit data.
    before/after are the target's state (rows or small dicts); only the keys that
    changed go into the audit row. changed=False (or before == after) = no-op."""
    NOISE = ("version", "updated_at")

    def __init__(self, result: Any, target_id: object = None, before: Any = None, after: Any = None,
                 changed: bool | None = None) -> None:
        self.result, self.target_id, self.before, self.after = result, target_id, before, after
        self.changed = changed

    def audit_pair(self) -> tuple[Any, Any]:
        b, a = self.before, self.after
        if isinstance(b, dict) and isinstance(a, dict):
            keys = [k for k in dict.fromkeys(list(b) + list(a)) if k not in self.NOISE and b.get(k) != a.get(k)]
            return {k: b.get(k) for k in keys}, {k: a.get(k) for k in keys}
        return b, a

    def is_noop(self) -> bool:
        if self.changed is not None:
            return not self.changed
        b, a = self.audit_pair()
        return bool(b == a)


def proposed_exit(main: Callable[[], int]) -> int:
    """The entry-point wrapper of the CLIs an agent can write through (tasks.py has its own): an agent's write that
    was stored as a proposal (`Proposed`, nothing changed) is the call's answer, exit 0, not a traceback."""
    try:
        return main()
    except Proposed as e:
        print(e.message)
        return 0


ActionFn = Callable[..., Result]          # fn(conn, ctx, **params) -> Result
_A = TypeVar("_A", bound=ActionFn)
_T = TypeVar("_T")


class Spec:
    def __init__(self, name: str, fn: ActionFn, target_type: str) -> None:
        self.name, self.fn, self.target_type = name, fn, target_type
        sig = inspect.signature(fn)
        ps = list(sig.parameters.values())[2:]                      # after (conn, ctx)
        self.params = {p.name for p in ps if p.kind is p.POSITIONAL_OR_KEYWORD}
        self.required = {p.name for p in ps if p.kind is p.POSITIONAL_OR_KEYWORD and p.default is p.empty}
        self.extra = next((p.name for p in ps if p.kind is p.VAR_KEYWORD), None)
        self.extra_names: tuple[str, ...] = ()
        self.secret: tuple[str, ...] = ()


ACTIONS: dict[str, Spec] = {}


def action(name: str, target_type: str,
           extra: Optional[Iterable[str]] = None, secret: Iterable[str] = ()) -> Callable[[_A], _A]:
    """Register fn(conn, ctx, **params) -> Result as action `name`. extra: the names
    a **fields parameter accepts. secret: params never written to the DB-error record (hashes, sealed values)."""
    def deco(fn: _A) -> _A:
        spec = Spec(name, fn, target_type)
        spec.extra_names = tuple(extra or ())
        spec.secret = tuple(secret)
        ACTIONS[name] = spec
        return fn
    return deco


# ---------------------------------------------------------------- the write path

def perform(conn: sqlite3.Connection, name: str, params: Mapping[str, Any] | None = None, *, actor: str,
            via: str, key: str | None = None, autonomous: bool = False, session: str | None = None) -> Any:
    """Run action `name` with `params` (a dict) as one transaction; see the module doc. `session`: the Claude
    session behind a machine / task-manager / agent actor, recorded in the audit row (identity.py).
    -> the action's result (a JSON-compatible value; a replayed key returns the stored one)."""
    spec = ACTIONS.get(name)
    if spec is None:
        raise ValueError(f"unknown action {name!r}")
    if via not in CALLER_VIAS:
        raise ValueError(f"via must be one of {'|'.join(CALLER_VIAS)}, got {via!r}")
    if not isinstance(actor, str) or not ACTOR_RE.match(actor):
        raise ValueError(f"bad actor {actor!r}")
    if key is not None and (not isinstance(key, str) or not KEY_RE.match(key)):
        raise ValueError("idempotency key must be 8-128 characters of [A-Za-z0-9_.:-]")
    params = dict(params or {})
    _check_params(spec, params)
    if via == "dashboard":
        _check_limits(params)
    ctx = Ctx(actor, via, key, autonomous, session)
    request_sha = hashlib.sha256(json.dumps({"action": name, "params": params}, sort_keys=True,
                                            ensure_ascii=False, default=str).encode()).hexdigest()
    req: Mapping[str, Any] = params
    try:   # the DB error path (§7.8): transient errors retried, persistent ones escalated
        return store.retrying(lambda: _perform(conn, spec, name, req, ctx, request_sha), conn)
    except store.DBError as e:
        if e.escalation is None:
            record = {k: "(secret)" if k in spec.secret and v is not None else v
                      for k, v in pictures_mod.redact(req).items()}
            store.report_db_error(e, actor=actor, action=name, params=record, payload_sha=request_sha,
                                  db_path=_db_path(conn))
        raise


def _db_path(conn: sqlite3.Connection) -> str | None:
    try:
        return store._db_file(conn)
    except sqlite3.Error:
        return None


def _perform(conn: sqlite3.Connection, spec: Spec, name: str, params: Mapping[str, Any], ctx: Ctx,
             request_sha: str) -> Any:
    """One try of perform(): the action, its audit row and idempotency key in one transaction. A refusal (the
    matrix's, or the action's own check) is recorded once that transaction has rolled back."""
    try:
        res = _perform_tx(conn, spec, name, params, ctx, request_sha)
    except RoleRefusal as e:
        _refusal_after(conn, ctx, spec, name, params, e.verdict.reason, e.verdict.projects, e)
        raise
    except Forbidden as e:
        _refusal_after(conn, ctx, spec, name, params, str(e), (), e)   # an action's own check (L2)
        raise
    if isinstance(res, Proposed):
        if res.notice is not None:
            import runner     # A5: the inbox job delivers the notice (or wakes the task-manager) at once
            runner.wake()     # never blocks or raises; the job's own tick is the backstop
        raise res
    return res


def _perform_tx(conn: sqlite3.Connection, spec: Spec, name: str, params: Mapping[str, Any], ctx: Ctx,
                request_sha: str) -> Any:
    actor, via, key = ctx.actor, ctx.via, ctx.key
    with store.transaction(conn, store.DECISION_TABLES if spec.target_type == "decision" else ()):
        if key is not None:
            hit = store.get_idempotency(conn, key)
            if hit is not None:
                if (hit["action"], hit["actor"], hit["request_sha256"]) != (name, actor, request_sha):
                    raise Conflict(f"idempotency key {key!r} was already used for a different request "
                                   f"({hit['action']} by {hit['actor']})")
                stored = json.loads(hit["response"]) if hit["response"] is not None else None
                return Proposed.replay(stored) or stored
        try:
            verdict = permissions.check(conn, name, params, actor, ctx.actor_session)
        except (sqlite3.Error, store.DBError):
            raise                     # the DB error path (retry / escalate), not a verdict
        except Exception as e:        # noqa: BLE001 - a crashing check is a refusal with its reason, never silent
            verdict = permissions.Verdict("refused", f"the permission check itself failed ({type(e).__name__}: {e})")
        if verdict.outcome == "refused":
            raise RoleRefusal(f"{name} refused for {actor}: {verdict.reason}", verdict)
        if verdict.outcome != "allowed":
            if params.get("pictures"):         # fail fast (D-235): a proposal would not keep them
                raise RoleRefusal(f"{name} refused for {actor}: a proposal can't carry pictures; give the "
                                  "files to the task-manager", verdict)
            # An agent's write in its project: stored for the task-manager, nothing applied (D-182, D-188).
            # Proposals need no one to be up: the row waits (nothing is applied by timeout, §3.7).
            prop = _capture_proposal(conn, ctx, name, params, verdict)
            done = Proposed(prop["id"], prop["project_id"], prop["summary"])
            notice = _proposal_notice(conn, ctx, prop)      # A5: a separate session's proposal (§3.8)
            done.notice = None if notice is None else int(notice["id"])
            if key is not None:
                store.prune_idempotency(conn, store._utcnow() - IDEMPOTENCY_TTL)
                store.put_idempotency(conn, key, actor, name, request_sha, done.stored())
            return done
        res = spec.fn(conn, ctx, **params)
        if not res.is_noop():
            before, after = res.audit_pair()
            store.add_audit(conn, actor, via, name, spec.target_type, res.target_id, before, after, key,
                            session=ctx.actor_session)
        if key is not None:
            store.prune_idempotency(conn, store._utcnow() - IDEMPOTENCY_TTL)
            store.put_idempotency(conn, key, actor, name, request_sha, res.result)
        return res.result


# ---------------------------------------------------------------- proposals (phase 5a A4)

def _capture_proposal(conn: sqlite3.Connection, ctx: Ctx, name: str, params: Mapping[str, Any],
                      verdict: permissions.Verdict) -> store.Row:
    """Store an agent's write as a proposal (inside perform's transaction), linked to the agent's open run, if
    any."""
    pid = next((p for p in verdict.projects if p is not None), None)
    sid = ctx.actor_session
    agent_id = ctx.actor.split(":", 2)[2] if ctx.actor.startswith("agent:") and ctx.actor.count(":") == 2 else None
    return store.add_proposal(conn, pid, store.open_run(conn, sid, agent_id), ctx.actor, name, dict(params),
                              proposals.version_seen(params), proposals.summarize(name, params))


def _proposal_notice(conn: sqlite3.Connection, ctx: Ctx, prop: store.Row) -> store.Row | None:
    """Phase 5a A5 (§3.8, D-188/D-194): a proposal from a separate session (a driven agent session or one of its
    subagents) leaves a short notice for the project's task-manager in the inbox, in the proposal's own
    transaction (no audit row: like the proposal row, the notice is part of the capture). The runner's inbox
    job delivers it at the task-manager's next idle point, or, when no run of it is going, wakes it with a
    `proposal_review` request (inbox_worker.proposal_wake). Never for a subagent of the task-manager itself (A0's hooks bring that run's summary into its context).
    None: no notice (that subagent case, a proposal without a project, or a project whose task-manager session
    does not exist yet: it starts the driven sessions, so none can propose before it; the proposal_alert tick
    still reminds the owner)."""
    if prop["project_id"] is None:
        return None
    tm = store._project_row(conn, prop["project_id"])["manager_session"]
    if not tm:
        return None
    if ctx.actor_session is not None and tm in store.session_family(conn, ctx.actor_session):
        return None
    return store.add_proposal_notice(conn, tm, proposals.inbox_notice_text(prop), ctx.actor)


@action("proposal.review", "proposal")
def proposal_review(conn: sqlite3.Connection, ctx: Ctx, proposal_id: Any, decision: Any, note: Any = None,
                    payload: Any = None) -> Result:
    """The task-manager's decision on an agent's proposal (§3.7, D-182, D-188). approve: the write is applied as
    the reviewer (via `proposal`, the audit row's origin names the proposal and the agent); edit: the same with
    `payload` (a dict of fields) laid over the proposed params, e.g. the current `version`; reject (a note
    says why); postpone: it stays open for the next continue prompt. A stale `version` is the action's usual
    Conflict (nothing changes: edit onto the current state or reject); a proposal already decided is a
    Conflict too. The write is checked against the reviewer's rights as any write is, and its failure
    leaves the proposal as it was."""
    if ctx.actor.startswith("agent:"):
        raise Forbidden("an agent doesn't review proposals (its own included): the project's task-manager decides")
    if decision not in proposals.REVIEW_DECISIONS:
        raise ValueError(f"decision must be one of {'|'.join(proposals.REVIEW_DECISIONS)}, got {decision!r}")
    if isinstance(proposal_id, bool) or not isinstance(proposal_id, int):
        raise ValueError(f"proposal_id must be an integer, got {proposal_id!r}")
    if note is not None and not isinstance(note, str):
        raise ValueError("note must be text")
    row = store.get_proposal(conn, proposal_id)
    if row is None:
        raise store.NotFound(f"no proposal P-{proposal_id}")
    if row["status"] not in store.PROPOSAL_OPEN:
        raise Conflict(f"P-{proposal_id} is already {row['status']}"
                       + (" (applied in the shadow week)" if row["shadow"] else ""), current=row)
    if decision in ("approve", "reject", "postpone") and payload is not None:
        raise ValueError("payload is for `edit` only")
    if decision == "edit" and (not isinstance(payload, dict) or not payload):
        raise ValueError("edit needs a payload: the fields to change, as an object")
    if decision == "reject" and not (note or "").strip():
        raise ValueError("reject needs a note: the agent's task-manager says why")
    before = {"status": row["status"], "payload": row["payload"], "note": row["note"]}
    if decision in ("reject", "postpone"):
        new = store.decide_proposal(conn, proposal_id, "rejected" if decision == "reject" else "postponed",
                                    ctx.actor, note)
        return Result({"proposal_id": proposal_id, "status": new["status"], "applied": None}, proposal_id, before,
                      {"status": new["status"], "payload": new["payload"], "note": new["note"]})
    params = dict(row["payload"])
    if decision == "edit":
        params.update(payload)
    try:
        applied = _apply_proposed(conn, ctx, row, params)
    except decisions.Unjudged as e:
        raise ValueError(f"P-{proposal_id} was not applied. Give what is asked for with `edit` and a payload "
                         f"(judged, none_touch + shown).\n{e}") from e
    new = store.decide_proposal(conn, proposal_id, "edited" if decision == "edit" else "approved", ctx.actor, note,
                                params if decision == "edit" else None)
    return Result({"proposal_id": proposal_id, "status": new["status"], "applied": applied}, proposal_id, before,
                  {"status": new["status"], "payload": new["payload"], "note": new["note"]})


# ---- agent runs and the proposal alert (phase 5a A4 part 2, §3.8)

def _close_run(conn: sqlite3.Connection, run_id: int, reason: str) -> store.Row:
    """Close a run and store its summary: every audit row the agent wrote during it (direct writes too, D-182) and
    its proposals (proposals.summary). A driven session's actor is agent:<session>, a subagent's
    agent:<session>:<agent_id>, over the session's /clear chain."""
    run = store.get_agent_run(conn, run_id)
    assert run is not None
    until = store.now_iso()
    fam = store.session_family(conn, run["session_id"])
    actors = [f"agent:{sid}:{run['agent_id']}" if run["agent_id"] else f"agent:{sid}" for sid in fam]
    props = store.run_proposals(conn, run_id)
    # a separate session's proposals already reached the task-manager as inbox notices (A5 part 2): the summary
    # names them by id only, its direct writes stay in it (D-243)
    noticed = store.proposal_notices(conn, [int(p["id"]) for p in props])
    summary = proposals.summary(dict(run, ended_at=until, end_reason=reason),
                                store.audit_of_actors(conn, actors, run["started_at"], until), props, noticed)
    # a run with nothing to report (a subagent's or a driven session's own) is delivered at close (A5): no hook or
    # notice has anything to say about it; the rest reaches the task-manager through the hook or the run notice
    return store.end_agent_run(conn, run_id, reason, summary, until,
                               delivered=proposals.nothing_to_deliver(summary))


@action("run.open", "agent_run")
def run_open(conn: sqlite3.Connection, ctx: Ctx, session: Any, agent_id: Any = None, kind: Any = "subagent",
             project: Any = None, task_id: Any = None) -> Result:
    """Open the run of a subagent (SubagentStart: `session` is its parent's, `agent_id` its own) or of a driven
    session. The project is the session's own unless given. An open run of the same agent is returned as it is
    (a repeated hook). The runner and the hook CLI's step (tasks.py run hook), not for MCP callers."""
    _runner_only(ctx, "run.open")
    sid = store._session_id(session)
    aid = store._text(agent_id, "agent_id")
    existing = store.open_run(conn, sid, aid)
    if existing is not None:
        run = store.get_agent_run(conn, existing)
        return Result(run, existing, run, run, changed=False)
    pid = int(store._project_row(conn, project)["id"]) if project is not None else store.run_project(conn, sid)
    if pid is None:
        raise ValueError(f"{sid} is neither a task-manager nor a driven session of a project: no run to open")
    run = store.start_agent_run(conn, pid, sid, aid, store._enum(kind, ("subagent", "session"), "kind"),
                                None if task_id is None else int(_task(conn, task_id)["id"]))
    return Result(run, run["id"], None, {k: run[k] for k in ("project_id", "session_id", "agent_id", "kind")})


@action("run.close", "agent_run")
def run_close(conn: sqlite3.Connection, ctx: Ctx, session: Any, agent_id: Any = None, reason: Any = "stopped") -> Result:
    """Close the open run of that agent with its summary (SubagentStop). No open run (a stop with no start: the
    hook tolerates it) is a no-op that returns None. Not for MCP callers."""
    _runner_only(ctx, "run.close")
    sid = store._session_id(session)
    run_id = store.open_run(conn, sid, store._text(agent_id, "agent_id"))
    if run_id is None:
        return Result(None, None, None, None, changed=False)
    after = _close_run(conn, run_id, store._text(reason, "reason", required=True) or "stopped")
    return Result(after, run_id, {"ended_at": None, "end_reason": None},
                  {"ended_at": after["ended_at"], "end_reason": after["end_reason"],
                   "writes": after["summary"]["write_count"], "pending": len(after["summary"]["pending"])})


@action("run.deliver", "agent_run")
def run_deliver(conn: sqlite3.Connection, ctx: Ctx, ids: Any) -> Result:
    """The summaries of these closed runs reached their task-manager (delivery.py: the PostToolUse hook, the
    notice on a result, the UserPromptSubmit hook): mark them so each is delivered once. -> the ids this call
    marked (a run another path delivered first is left out and says nothing). Not for MCP callers."""
    _runner_only(ctx, "run.deliver")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ValueError("ids must be a non-empty list of run ids")
    claimed = store.mark_runs_delivered(conn, ids)
    if not claimed:
        return Result({"delivered": []}, None, None, None, changed=False)
    return Result({"delivered": claimed}, claimed[0], {"delivered": []}, {"delivered": claimed})


@action("health.tell", "health_check")
def health_tell(conn: sqlite3.Connection, ctx: Ctx, changes: Any) -> Result:
    """Changes of the health page reach the task-manager (health_notice.py, D-717): mark them so each is told once.
    changes: [name, mark read before or null, new mark or null]. -> {"told": the names this call marked}. Not for
    MCP callers."""
    _runner_only(ctx, "health.tell")
    if not isinstance(changes, list) or not changes or not all(
            isinstance(c, list) and len(c) == 3 and isinstance(c[0], str)
            and all(v is None or isinstance(v, str) for v in c[1:]) and c[1:] != [None, None] for c in changes):
        raise ValueError("changes must be a non-empty list of [name, old mark, new mark]")
    told = store.claim_health_told(conn, [(c[0], c[1], c[2]) for c in changes])
    if not told:
        return Result({"told": []}, None, None, None, changed=False)
    return Result({"told": told}, told[0], {"told": []}, {"told": told})


@action("proposal.alert", "proposal")
def proposal_alert(conn: sqlite3.Connection, ctx: Ctx, ids: Any) -> Result:
    """The proposal_alert tick told the owner these open proposals waited too long: mark them so the alert
    is sent once, not at every tick. A runner's step."""
    _runner_only(ctx, "proposal.alert")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ValueError("ids must be a non-empty list of proposal ids")
    store.mark_proposals_alerted(conn, ids)
    return Result({"alerted": ids}, None, {"alerted": []}, {"alerted": ids})


def overdue_proposal_alert(conn: sqlite3.Connection, now: datetime) -> tuple[str, str, list[int]] | None:
    """What the proposal_alert tick has to say now: (subject, body, proposal ids) for the open proposals older
    than the setting proposal_alert_hours that were not alerted yet, else None."""
    hours = float(get_setting(conn, "proposal_alert_hours"))
    rows = store.overdue_proposals(conn, store.iso_ms(now - timedelta(hours=hours)))
    if not rows:
        return None
    subject, body = proposals.alert_text(rows, hours)
    return subject, body, [int(r["id"]) for r in rows]


def _apply_proposed(conn: sqlite3.Connection, ctx: Ctx, row: Mapping[str, Any], params: dict[str, Any]) -> Any:
    """Run a proposal's action as the reviewer with via `proposal` and an audit origin (inside the review's
    transaction: any failure, a stale version included, rolls the whole review back). The reviewer's rights are
    checked by the matrix, as its direct write would be. Every audit row the action writes carries the origin, secondary ones included."""
    name = str(row["action"])
    spec = ACTIONS.get(name)
    if spec is None:
        raise ValueError(f"P-{row['id']}: the action {name!r} no longer exists")
    if name == "proposal.review":
        raise ValueError(f"P-{row['id']}: a proposal can't apply a review")
    _check_params(spec, params)
    v = permissions.check(conn, name, params, ctx.actor, ctx.actor_session)
    if v.outcome != "allowed":
        raise Forbidden(f"P-{row['id']}: {name} refused for {ctx.actor} as the reviewer: {v.reason}")
    inner = Ctx(ctx.actor, "proposal", None, ctx.autonomous, ctx.actor_session)
    origin = {"proposal": row["id"], "agent": row["actor"]}
    with store.applying_proposal(origin):      # the action's own secondary audit rows name the proposal too
        res = spec.fn(conn, inner, **params)
        if not res.is_noop():
            before, after = res.audit_pair()
            store.add_audit(conn, ctx.actor, "proposal", name, spec.target_type, res.target_id, before, after, None,
                            session=ctx.actor_session)
    return res.result


# ---------------------------------------------------------------- roles (phase 5a A3, A7)

roles_log = logging.getLogger("afclaude.roles")
_roles_logged: dict[str, str] = {}      # a failure's subject -> the hour it was last reported
ROLES_COMPONENT = "roles"  # failstop's component for the roles failures (actor runner:roles)


class RolesFailure(ValueError):
    """The roles machinery can't do its job: a refusal that could not be audited or alerted, a read filter that
    crashed (D-235: abort and tell the owner, no degraded fallback). `subject` is
    stable (failstop's dedupe key), `detail` the specifics, `note` what became of the call itself."""
    def __init__(self, subject: str, detail: str, note: str = "") -> None:
        super().__init__(f"{subject}: {detail}" + (f" ({note})" if note else ""))
        self.subject, self.detail, self.note = subject, detail, note
        self.reported = False


def _hour_gate(subject: str) -> bool:
    """True the first time per subject and hour in this process."""
    hour = store.now_iso()[:13]
    if _roles_logged.get(subject) == hour:
        return False
    _roles_logged[subject] = hour
    return True


def roles_report(err: RolesFailure) -> None:
    """Tell the owner (failstop.fail: error log line, automation pause, alert; failstop itself alerts once per
    pause and subject) at most once per cause and hour in this process, so a looping caller doesn't hit the
    pause check on every call. Run outside any transaction: the pause is written on its own connection."""
    if err.reported:
        return
    err.reported = True
    if not _hour_gate(err.subject):
        return
    failstop.fail(ROLES_COMPONENT, err.subject, err.detail + (f"\n{err.note}" if err.note else ""),
                  log=lambda line: roles_log.error("%s", line))


def require_allowed(conn: sqlite3.Connection, name: str, params: Mapping[str, Any], actor: str) -> None:
    """Refuse before anything changes when perform would refuse `actor` the action `name`: for a caller that changes
    something else first (move.py's fence) and must not be refused afterwards. The permission matrix decides
    (RoleRefusal). Reads only; it does not run the action and writes no refusal row (the caller's refusal is its
    own error)."""
    if name not in ACTIONS:
        raise ValueError(f"unknown action {name!r}")
    verdict = permissions.check(conn, name, dict(params), actor, None)
    if verdict.outcome != "allowed":
        raise RoleRefusal(f"{name} refused for {actor}: {verdict.reason}", verdict)


REFUSAL_ALERT_EVERY = timedelta(hours=1)       # one refusal alert per actor kind, action and project in this time
REFUSAL_AUDIT_ONLY = ("user", "machine", "host")      # a person's refusal: the audit row, no alert to the owner
_TARGET_KEYS = ("task_id", "decision", "proposal_id", "message_id", "rule_id", "request_id", "notice_id", "user_id",
                "project", "session_id", "key", "name", "id")
NO_TARGET = "n/a"                                     # the audit row's target when the params name none


def _refusal_target(spec: Spec, params: Mapping[str, Any]) -> str:
    """The target a refused write named (its row id or name), for the audit row; NO_TARGET when the params name none."""
    for k in ((f"{spec.target_type}_id", spec.target_type) if spec.target_type else ()) + _TARGET_KEYS:
        v = params.get(k)
        if isinstance(v, (int, str)) and not isinstance(v, bool) and str(v):
            return str(v)[:80]
    return NO_TARGET


def _refusal_key(ctx: Ctx, kind: str, name: str, projects: Sequence[int | None]) -> str:
    """The alert's dedupe key: actor kind, action and project; where no project is known, the session behind an
    agent or task-manager (a task-manager's workers share it: not one alert per subagent id, M1)."""
    pid = next((p for p in projects if p is not None), None)
    sid = ctx.actor_session or roles.parse_actor(ctx.actor).session
    where = f"project:{pid}" if pid is not None else f"session:{sid}" if sid and kind in ("agent", "task-manager") else "-"
    return f"{kind}|{name}|{where}"


def _refusal_after(conn: sqlite3.Connection, ctx: Ctx, spec: Spec, name: str, params: Mapping[str, Any], reason: str,
                   projects: Sequence[int | None], refusal: Forbidden) -> None:
    """A refused write (the matrix's verdict, or the action's own check) leaves an audit row
    (`action`=<name>, `after`={"refused": reason, "key": ...}) written in its own transaction (the write's was
    rolled back) and, for an agent, task-manager or runner, an entry in the alerts doc (no push: the refused call
    is not held up; the run summary lists REFUSED). One alert per key (_refusal_key) and hour, read from the audit
    log so it holds across processes (plan §3.4: a looping session can't flood the alerts doc); a person's
    refusal (user, machine, host owner) gets the audit row only. A failure here (audit write, alert) is an error
    the owner sees (D-235): RolesFailure, saying the write itself was refused, chained to the refusal."""
    kind = roles.parse_actor(ctx.actor).kind
    key = _refusal_key(ctx, kind, name, projects)
    since = store.iso_ms(store._utcnow() - REFUSAL_ALERT_EVERY)
    try:
        def record() -> bool:
            with store.transaction(conn):
                fresh = not store.refusal_audited_since(conn, key, since)
                store.add_audit(conn, ctx.actor, ctx.via, name, spec.target_type, _refusal_target(spec, params), None,
                                {"refused": reason, "key": key}, session=ctx.actor_session)
            return fresh
        fresh = store.retrying(record, conn)
    except Exception as e:   # noqa: BLE001 - re-raised as RolesFailure: the caller gets an error, the owner an alert
        failure = RolesFailure("a refusal could not be audited", f"{name} by {ctx.actor}: {type(e).__name__}: {e}",
                               "the write itself was refused")
        roles_report(failure)
        raise failure from refusal
    if not fresh or kind in REFUSAL_AUDIT_ONLY:
        return
    try:
        import notify as notify_mod
        notify_mod.notify(
            f"role refusal: {name} for {kind}",
            f"{ctx.actor} (via {ctx.via}) was refused {name}: {reason}. Audited as a `{name}` row with "
            "after.refused; further refusals of the same kind of caller for this action and project stay quiet for "
            "an hour.", do_push=False)
    except Exception as e:   # noqa: BLE001 - re-raised as RolesFailure
        failure = RolesFailure("a refusal alert could not be sent", f"{name} by {ctx.actor}: {type(e).__name__}: {e}",
                               "the write itself was refused and audited")
        roles_report(failure)
        raise failure from refusal


def read_filter(conn: sqlite3.Connection, actor: str, session: str | None, what: str, rows: Iterable[_T],
                project_of: Callable[[_T], int | None], *, public_global: bool = False) -> list[_T]:
    """A listing narrowed to what the caller may see (plan §3.4: a machine user sees its projects only, an agent
    its project, a viewer reads questions). `project_of(row)`: the row's project, None = global (owner only, or
    public with public_global: install-wide decisions). A filter that fails raises RolesFailure and alerts the
    owner (D-235): the listing is not returned unfiltered; database errors take the DB error path."""
    rows = list(rows)
    try:
        visible = permissions.visible_projects(conn, actor, session)
        if visible is None:
            return rows
        return [r for r in rows
                if (public_global and project_of(r) is None) or project_of(r) in visible]
    except (sqlite3.Error, store.DBError):
        raise
    except Exception as e:   # noqa: BLE001 - re-raised as RolesFailure (D-235)
        failure = RolesFailure("the read filter failed", f"{what} by {actor}: {type(e).__name__}: {e}",
                               "the listing was not returned")
        roles_report(failure)
        raise failure from e


def _check_params(spec: Spec, params: Mapping[str, Any]) -> None:
    unknown = set(params) - spec.params - (set(spec.extra_names) if spec.extra else set())
    if unknown:
        raise ValueError(f"{spec.name}: unknown parameter(s) {sorted(unknown)}")
    missing = spec.required - set(params)
    if missing:
        raise ValueError(f"{spec.name}: missing parameter(s) {sorted(missing)}")


def _check_limits(params: Mapping[str, Any]) -> None:
    for k, v in params.items():
        if isinstance(v, dict):
            _check_limits(v)
        elif isinstance(v, str) and k in DASHBOARD_LIMITS and len(v) > DASHBOARD_LIMITS[k]:
            raise ValueError(f"{k} is too long ({len(v)} > {DASHBOARD_LIMITS[k]} characters)")


def _check_version(row: Mapping[str, Any] | None, version: object, what: str) -> None:
    """row: the current state (None = never saved: version 0)."""
    if version is None:
        return
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError(f"version must be an integer, got {version!r}")
    have = row.get("version", 0) if row is not None else 0
    if have != version:
        raise Conflict(f"{what} changed since it was read (version {have}, not {version}); reload and retry",
                       current=row)


# ---------------------------------------------------------------- autonomous writers

def _own_list() -> set[str]:
    """The own-session list: the DB (driven_sessions kind 'own', D-161) for the live
    data/own_sessions.txt, else that side file."""
    import runner_state
    return runner_state.own_sessions(OWN_LIST)


def autonomous_sessions(conn: sqlite3.Connection) -> set[str]:
    """Session ids AFClaude drives: driven_sessions (incl. the own sessions) and every
    project's task-manager (the registry, projects.manager_session; phase 3b S3: no machine setting). A 'stall'
    row is the owner's own session AFClaude only continued (phase 3b): its id stays the owner's
    (a continue AFClaude launches runs with CLAUDE_GUARD_DISABLE=1, so that one is autonomous anyway)."""
    ids = {r[0] for r in conn.execute("SELECT session_id FROM driven_sessions WHERE kind<>'stall'")}
    ids |= {r[0] for r in conn.execute("SELECT manager_session FROM projects WHERE manager_session IS NOT NULL")}
    ids |= _own_list()
    return ids


def decision_autonomous(conn: sqlite3.Connection, ctx: Ctx) -> bool:
    """Is this an autonomous AFClaude session writing? The caller says so (ctx.autonomous, set from
    CLAUDE_GUARD_DISABLE=1, which every session AFClaude launches carries, or from a session id the registry
    knows), or an MCP call comes from a session the registry knows. Used by the actions' own safeguards, which the
    role matrix does not replace: a task-manager working through Bash must not confirm its own proposal or change
    an owner's entry (D-104, D-285), nor hand out roles or machine credentials."""
    if ctx.autonomous:
        return True
    return ctx.via == "mcp" and ctx.session is not None and ctx.session in autonomous_sessions(conn)


# ---------------------------------------------------------------- tasks

def _task(conn: sqlite3.Connection, task_id: Any) -> store.Row:
    return store._task_row(conn, store._position(task_id, "task id"))


def _task_change(conn: sqlite3.Connection, task_id: Any, version: Any, fn: Callable[[], store.Row]) -> Result:
    before = _task(conn, task_id)
    _check_version(before, version, f"task #{task_id}")
    after = fn()
    return Result(after, task_id, before, after)


@action("task.add", "task")
def task_add(conn: sqlite3.Connection, ctx: Ctx, title: Any, description: Any = None, project: Any = None,
             priority: Any = store.DEFAULT_PRIORITY, kind: Any = "task", created_by_session: Any = None) -> Result:
    def write() -> Result:
        t = store.add_task(conn, title, description, project, priority, kind, created_by_session)
        return Result(t, t["id"], None, t)
    return _filling_new_projects(conn, ctx, write)


@action("task.ask", "task")
def task_ask(conn: sqlite3.Connection, ctx: Ctx, question: Any, project: Any = None, created_by_session: Any = None,
             title: Any = None, options: Any = None, pictures: Any = None) -> Result:
    """A manager question: a task of kind 'question', born blocked (§4.6). options: short answer choices
    (a list of strings, optional; the owner may always type an answer of their own). pictures: see pictures.py."""
    checked = pictures_mod.prepare(pictures)
    def write() -> Result:
        t = store.ask_question(conn, question, project, created_by_session or ctx.session, title, options)
        if checked:
            t = {**t, "pictures": store.add_pictures(conn, checked, ctx.actor, task_id=t["id"])}
        return Result(t, t["id"], None, t)
    return _filling_new_projects(conn, ctx, write)


@action("task.edit", "task", extra=store.TASK_EDITABLE)
def task_edit(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, version: Any = None, **fields: Any) -> Result:
    """title / description / project (None = no project) / priority / kind / estimated_sessions / agreed."""
    return _filling_new_projects(
        conn, ctx, lambda: _task_change(conn, task_id, version, lambda: store.update_task(conn, task_id, **fields)))


@action("task.priority", "task")
def task_priority(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, priority: Any, version: Any = None) -> Result:
    return _task_change(conn, task_id, version, lambda: store.set_stage_priority(conn, task_id, priority))


@action("task.move", "task")
def task_move(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, stage: Any, version: Any = None) -> Result:
    return _task_change(conn, task_id, version, lambda: store.move_stage(conn, task_id, stage))


@action("task.block", "task")
def task_block(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, question: Any, version: Any = None) -> Result:
    """An agent's block is held back from the human inbox until its task-manager forwards it (task.forward,
    §3.7)."""
    by = ctx.actor if ctx.actor.startswith("agent:") else None
    return _task_change(conn, task_id, version, lambda: store.block_task(conn, task_id, question, by))


@action("task.forward", "task")
def task_forward(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, version: Any = None) -> Result:
    """The task-manager passes the question of a task an agent blocked on to the human inbox (sets
    forwarded_at); before that the task is blocked but not in pending_user_input. Not for an agent."""
    return _task_change(conn, task_id, version, lambda: store.forward_task(conn, task_id))


@action("task.answer", "task")
def task_answer(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, answer: Any, version: Any = None) -> Result:
    """blocked -> pending. From the dashboard, the same answer again right after it was given is a no-op
    success (a double submit), not an error. A question (kind question, plain or about a decision entry) is
    refused: only the owner answers it (question.answer, or question.decide for a decision), and the
    task-manager closes one that needs no answer (question.close)."""
    t = _task(conn, task_id)
    if t["kind"] == store.QUESTION_KIND:
        about = f"asks about decision {t['decision_id']} and " if t.get("decision_id") else ""
        raise ValueError(f"task #{task_id} {about}is a question for the owner: the owner answers it on the dashboard "
                         "(question.answer; question.decide for a decision), or `tasks.py question answer`; "
                         "close one that needs no answer with question.close (`tasks.py question close`)")
    if (ctx.via == "dashboard" and t["status"] != "blocked" and t["answer"] is not None
            and isinstance(answer, str) and answer.strip() == t["answer"]
            and store.task_events(conn, task_id)[-1]["event"] == "answered"):
        return Result(t, task_id, t, t, changed=False)
    return _task_change(conn, task_id, version, lambda: store.answer_task(conn, task_id, answer))


@action("task.start", "task")
def task_start(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, session: Any = None, version: Any = None) -> Result:
    return _task_change(conn, task_id, version, lambda: store.start_task(conn, task_id, session))


@action("task.finishing", "task")
def task_finishing(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, waits_for: Any, version: Any = None) -> Result:
    """in_progress -> finishing (D-394): the stage is built, its last piece waits for `waits_for`."""
    return _task_change(conn, task_id, version, lambda: store.finishing_task(conn, task_id, waits_for))


@action("task.finish", "task")
def task_finish(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, summary: Any = None, version: Any = None) -> Result:
    return _task_change(conn, task_id, version, lambda: store.finish_task(conn, task_id, summary))


@action("task.cancel", "task")
def task_cancel(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, reason: Any = None, version: Any = None) -> Result:
    _check_question_closable(conn, _task(conn, task_id))
    return _task_change(conn, task_id, version, lambda: store.cancel_task(conn, task_id, reason))


@action("task.reopen", "task")
def task_reopen(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, reason: Any = None, version: Any = None) -> Result:
    return _task_change(conn, task_id, version, lambda: store.reopen_task(conn, task_id, reason))


@action("task.update", "task")
def task_update(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, fields: Any = None, stage: Any = None,
                status: Any = None, note: Any = None, session: Any = None, version: Any = None) -> Result:
    """Several changes to one task at once (the MCP tool afclaude_update_task): fields
    (as task.edit), then stage (position in its project), then status: done (note =
    summary), cancelled (note = reason), blocked (note = the question), in_progress
    (session; also takes a finishing stage up again), finishing (note = what the last piece waits for,
    D-394), pending (reopen; a blocked task must be answered instead)."""
    if fields is not None and not isinstance(fields, dict):
        raise ValueError("fields must be an object")

    def apply() -> store.Row:
        if fields:
            store.update_task(conn, task_id, **fields)
        if stage is not None:
            store.move_stage(conn, task_id, stage)
        if status is not None:
            cur = store._task_row(conn, task_id)
            if status == "cancelled":
                _check_question_closable(conn, cur)
            if status == "done":
                store.finish_task(conn, task_id, note)
            elif status == "cancelled":
                store.cancel_task(conn, task_id, note)
            elif status == "blocked":
                store.block_task(conn, task_id, note)
            elif status == "in_progress":
                # D-394: an agent taking up a finishing stage keeps its assignment (it is not handed to another session)
                keep = cur["status"] == "finishing" and ctx.actor.startswith("agent:")
                store.start_task(conn, task_id, cur["assigned_session"] if keep else session)
            elif status == "finishing":
                store.finishing_task(conn, task_id, note)
            elif status == "pending":
                if cur["status"] == "blocked":
                    raise store.InvalidTransition(f"task #{task_id} is blocked; answer it with afclaude_answer_task")
                store.reopen_task(conn, task_id, note)
            else:
                store._enum(status, store.TASK_STATUSES, "status")
        return store._task_row(conn, task_id)
    return _task_change(conn, task_id, version, apply)


# ---------------------------------------------------------------- projects

def _project(conn: sqlite3.Connection, project: Any) -> store.Row:
    return store._project_row(conn, project)


FIRST_STAGE = "Plan the work towards the project's goal"
NO_ROOT = ("No working folder is set on this server, so the new project would have nowhere to be; an owner has to "
           "set it first. Nothing was created.")


@action("project.add", "project")
def project_add(conn: sqlite3.Connection, ctx: Ctx, name: Any, description: Any = None, path: Any = None,
                rank: Any = None, color: Any = None, setup: Any = False) -> Result:
    """`color`: its colour for everyone (D-496). `setup` (the dashboard's New project, X4): it gets a folder name
    for its first start, and a description also makes its first stage, so that it has something to start for
    (without one it stays empty, D-484), and is refused while no working root is set, as its first start could
    never make the folder. Whoever makes it without being an owner becomes its manager (D-732)."""
    if color is not None and not (isinstance(color, str) and re.fullmatch("#[0-9A-Fa-f]{6}", color)):
        raise ValueError(f"color must be #rrggbb, got {color!r}")
    if not isinstance(setup, bool):
        raise ValueError(f"setup must be true or false, got {setup!r}")
    if setup and path is None and not get_setting(conn, "working_root"):
        raise Conflict(NO_ROOT)
    folder = store.folder_name(name) if setup and path is None and isinstance(name, str) else None
    p = store.add_project(conn, name, description, path, rank, color, folder)
    if setup and p["description"]:
        store.add_task(conn, FIRST_STAGE, project=p["name"])
    given = _fill_all_grants(conn, ctx, p["id"])
    who = permissions.who_is(conn, ctx.actor, ctx.actor_session)
    if who.kind == "user" and who.user_id is not None and not roles.is_owner(who.grants):
        store.add_grant(conn, who.user_id, "project", p["id"], "manager", roles.MANUAL, ctx.actor)
    return Result(p, p["id"], None, {**p, "group_grants_added": given} if given else p)


def _fill_all_grants(conn: sqlite3.Connection, ctx: Ctx, project_id: int) -> int:
    """D-622: a new project gets the role an `all:<level>` entry of the group map gives, for everyone who holds a
    role from that group (as of their last sign-in; who holds none yet gets it at their next). At most the highest
    level they hold from that group already: a raised map waits for the sign-in, which shows they are still in the
    group. -> grants added."""
    saved = get_setting(conn, "auth_oidc_group_map")
    if not saved or not get_setting(conn, "auth_oidc_enabled"):
        return 0
    from dashboard.auth import oidc_groups as og
    added = 0
    for e in og.parse_group_map(saved):
        if e.scope != "all" or e.level is None:
            continue
        source = f"{roles.OIDC_PREFIX}{e.group}"
        held: dict[int, int] = {}
        for g in store.list_grants(conn):
            if g["source"] == source and g["project_id"] != project_id:
                rank = len(og.LEVELS) - 1 if g["level"] is None else og.LEVELS.index(g["level"])   # None: owner
                held[g["user_id"]] = max(rank, held.get(g["user_id"], 0))
        for uid, top in sorted(held.items()):
            if _user(conn, uid)["revoked_at"] is not None:
                continue
            level = og.LEVELS[min(top, og.LEVELS.index(e.level))]
            old = store.get_grant(conn, uid, "project", project_id, source)
            if old is None:
                store.add_grant(conn, uid, "project", project_id, level, source, ctx.actor)
                added += 1
            elif og.LEVELS.index(level) > og.LEVELS.index(old["level"]):
                store.set_grant_level(conn, old["id"], level)
    return added


def _filling_new_projects(conn: sqlite3.Connection, ctx: Ctx, write: Callable[[], Result]) -> Result:
    """`write`, which may make a project by naming one that doesn't exist (store._ensure_project): such a project
    gets the `all:<level>` roles too."""
    last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM projects").fetchone()[0]
    result = write()
    for row in conn.execute("SELECT id FROM projects WHERE id > ?", (last,)).fetchall():
        _fill_all_grants(conn, ctx, row[0])
    return result


def _group_map_entries_of(conn: sqlite3.Connection, project_id: int) -> tuple[list[dict[str, str]], list[int]]:
    """The sign-in provider's group map as saved, and which of its entries give a role in this project."""
    saved = get_setting(conn, "auth_oidc_group_map")
    if not saved:
        return saved, []
    from dashboard.auth import oidc_groups as og
    mine = []
    for i, e in enumerate(og.parse_group_map(saved)):
        p = None if e.project is None else store.get_project(conn, e.project, nearest=False)
        if p is not None and p["id"] == project_id:
            mine.append(i)
    return saved, mine


@action("colors.share", "colors")
def colors_share(conn: sqlite3.Connection, ctx: Ctx, version: Any, projects: Any = None, meanings: Any = None,
                 checks: Any = None) -> Result:
    """The colours everyone sees (D-473): `projects` {id: colour}, `meanings` {id: colour}, null for one = back to
    its default; `checks`: the picker's checks that are on, for everyone (D-496). Only what is named changes.
    `version`: the one read; another write since is a conflict."""
    now = colors.shared(conn)
    if version != now["version"]:
        raise Conflict("Someone else changed the colours for everyone meanwhile. Yours is still on your screen; "
                       "choose it again to save it.")
    changed: dict[str, Any] = {}
    for key, named in (("projects", projects), ("meanings", meanings)):
        if named is None:
            continue
        if not isinstance(named, dict) or not all(v is None or colors.is_color(v) for v in named.values()):
            raise ValueError(f"{key}: every colour must be #rrggbb or null")
        changed[key] = named
    for pid, color in (projects or {}).items():
        store.set_project_color(conn, _project(conn, int(pid))["id"], color)
    roles_now = dict(now["roles"])
    for role, color in (meanings or {}).items():
        if role not in colors.ROLE_IDS:
            raise ValueError(f"meanings: no such colour, {role!r}")
        if color is None:
            roles_now.pop(role, None)
        else:
            roles_now[role] = color
    if checks is not None:
        changed["checks"] = now["checks"] = colors.check_list(checks)
    after = {"version": now["version"] + 1, "roles": roles_now, "checks": now["checks"]}
    store.set_meta(conn, colors.SHARED_KEY, json.dumps(after))
    return Result({"version": after["version"]}, SHARED_TARGET, None, changed)


SHARED_TARGET = "shared"


@action("user.set_preference", "preference", secret=("value",))
def user_set_preference(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, key: Any, value: Any = None) -> Result:
    """One of a person's own settings (phase 7a X8; colors.py has the keys): null removes it. Switching own colours
    on notes every project the person sees as following the colours for everyone, so that only projects that come
    later are asked about (D-557). The audit row names the key only: the value is the person's own."""
    user = _user(conn, user_id, kind="person", active=True)
    uid = int(user["id"])
    if not isinstance(key, str):
        raise ValueError("key must be a string")
    if key in (colors.OWN_ON, colors.GUIDE_DONE):
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be true or false")
    elif key == colors.CHECKS_KEY:
        value = None if value is None else colors.check_list(value)
    elif key.startswith(colors.ROLE_PREFIX) and key[len(colors.ROLE_PREFIX):] in colors.ROLE_IDS:
        if value is not None and not colors.is_color(value):
            raise ValueError("a colour must be #rrggbb")
    elif key.startswith(colors.PROJECT_PREFIX) and key[len(colors.PROJECT_PREFIX):].isdigit():
        number = _project(conn, int(key[len(colors.PROJECT_PREFIX):]))["id"]
        key = f"{colors.PROJECT_PREFIX}{number}"
        if value is not None and value != colors.FOLLOWS and not colors.is_color(value):
            raise ValueError("a colour must be #rrggbb")
    else:
        raise ValueError(f"no such setting, {key!r}")
    if key == colors.OWN_ON and value and store.preferences(conn, uid).get(key) is not True:
        grants = [roles.GrantRow(g["user_id"], g["scope"], g["project_id"], g["level"], g["source"])
                  for g in store.list_grants(conn, uid)]
        seen = roles.visible_projects(grants, [p["id"] for p in store.list_projects(conn)])
        known = colors.project_entries(store.preferences(conn, uid))
        for pid in sorted(seen - set(known)):
            store.put_preference(conn, uid, f"{colors.PROJECT_PREFIX}{pid}", colors.FOLLOWS)
    store.put_preference(conn, uid, key, value)
    return Result({"id": uid}, uid, None, {"key": key})


@action("project.edit", "project", extra=store.PROJECT_EDITABLE)
def project_edit(conn: sqlite3.Connection, ctx: Ctx, project: Any, version: Any = None, shown: Any = None,
                 **fields: Any) -> Result:
    """name / description / path / manager_session (its task-manager session; a session-window start
    creates it at the project's first start, D-281, so setting it here means forcing a different one).
    Several projects may have one since phase 3b S4: the start picks the project (store.pick_project).
    A new name is carried into the sign-in provider's group map, which names projects: a map with a name that is
    gone fails its check, and nobody could sign in through the provider or open its settings.
    `shown` (the dashboard): store.text_version of the name and description the writer saw."""
    before = _project(conn, project)
    _check_version(before, version, f"project {before['name']!r}")
    if shown is not None and shown != store.text_version(before["name"], before["description"]):
        raise Conflict(f"project {before['name']!r}: its name or description changed since it was read; "
                       "reload and retry")
    group_map, mine = _group_map_entries_of(conn, before["id"])
    after = store.update_project(conn, before["id"], **fields)
    # D-301: a changed description is told to the task-manager once, unless it changed it itself; without one yet,
    # its first start says the current description
    if (after["description"] != before["description"] and after["manager_session"]
            and ctx.actor_session not in store.session_family(conn, after["manager_session"])):
        store.put_description_note(conn, after["manager_session"], after["description"], after["name"], ctx.actor)
    audit = after
    if mine and after["name"] != before["name"]:
        for i in mine:
            level = group_map[i]["grant"].rpartition(":")[2]
            group_map[i] = {"group": group_map[i]["group"], "grant": f"project:{after['name']}:{level}"}
        store.put_setting(conn, "auth_oidc_group_map", group_map, ctx.actor)
        audit = {**after, "group_map_entries_renamed": len(mine)}
    return Result(after, after["id"], before, audit)


@action("project.move", "project")
def project_move(conn: sqlite3.Connection, ctx: Ctx, project: Any, rank: Any, version: Any = None) -> Result:
    before = _project(conn, project)
    _check_version(before, version, f"project {before['name']!r}")
    after = store.move_project(conn, before["id"], rank)
    return Result(after, after["id"], {"rank": before["rank"]}, {"rank": after["rank"]})


@action("project.priority", "project")
def project_priority(conn: sqlite3.Connection, ctx: Ctx, project: Any, priority: Any) -> Result:
    """Every open stage of the project -> priority (naturally idempotent)."""
    p = _project(conn, project)
    r = store.set_project_priority(conn, p["id"], priority)
    return Result(r, p["id"], {"changed": []}, {"priority": r["priority"], "changed": r["changed"]},
                  changed=bool(r["changed"]))


@action("project.delete", "project")
def project_delete(conn: sqlite3.Connection, ctx: Ctx, project: Any, reason: Any, version: Any = None) -> Result:
    """Delete a project that has nothing attached (D-323: the workspace folder never gets a task-manager;
    a project made by mistake goes). The roles an `all:<level>` entry of the group map gave in it go with it (they
    come with every project; audited). Refused, not cascaded, while it has stages, a task-manager session or
    any row bound to it (store.project_blockers) or the sign-in provider's group map names it. Owner-only like
    every setting; the whole old row and the reason stay in the audit row."""
    why = store._text(reason, "reason", required=True)
    before = _project(conn, project)
    _check_version(before, version, f"project {before['name']!r}")
    if _group_map_entries_of(conn, before["id"])[1]:
        raise ValueError(f"project {before['name']!r} can't be deleted: the sign-in provider's group map gives a role "
                         "in it")
    # the map names this project in no entry, so a role from a group here can only come from an `all:` one
    gone = [g for g in store.list_grants(conn, project_id=before["id"]) if g["source"].startswith(roles.OIDC_PREFIX)]
    for g in gone:
        store.delete_grant(conn, g["id"])
    store.delete_project(conn, before["id"])
    audit: dict[str, Any] = {"deleted": True, "reason": why}
    if gone:
        audit["group_grants_removed"] = [{k: g[k] for k in ("user_id", "level", "source")} for g in gone]
    return Result({"deleted": before["id"], "name": before["name"]}, before["id"], dict(before), audit,
                  changed=True)


@action("project.manager_launch", "project")
def project_manager_launch(conn: sqlite3.Connection, ctx: Ctx, project: Any, model: Any = None, effort: Any = None,
                           version: Any = None) -> Result:
    """The model / effort the project's task-manager session starts or resumes with (D-260,
    manager_launch.py). model / effort: a known value sets it (the model names the class: the newest version of
    it runs, D-408), "default" (or "") clears it to the code default, None leaves it. Owner-only like every setting. It applies at the session's next
    start or resume; a running session keeps its model until then. -> the project row + "launch"."""
    before = _project(conn, project)
    _check_version(before, version, f"project {before['name']!r}")
    fields: dict[str, str | None] = {}

    def check_model(v: Any) -> str:
        return manager_launch.check_model(conn, v)
    for key, raw, check in (("manager_model", model, check_model), ("manager_effort", effort, manager_launch.check_effort)):
        if raw is None:
            continue
        reset = isinstance(raw, str) and raw.strip().lower() in manager_launch.RESET
        fields[key] = None if reset else check(raw)
    if not fields:
        raise ValueError("project.manager_launch needs model and/or effort")
    after = store.set_project_launch(conn, before["id"], **fields)
    return Result(dict(after, launch=manager_launch.view(conn, after)), after["id"],
                  {k: before[k] for k in fields}, {k: after[k] for k in fields})


# ---------------------------------------------------------------- stalled sessions and rules

@action("session.decide", "session")
def session_decide(conn: sqlite3.Connection, ctx: Ctx, session_id: Any, decision: Any, note: Any = None,
                   stall_ref: Any = None, version: Any = None) -> Result:
    """continue / ignore for the session's CURRENT stall. stall_ref (what the caller
    showed): if the session has stalled again since, Conflict (§5)."""
    s = store.get_session(conn, session_id)
    if s is None:
        raise store.NotFound(f"unknown session {session_id}")
    if stall_ref is not None and stall_ref != store._stall_ref(s):
        raise Conflict(f"session {session_id[:8]} has stalled again since (decide the new stall)",
                       current={"session_id": session_id, "stall_ref": store._stall_ref(s)})
    before = store.get_decision(conn, session_id)
    _check_version(before, version, f"the decision for {session_id[:8]}")
    after = store.decide_session(conn, session_id, decision, note)
    return Result(after, session_id, before, after)


@action("session.clear", "session")
def session_clear(conn: sqlite3.Connection, ctx: Ctx, session_id: Any) -> Result:
    before = store.get_decision(conn, session_id)
    cleared = store.clear_decision(conn, session_id)
    return Result({"session_id": session_id, "cleared": cleared}, session_id, before, None, changed=cleared)


@action("rule.add", "rule")
def rule_add(conn: sqlite3.Connection, ctx: Ctx, scope: Any, match: Any, decision: Any, note: Any = None) -> Result:
    """Standing rule; the same scope+match again replaces the old one (store.add_rule)."""
    old: store.Row | None = None
    if scope in store.RULE_SCOPES and isinstance(match, str) and match.strip():
        m = store._norm_match(scope, match)
        r = conn.execute("SELECT * FROM standing_rules WHERE scope=? AND match=?", (scope, m)).fetchone()
        old = dict(r) if r else None
    r = store.add_rule(conn, scope, match, decision, note)
    changed = old is None or (old["decision"], old["note"]) != (r["decision"], r["note"])
    return Result(r, r["id"], old, r, changed=changed)


@action("rule.remove", "rule")
def rule_remove(conn: sqlite3.Connection, ctx: Ctx, rule_id: Any, version: Any = None) -> Result:
    r = conn.execute("SELECT * FROM standing_rules WHERE id=?", (store._position(rule_id, "rule id"),)).fetchone()
    if r is None:
        raise store.NotFound(f"no rule #{rule_id}")
    _check_version(dict(r), version, f"rule #{rule_id}")
    store.remove_rule(conn, rule_id)
    return Result({"removed": rule_id}, rule_id, dict(r), None, changed=True)


# ---------------------------------------------------------------- settings (§7.4, D-146, D-075)

DAYS = schedule.DAYS
GROUP_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
WINDOW_MODES = ("linked", "individual", "week", "link")
SESSION_HOURS = afclaude_config.SESSION_LENGTH.total_seconds() / 3600   # 5: one session-limit window
TRUSTED_PROXIES_MAX = 32
_PRIVATE_V6 = ipaddress.IPv6Network("fc00::/7")


def _address_ranges(v: Any, conn: sqlite3.Connection | None = None) -> list[str]:
    """auth_trusted_proxies: IP addresses or CIDR ranges, normalized. A range too wide to be somebody's proxies is
    refused (wider than IPv4 /8 or IPv6 /16, but for the private fc00::/7): any client could then name its own
    address and dodge the sign-in limit. So is one that could never match (a zone, IPv4 written as IPv6)."""
    if not isinstance(v, list) or len(v) > TRUSTED_PROXIES_MAX or not all(isinstance(x, str) for x in v):
        raise ValueError(f"must be a list of at most {TRUSTED_PROXIES_MAX} addresses or ranges, got {v!r}")
    out = []
    for x in v:
        try:
            net = ipaddress.ip_network(x, strict=True)
        except ValueError:
            raise ValueError(f"{x!r} is not an IP address or a range like 192.0.2.0/24") from None
        if isinstance(net, ipaddress.IPv6Network):
            if "%" in x or net.network_address.ipv4_mapped is not None:
                raise ValueError(f"{x!r}: give it without a zone, and an IPv4 address as IPv4")
            narrow = net.prefixlen >= 16 or net.subnet_of(_PRIVATE_V6)
        else:
            narrow = net.prefixlen >= 8
        if not narrow:
            raise ValueError(f"{x!r} is too wide: name only the reverse proxies")
        out.append(str(net))
    return out


SECTIONS = ("schedule", "budget", "automation", "storage", "auth", "host")


SettingCheck = Callable[[Any, Optional[sqlite3.Connection]], Any]   # (value, conn) -> normalized value


def _number(lo: float, hi: float) -> Callable[[Any, Optional[sqlite3.Connection]], float]:
    def check(v: Any, conn: sqlite3.Connection | None = None) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"must be a number in {lo:g}..{hi:g}, got {v!r}")
        return float(v)
    return check


def _bool(v: Any, conn: sqlite3.Connection | None = None) -> bool:
    if not isinstance(v, bool):
        raise ValueError(f"must be true or false, got {v!r}")
    return v


def _choice(options: tuple[str, ...]) -> Callable[[Any, Optional[sqlite3.Connection]], str]:
    def check(v: Any, conn: sqlite3.Connection | None = None) -> str:
        s = v.strip().lower() if isinstance(v, str) else None
        if s is None or s not in options:
            raise ValueError(f"must be one of {'|'.join(options)}, got {v!r}")
        return s
    return check


def _tz(v: Any, conn: sqlite3.Connection | None = None) -> str:
    try:
        ZoneInfo(v)
    except Exception:
        raise ValueError(f"unknown time zone {v!r}") from None
    if not isinstance(v, str):      # ZoneInfo only accepts str keys; this states it for the type checker
        raise ValueError(f"unknown time zone {v!r}")
    return v


HOST_VERSION_RE = re.compile(r"^[0-9]{1,4}(\.[0-9]{1,4}){0,2}$")


def _claude_version_prefix(v: Any, conn: sqlite3.Connection | None = None) -> str:
    """A version prefix such as "2.1" or "2.1.325" (the host check compares that many numbers)."""
    if not isinstance(v, str) or not HOST_VERSION_RE.match(v.strip()):
        raise ValueError(f"must be a version such as 2.1 or 2.1.325, got {v!r}")
    return v.strip()


def _hhmm(v: Any) -> str:
    m = re.match(r"^(\d{1,2}):(\d{2})$", v) if isinstance(v, str) else None
    if not m or int(m[1]) > 23 or m[2] not in ("00", "30"):
        raise ValueError(f"start must be HH:MM on the 30-minute grid (e.g. 23:00, 23:30), got {v!r}")
    return f"{int(m[1]):02d}:{m[2]}"


BACKUP_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _clock(v: Any, conn: sqlite3.Connection | None = None) -> str:
    """HH:MM, 24 hours, any minute (backup_time, UTC)."""
    m = re.match(r"^(\d{1,2}):(\d{2})$", v.strip()) if isinstance(v, str) else None
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError(f"must be HH:MM (00:00-23:59), got {v!r}")
    return f"{int(m[1]):02d}:{m[2]}"


def _hours_or_auto(lo: float, hi: float) -> Callable[[Any, Optional[sqlite3.Connection]], str | float]:
    """"auto" or a number in lo..hi (last_mile_hours: hours; reserve_threshold: weekly %)."""
    num = _number(lo, hi)

    def check(v: Any, conn: sqlite3.Connection | None = None) -> str | float:
        if isinstance(v, str) and v.strip().lower() == "auto":
            return "auto"
        try:
            return num(v, conn)
        except ValueError:
            raise ValueError(f'must be "auto" or a number in {lo:g}..{hi:g}, got {v!r}') from None
    return check


REASON_MAX = 2000


def _reason(v: Any, conn: sqlite3.Connection | None = None) -> str:
    """Free text (one line), at most REASON_MAX characters; "" = none."""
    if not isinstance(v, str):
        raise ValueError(f"must be text, got {v!r}")
    s = " ".join(v.split())
    if len(s) > REASON_MAX:
        raise ValueError(f"at most {REASON_MAX} characters, got {len(s)}")
    return s


def _periods(v: Any, conn: sqlite3.Connection | None = None) -> list[dict[str, str]]:
    """[{start, end, reason}]: ISO times with a time zone, start < end, a reason."""
    if not isinstance(v, list):
        raise ValueError("must be a list of {start, end, reason}")
    for p in v:
        try:
            if set(p) != {"start", "end", "reason"} or not p["reason"].strip():
                raise ValueError
            a, b = (datetime.fromisoformat(p[k].replace("Z", "+00:00")) for k in ("start", "end"))
            if a.tzinfo is None or b.tzinfo is None or not a < b:
                raise ValueError
        except (TypeError, KeyError, AttributeError, ValueError):
            raise ValueError(f"a period needs start < end (ISO times with a time zone) and a reason, got {p!r}") from None
    return [dict(p) for p in v]


def _window_days(v: Any, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Validate + normalize {mon..sun: {start, n, group} | null}: start on the 30-min
    grid, 1 <= n whole session windows (D-148) with n x session_hours <= 24 h, identical
    windows within a link group, no overlap between any two days' windows (the week
    wraps around)."""
    if not isinstance(v, dict) or set(v) != set(DAYS):
        raise ValueError(f"window_days needs exactly the keys {', '.join(DAYS)}")
    sh = get_setting(conn, "session_hours") if conn is not None else SESSION_HOURS
    out: dict[str, Any] = {}
    groups: dict[str, tuple[str, str, int]] = {}
    for d in DAYS:
        w = v[d]
        if w is None:
            out[d] = None
            continue
        if not isinstance(w, dict) or set(w) != {"start", "n", "group"}:
            raise ValueError(f"{d}: a window is {{start, n, group}} or null")
        n = w["n"]
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise ValueError(f"{d}: n must be an integer >= 1, got {n!r}")
        if n * sh > 24:
            raise ValueError(f"{d}: {n} x {sh:g} h is longer than a day")
        if not isinstance(w["group"], str) or not GROUP_RE.match(w["group"]):
            raise ValueError(f"{d}: group must be 1-32 characters of [A-Za-z0-9_-]")
        out[d] = {"start": _hhmm(w["start"]), "n": n, "group": w["group"]}
        g = groups.setdefault(w["group"], (d, out[d]["start"], n))
        if (g[1], g[2]) != (out[d]["start"], n):
            raise ValueError(f"{d} and {g[0]} are linked (group {w['group']}) but have different windows")
    schedule.check_overlap(out, sh)
    return out


def _log_retention_overrides(v: Any, conn: sqlite3.Connection | None = None) -> dict[str, float]:
    """{component: days}, overriding log_retention_days for that one app_log component (D-130:
    this narrows only app_log's own retention, never telemetry or usage data); 1..3650 days,
    components from LOG_COMPONENTS (checked by name, not import order: LOG_COMPONENTS is defined
    later in this module, but by the time a setting is actually checked the module is fully
    loaded). A component not listed here uses log_retention_days."""
    if not isinstance(v, dict):
        raise ValueError("must be an object {component: days}")
    out: dict[str, float] = {}
    for k, days in v.items():
        if not isinstance(k, str) or k not in LOG_COMPONENTS:
            raise ValueError(f"unknown log component {k!r} (known: {', '.join(LOG_COMPONENTS)})")
        if isinstance(days, bool) or not isinstance(days, (int, float)) or not 1 <= days <= 3650:
            raise ValueError(f"{k}: must be a number of days in 1..3650, got {days!r}")
        out[k] = float(days)
    return out


LOGIN_RATE_FIELDS = {"account_failures": (1, 100), "ip_failures": (1, 1000), "window_min": (1, 1440)}


# phase 6b P5: the checks of the auth_oidc_* settings
OIDC_SECRET_KEY = "auth_oidc_client_secret"


def _oidc_text(max_len: int, required: bool = False) -> Callable[[Any, Optional[sqlite3.Connection]], str]:
    def check(v: Any, conn: sqlite3.Connection | None = None) -> str:
        if not isinstance(v, str) or len(v) > max_len or not v.isprintable() or (required and not v.strip()):
            raise ValueError(f"must be {'1' if required else '0'}-{max_len} printable characters")
        return v.strip()
    return check


def _oidc_issuer(v: Any, conn: sqlite3.Connection | None = None) -> str:
    """Empty, or an https URL. That it is a usable provider is discovery's check, made when it is saved."""
    s = _oidc_text(500)(v, conn)
    if s and (not s.startswith("https://") or any(c in s for c in " ?#")):
        raise ValueError("must be an https URL without query or fragment")
    if s and "@" in urlsplit(s).netloc:            # a name and password there would be kept and logged in clear
        raise ValueError("must not carry a user name or password")
    return s


def _oidc_secret(v: Any, conn: sqlite3.Connection | None = None) -> bool:
    if v is False:                                  # the default: the value itself is never a setting
        return False
    raise ValueError("the client secret is write-only: save the sign-in settings")


def _oidc_scopes(v: Any, conn: sqlite3.Connection | None = None) -> str:
    s = _oidc_text(500, required=True)(v, conn)
    if "openid" not in s.split():
        raise ValueError("the scopes must include openid")
    return " ".join(s.split())


def _oidc_group_map(v: Any, conn: sqlite3.Connection | None = None) -> list[dict[str, str]]:
    from dashboard.auth import oidc_groups as og
    entries = og.parse_group_map(v)
    if conn is not None:
        for e in entries:
            if e.project is not None and store.get_project(conn, e.project, nearest=False) is None:
                raise ValueError(f"there is no project {e.project!r}")
    return [{"group": e.group, "grant": e.grant} for e in entries]


def _login_rate(v: Any, conn: sqlite3.Connection | None = None) -> dict[str, int]:
    """auth_login_rate (design §9.5): {account_failures, ip_failures, window_min}, whole numbers."""
    if not isinstance(v, dict) or set(v) != set(LOGIN_RATE_FIELDS):
        raise ValueError(f"must be an object with exactly {', '.join(LOGIN_RATE_FIELDS)}, got {v!r}")
    out: dict[str, int] = {}
    for k, (lo, hi) in LOGIN_RATE_FIELDS.items():
        n = v[k]
        if isinstance(n, bool) or not isinstance(n, int) or not lo <= n <= hi:
            raise ValueError(f"{k}: must be a whole number in {lo}..{hi}, got {n!r}")
        out[k] = n
    return out


def _whole(lo: int, hi: int) -> Callable[[Any, Optional[sqlite3.Connection]], int]:
    def check(v: Any, conn: sqlite3.Connection | None = None) -> int:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not lo <= v <= hi:
            raise ValueError(f"must be a whole number in {lo}..{hi}, got {v!r}")
        return int(v)
    return check


def host_ram_mb(path: str = "/proc/meminfo") -> int:
    """The memory of the host in MB (a container sees the host's own number)."""
    with open(path, encoding="ascii") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    raise ValueError(f"{path} has no MemTotal")


def _memory_limit(least: int, share: int) -> Callable[[Any, Optional[sqlite3.Connection]], str | int]:
    """A limit of the memory guard in MB: "auto" (the guard's formula) or a whole number from `least` to 1/share of the
    host's memory."""
    def check(v: Any, conn: sqlite3.Connection | None = None) -> str | int:
        if isinstance(v, str) and v.strip().lower() == "auto":
            return "auto"
        most = host_ram_mb() // share
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not least <= v <= most or v != int(v):
            raise ValueError(f'must be "auto" or a whole number of MB in {least}..{most} '
                             f'({"all" if share == 1 else f"1/{share}"} of this host\'s memory), got {v!r}')
        return int(v)
    return check


def _memory_procs(lo: int, hi: int) -> Callable[[Any, Optional[sqlite3.Connection]], str | int]:
    whole = _whole(lo, hi)

    def check(v: Any, conn: sqlite3.Connection | None = None) -> str | int:
        return "auto" if isinstance(v, str) and v.strip().lower() == "auto" else whole(v, conn)
    return check


class Setting:
    """One registry entry (§7.4): the code default (D-169: shipped with the code, never read
    from a file), the check (validates and normalizes a value; a ValueError says why), a
    one-line explanation (D-075), its section, the type the UI renders, whether it belongs to
    the few important settings shown up front (D-075), and the range / choices of a number or
    an enum. Every setting is owner-only to change (setting.set; permissions.MATRIX)."""
    def __init__(self, default: Any, check: SettingCheck, doc: str, *, section: str, kind: str,
                 important: bool = False, bounds: tuple[float, float] | None = None,
                 choices: tuple[str, ...] | None = None, readonly: bool = False) -> None:
        if section not in SECTIONS:
            raise ValueError(f"unknown section {section!r}")
        self._default = default
        self.check, self.doc, self.section, self.kind = check, doc, section, kind
        self.important, self.bounds, self.choices = important, bounds, choices
        self.readonly = readonly      # written only by the action that owns it (setting.set refuses it)

    def default(self) -> Any:
        """The code default (a fresh copy: callers may change it)."""
        return copy.deepcopy(self._default)

    def describe(self) -> dict[str, Any]:
        """The static part for the UI (§8: the settings page is rendered from the registry)."""
        d: dict[str, Any] = {"section": self.section, "type": self.kind, "important": self.important,
                             "doc": self.doc}
        if self.bounds is not None:
            d["min"], d["max"] = self.bounds
        if self.choices is not None:
            d["choices"] = list(self.choices)
        if self.readonly:
            d["readonly"] = True
        return d


def _num(default: float, lo: float, hi: float, doc: str, section: str, important: bool = False) -> Setting:
    return Setting(float(default), _number(lo, hi), doc, section=section, kind="number", important=important,
                   bounds=(lo, hi))


def _auto_or_num(lo: float, hi: float, doc: str, section: str, important: bool = False) -> Setting:
    return Setting("auto", _hours_or_auto(lo, hi), doc, section=section, kind="auto|number",
                   important=important, bounds=(lo, hi))


def _int(default: int, lo: int, hi: int, doc: str, section: str) -> Setting:
    return Setting(default, _whole(lo, hi), doc, section=section, kind="number", bounds=(lo, hi))


def _flag(default: bool, doc: str, section: str, important: bool = False) -> Setting:
    return Setting(default, _bool, doc, section=section, kind="bool", important=important)


def _remote_control(category: str) -> Setting:
    """D-269: Remote Control on/off for one session category (remote_control.py; its key is
    remote_control.setting_key(category), test_remote_control checks every category has one)."""
    return _flag(remote_control.DEFAULT, f"Remote Control (claude --remote-control, D-269) for "
                 f"{remote_control.CATEGORIES[category]}; applies at the session's next start or resume",
                 "automation")


def _root_facts() -> dict[str, list[str]]:
    """What the container knows of the host for workroot.check_root: the home dirs (this process's, the host's
    AFCLAUDE_HOST_HOME), the data dir (this process's DB dir, the host path of the repo's data dir)
    and the other configured root (the machine identity file's trust_root, when it sets one). The setup (X3) repeats
    the checks on the host through the kit."""
    home = [os.path.expanduser("~"), os.environ.get("AFCLAUDE_HOST_HOME", "").strip()]
    data = [os.path.dirname(os.path.abspath(store.DB_PATH))]
    try:
        data.append(os.path.join(host.repo_dir(), "data"))
    except host.HostRepoError as e:
        raise ValueError(f"the data directory is unknown ({e})") from None
    return {"home_dirs": [h for h in home if h.startswith("/")], "data_dirs": [d for d in data if d.startswith("/")],
            "other_roots": [str(r) for r in [afclaude_config.identity("trust_root")] if isinstance(r, str) and r.strip()]}


def _working_root(v: Any, conn: sqlite3.Connection | None = None) -> str | None:
    """working_root (D-187: no default, None = not chosen): workroot.check_root's refusals; a root that is set stays
    (changing it is a move with a path map, design 11.5), and the legacy one, recorded by install.legacy_root, is
    accepted as the form only (it holds the repo and the data dir by design)."""
    if v is None:
        return None
    saved = store.get_setting_row(conn, "working_root") if conn is not None else None
    have = saved["value"] if saved else None
    if have is not None and v != have:
        raise ValueError(f"is already {have!r}: changing the working root is a move with a path map (design 11.5), "
                         "not a setting change")
    origin = store.get_setting_row(conn, "working_root_origin") if conn is not None else None
    if have is not None and origin and origin["value"] == workroot.ORIGIN_LEGACY:
        return workroot.check_root(v)
    return workroot.check_root(v, **_root_facts())


def _config_mode(v: Any, conn: sqlite3.Connection | None = None) -> str:
    """claude_config_mode: separate | shared; `separate` is refused while the working root is the legacy one (the
    legacy root is the root of the shared Claude dir; the move, 5e, changes both)."""
    mode = _choice(workroot.MODES)(v, conn)
    origin = store.get_setting_row(conn, "working_root_origin") if conn is not None else None
    if mode == workroot.MODE_SEPARATE and origin and origin["value"] == workroot.ORIGIN_LEGACY:
        raise ValueError("can't be `separate` while the working root is the legacy one (working_root_origin = legacy): "
                         "the move to a dedicated root changes both")
    return mode


def _origin(v: Any, conn: sqlite3.Connection | None = None) -> str | None:
    return None if v is None else _choice(workroot.ORIGINS)(v, conn)


USAGE_MODELS = ("pacing", "linear")
SPRINT_END_MODES = ("week-full", "extra-reset")      # the owner-facing spelling; the sprints table has week_full | extra_reset
# D-229's plan names: interpretation, since Anthropic's own naming (and the owner's exact seat type,
# standard vs premium) is not settled by the decision; 5d's X3 is free to widen this list.
# CLAUDE_PLAN_UNSET is not a plan: it is claude_plan's code default (D-146/D-169), so the wizard has
# something to ask about instead of a guessed real one (D-229: AFClaude asks at first startup). A
# step that sets the owner's plan must require one of the other choices; nothing reads this setting
# today, but anything that does must treat CLAUDE_PLAN_UNSET as "not answered yet", never as a plan.
CLAUDE_PLAN_UNSET = "unset"
MEMORY_MB_MAX = 4_194_304      # what a form shows as the most; the real most is this host's memory (_memory_limit)
CLAUDE_PLANS = (CLAUDE_PLAN_UNSET, *plans.CHOICES)     # plans.py holds the per-plan defaults (5d X3)

# Everything the dashboard can change (D-146): the runners read these (afclaude_config.setting()),
# DB value > code default; data/afclaude.json keeps only machine identity. Names are flat (§7.4).
SETTINGS: dict[str, Setting] = {
    # --- schedule (§6, D-148): windows are whole session windows; the runners read them through schedule.py
    "window_days": Setting({d: {"start": "23:00", "n": 2, "group": "weekly"} for d in DAYS}, _window_days,
                           "Automation window per weekday {mon..sun: {start, n, group} | null}: AFClaude works "
                           "from start for n whole session windows (default every night 23:00 x 2 = until "
                           "09:00); null = no window that night; linked days change together",
                           section="schedule", kind="window_days", important=True),
    "window_tz": Setting("Europe/Berlin", _tz, "Time zone of the window start times (set from the browser "
                                               "on the first login, D-148)", section="schedule", kind="tz"),
    "session_hours": _num(SESSION_HOURS, 1, 24, "Length of one Claude session-limit window in hours (a "
                          "window is n of these)", "schedule"),
    # --- budget (pacing.py night gate, keepalive.py linear rule)
    "usage_model": Setting("pacing", _choice(USAGE_MODELS),
                           'Weekly budget model: "pacing" (forecast-driven night gate) or "linear" (the '
                           'original projection rule, also pacing\'s fallback on an error)',
                           section="budget", kind="enum", choices=USAGE_MODELS),
    "reserve_threshold": _auto_or_num(50, 99, 'Night gate: a night runs a full session window only if the '
                                      'week is then predicted to end at or below this weekly %; "auto" = one '
                                      'session window left (100 - the measured full-session cost, D-141)',
                                      "budget", important=True),
    "last_mile_hours": _auto_or_num(0, 168, 'Last stretch before the weekly reset that fills the week to '
                                    'last_stretch_target_pct: "auto" = min(ceil(session windows of quota '
                                    'left), 2) x session_hours, or hours (0 = off, D-015/D-020)', "budget",
                                    important=True),
    "last_stretch_target_pct": _num(99, 90, 100, "Last stretch (D-368): the weekly % it fills the week to "
                                    "before the weekly reset; it really aims for it and doesn't stop early "
                                    "(the night's session_stop_pct doesn't apply there)", "budget"),
    "stage_share": _num(45, 1, 100, "Stage ETAs (D-264, 25.10. review): the % of AFClaude capacity that "
                        "actually goes into roadmap stages rather than live fixes/overhead; a review-tuned "
                        "figure (stage_eta.py --share measures a trailing-window estimate for the review)",
                        "budget"),
    "usage_abnormal_periods": Setting([], _periods, "Periods that are no measure of a normal week (D-693, e.g. a "
                                      "usage promotion), as [{start, end, reason}]: the stage ETAs leave the "
                                      "weeks they touch out of the measured weeks", section="budget", kind="periods"),
    "pacing_idle_min": _num(60, 0, 1440, "Yield to the user: after their last activity AFClaude waits this "
                            "many minutes before it starts (a hold postpones to then)", "budget"),
    "pacing_min_gap": _num(1, 0, 50, "Night gate: no run if the budget for it is at most this many weekly %",
                           "budget"),
    "pacing_session_cap": _num(85, 1, 100, "Session guard: no night start while the current session window "
                               "is at or above this % (the last stretch uses 100%)", "budget"),
    "pacing_last_mile_yield": _flag(False, "Also yield to an active user in the last stretch before the "
                                    "weekly reset (off: the last stretch runs regardless of the owner's "
                                    "activity, D-259)", "budget"),
    "projection_threshold": _num(90, 1, 100, 'Linear model: continue while the end of the week is projected '
                                 'below this weekly %', "budget"),
    "cutoff_after_window_hours": _num(2, 0, 24, "Linear model: a weekly reset this many hours after the "
                                      "window end still continues (11:00 after a 09:00 end)", "budget"),
    # --- the task-manager's session stop and the fill-up run (D-014, D-212)
    "session_stop_pct": _num(95, 50, 99, "At night the task-manager stops cleanly once the session window is at "
                             "this % (D-014; the manager prompt reads it); a fill-up run uses the rest",
                             "budget"),
    "fillup_enabled": _flag(True, "Fill-up run (D-212): after a run ended early, continue the task-manager "
                            "once more shortly before the session reset to use the rest of the session window",
                            "budget"),
    "fillup_factor": _num(1.10, 1.0, 3.0, "Fill-up start = session reset - (100 - session %) / measured fill "
                          "rate x this factor (D-212)", "budget"),
    # --- sprint mode (docs/sprint_plan.md §5; D-403, D-404, D-405): the week target is last_stretch_target_pct
    "sprint_end_mode": Setting(SPRINT_END_MODES[0], _choice(SPRINT_END_MODES),
                               'Sprint (D-403/D-404): how a sprint ends when none is chosen at its start: '
                               '"week-full" (until the week is full) or "extra-reset" (full, then an extra '
                               'weekly reset used and filled again)',
                               section="budget", kind="enum", choices=SPRINT_END_MODES),
    "sprint_session_stop_pct": _num(93, 85, 97, "Sprint (D-402/D-405): the session % at which the task-manager "
                                    "starts no new worker load until the window resets", "budget"),
    "sprint_final_hour_pct": _num(99, 95, 100, "Sprint (D-399, D-412): the session % that applies in the last 40 "
                                  "minutes before the session reset (the window may fill up only then)", "budget"),
    "sprint_keepwarm_min": _num(45, 20, 50, "Sprint (D-309): minutes of main-thread silence after which the "
                                "runner sends a keep-warm ping to the task-manager", "budget"),
    "sprint_resume_wait_min": _num(10, 2, 30, "Sprint (D-234): minutes the runner retries a resume whose "
                                   "session reset passed while the usage still reads 100%, then an error",
                                   "budget"),
    "run_start_factor": _num(1.5, 0.0, 5.0, "Run timing (D-274): a night run starts at its session window's "
                             "end - the session % it can use / measured fill rate x this factor, so it ends at "
                             "the window's end (0 = at the session-window start, as before)", "budget"),
    "window_ping": _flag(True, "Window-start ping (D-277): at a session-window start whose run starts later or is "
                         "held, while no Claude session window is open, one tiny context-free Haiku request opens "
                         "it, so the session windows line up with the schedule", "budget"),
    # --- automation
    # --- compaction of long-running sessions (D-144, D-191, D-214; design §5.5)
    "compaction_enabled": _flag(True, "Compaction (D-144/D-233/D-238/D-307): the watcher compacts the "
                                "task-manager (save a hand-off, /compact, inject the hand-off) when a run ends, "
                                "after 50 min idle before its prompt cache expires, and during a run at an idle "
                                "point, if its context is at or above its clearing point (compaction_threshold_tokens)", "automation"),
    "compaction_threshold_tokens": _auto_or_num(50_000, 1_000_000, "The context size from which a task-manager is "
                                                "cleared after a hand-off. auto (default): each session's own point, "
                                                "calculated from what it started with (D-608/D-701, "
                                                "compact_timing.clearing_point). A number: that many tokens for every "
                                                "project. Either stays below the size at which Claude Code "
                                                "compacts by itself (compact_timing.point_cap)", "automation"),
    "automation_paused": _flag(False, "Every runner holds new starts and continues (running sessions go "
                               "on). A runner sets it itself on any failure or timeout (D-234/D-235, "
                               "failstop.py); the owner clears it: `tasks.py automation resume`",
                               "automation", important=True),
    "automation_paused_reason": Setting("", _reason, "Why automation is paused (set with automation.set; a "
                                        "runner's failure says what failed); cleared on resume",
                                        section="automation", kind="text"),
    "ui_chat_reset_hours": _num(5, 1, 168, "Dashboard message box to the task-manager (D-178): it starts "
                              "empty again after this many hours without a new message or answer", "automation"),
    "stall_take_over_idle": _flag(True, "Dispatcher: an idle interactive process (e.g. an open terminal) "
                                  "that holds an approved stalled session is stopped so it can be continued",
                                  "automation"),
    "stall_verify_minutes": _num(15, 1, 240, "Dispatcher: alert if a continued session shows no reply within "
                                 "this many minutes", "automation"),
    "cleanup_finished_grace_minutes": _num(10, 0, 1440, "Dispatcher: the tmux session of a finished task "
                                           "(done/blocked/cancelled) is closed after it was idle this long",
                                           "automation"),
    "cleanup_idle_hours": _num(2, 0.25, 168, "Dispatcher: a tmux session it started is closed after it was "
                               "idle this long after its last turn", "automation"),
    # --- Remote Control per session category (D-269, remote_control.py): applied when a session is
    # started or resumed (ka_resume.sh --no-remote-control when off); default on = the launch before D-269
    "remote_control_task_manager": _remote_control(remote_control.TASK_MANAGER),
    "remote_control_review": _remote_control(remote_control.REVIEW),
    "remote_control_continue": _remote_control(remote_control.CONTINUE),
    "remote_control_test": _remote_control(remote_control.TEST),
    # --- app_log retention (phase 2d part 2, D-161: everything in the DB; D-130: never drop
    # usage/telemetry data -- this prunes only the app_log lines). A daily cron run of
    # `python3 store.py prune-logs` deletes rows older than the retention through actions.log_prune
    # (audited, actor runner:retention); the no-delete trigger only opens for that one transaction
    # (store.app_log_prune_gate). Log FILES are untouched (retired separately, later).
    "log_retention_days": _num(30, 1, 3650, "How many days of app_log lines (keepalive, dispatcher, "
                               "sampler, watchdog, host_exec, at_shim, runner) to keep before the daily prune "
                               "deletes them; a component in log_retention_overrides uses that instead",
                               "storage"),
    "log_retention_overrides": Setting({}, _log_retention_overrides, 'Per-component days overriding '
                               'log_retention_days (e.g. {"host_exec": 14} for the noisiest log); a '
                               'component not listed here uses log_retention_days', section="storage",
                               kind="component_days"),
    # --- the resident runner (phase 3a, runner.py; docs/phase3a_plan.md §3.2-3.5). Each job's outer
    # timeout is the setting RUNNER_TIMEOUT + <job> (minutes; D-234: a run past it is killed, recorded
    # as a timeout and fails), defaulting to its runner.JOBS entry (a test keeps both equal). A tick's
    # default is above its handler's own worst-case inner timeouts + 5 min (runner_jobs.TICK_INNER).
    "runner_timeout_stall_scan": _num(2, 0.5, 720, "Runner: minutes a stall scan may run before it is killed "
                                      "and fails (D-234)", "automation"),
    "runner_timeout_sampler": _num(20, 0.5, 720, "Runner: minutes a usage-sampler run may take before it is "
                                   "killed and fails (D-234)", "automation"),
    "runner_timeout_dispatcher": _num(25, 0.5, 720, "Runner: minutes a dispatcher pass may take before it is "
                                      "killed and fails (D-234)", "automation"),
    "runner_timeout_quickview": _num(2, 0.5, 720, "Runner: minutes a quickview export may take before it is "
                                     "killed (an alert, no pause: D-239)", "automation"),
    "runner_timeout_docs_import": _num(5, 0.5, 720, "Runner: minutes a docs import may take before it is killed "
                                       "and fails (D-234)", "automation"),
    "runner_timeout_prune_logs": _num(10, 0.5, 720, "Runner: minutes the daily log prune may take before it is "
                                      "killed and fails (D-234)", "automation"),
    "runner_timeout_prune_runs": _num(10, 0.5, 720, "Runner: minutes the daily prune of its run records may "
                                      "take before it is killed and fails (D-234)", "automation"),
    "runner_timeout_mds_refresh": _num(2, 0.5, 720, "Runner: minutes the daily refresh of the security-key list "
                                       "(FIDO metadata) may take before it is killed and fails (D-234)",
                                       "automation"),
    "runner_timeout_proposal_alert": _num(2, 0.5, 720, "Runner: minutes a proposal-alert run may take before it "
                                          "is killed and fails (D-234)", "automation"),
    # phase 5c B3: snapshot + vacuum + gzip + verify of the whole database, then the prune
    "runner_timeout_backup": _num(30, 0.5, 720, "Runner: minutes the daily database backup may take before it "
                                  "is killed and fails (D-234)", "automation"),
    # phase 5c B4: stat the WAL, `litestream ltx`, at most one checkpoint
    "runner_timeout_wal_check": _num(2, 0.5, 720, "Runner: minutes a WAL-archive check may take before it is "
                                     "killed and fails (D-234)", "automation"),
    # the kit's version, the sessions' tmux and one start of the guard (runner_jobs.TICK_HOST_CALLS)
    "runner_timeout_memory_watch": _num(8, 0.5, 720, "Runner: minutes the look at the memory guard may take before it is "
                                        "killed and fails (D-234)", "automation"),
    "runner_timeout_refusals_import": _num(2, 0.5, 720, "Runner: minutes the import of the refused permission prompts "
                                           "may take before it is killed and fails (D-234)", "automation"),
    "runner_timeout_status_snapshot": _num(2, 0.5, 720, "Runner: minutes a status-snapshot run may take before it "
                                           "is killed and fails (D-234)", "automation"),
    # phase 5b K6: the lower bound is the sum of the scheduled checks' own timeouts + 1 min
    # (hostcheck.RUN_WORST_CASE; test_runner checks it), so a check's own timeout and its clear error fire first
    "runner_timeout_host_check": _num(15, 0.5, 720, "Runner: minutes a host-check run may take before it is "
                                      "killed and fails (D-234)", "automation"),
    "host_claude_tested_version": Setting("2.1", _claude_version_prefix, "Newest Claude Code version the "
                                          "host check has been tested with, as a prefix (2.1 = any 2.1.x): a "
                                          "newer one shows as a warning on the host check (no alert)",
                                          section="automation", kind="text"),
    "host_disk_warn_gb": _num(5, 0.1, 10_000, "Host check: free space in GB (the data directory, the host's "
                              "Claude directory) below which it warns", "automation"),
    "host_disk_fail_gb": _num(1, 0.1, 10_000, "Host check: free space in GB below which it fails (an alert, "
                              "no pause: it is not a blocking check)", "automation"),
    "runner_timeout_usage_review": _num(30, 0.5, 720, "Runner: minutes a usage-review run may take before it "
                                        "is killed and fails (D-234)", "automation"),
    # an at-job's payload `timeout` (minutes, `at --timeout`) overrides it for that job (phase 3a S4)
    "runner_timeout_at": _num(30, 0.5, 720, "Runner: minutes an at-job (scheduled_jobs: the sampler's "
                              "weekly-reset samples, one-off reviews, the review chain's steps) may run before "
                              "it is killed and fails (D-234), unless the job sets its own", "automation"),
    # the lower bound is the sum of the start's own inner timeouts, the blocking host checks before it (phase 5b K6)
    # and 5 min (runner_jobs.window_start_min_timeout; test_runner checks it), so an inner timeout, with its own
    # clear error, always fires first
    "runner_timeout_window_start": _num(95, 95, 720, "Runner: minutes a session-window start may take (its "
                                        "waits for a compaction, the resume and its verification, or the "
                                        "window-start ping and its check) before it is killed and fails (D-234)",
                                        "automation"),
    # the keep-alive watcher's passes (phase 3a S6): the ticks are above their handlers' inner timeouts
    # + 1 min (runner_jobs.TICK_HOST_CALLS); an act's lower bound is the sum of its inner timeouts + 5 min
    # (runner_jobs.act_min_timeout; test_runner checks both)
    "runner_timeout_watch": _num(12, 0.5, 720, "Runner: minutes a keep-alive watch pass (limit detection, the "
                                 "plans of the last stretch, the postponed starts and the fill-up) may take "
                                 "before it is killed and fails (D-234)", "automation"),
    "runner_timeout_prompt_watch": _num(25, 0.5, 720, "Runner: minutes the look for a session standing still on a "
                                        "permission prompt (D-424) may take before it is killed and fails (D-234)",
                                        "automation"),
    "runner_timeout_run_readings": _num(18, 0.5, 720, "Runner: minutes a run reading (the usage during a run, "
                                        "D-207) may take before it is killed and fails (D-234)", "automation"),
    "runner_timeout_compaction_check": _num(15, 0.5, 720, "Runner: minutes the compaction check (D-238, and the "
                                            "long-running session check of 3c S2) may take before it is killed "
                                            "and fails (D-234)", "automation"),
    "runner_timeout_last_stretch": _num(90, 90, 720, "Runner: minutes a last-stretch slot start may take before "
                                        "it is killed and fails (D-234)", "automation"),
    "runner_timeout_deferred_start": _num(95, 95, 720, "Runner: minutes a postponed or planned session-window "
                                          "start may take (with the host checks a start postponed for a "
                                          "database problem runs first, K6) before it is killed and fails (D-234)",
                                          "automation"),
    "runner_timeout_fillup": _num(90, 90, 720, "Runner: minutes a fill-up start (D-212) may take before it is "
                                  "killed and fails (D-234)", "automation"),
    "runner_timeout_sprint": _num(90, 90, 720, "Runner: minutes a sprint's message (its start, a resume after a "
                                  "session reset, a keep-warm ping; D-403) may take before it is killed and fails "
                                  "(D-234)", "automation"),
    "runner_timeout_pace": _num(90, 90, 720, "Runner: minutes waking an idle session with its pace line (D-698) may take "
                                "before it is killed and fails (D-234)", "automation"),
    "runner_timeout_compaction": _num(65, 65, 720, "Runner: minutes a compaction (save, /compact, the hand-off "
                                      "back, D-238) may take before it is killed and fails (D-234)", "automation"),
    # phase 3b S5: a run-now request; the lower bound is its slowest kind's inner timeouts + 5 min (a
    # work_on_now continues a task-manager as a start does: runner_jobs.request_min_timeout; test_run_now)
    "runner_timeout_request": _num(90, 90, 720, "Runner: minutes a run-now request (continue a task-manager, a "
                                   "stalled session or start a review now) may take before it is killed and "
                                   "fails (D-234)", "automation"),
    "runner_timeout_inbox": _num(5, 0.5, 720, "Runner: minutes the inbox job (triage, then deliver \"now\" "
                                "messages) may take before it is killed and fails (D-234)", "automation"),
    "runner_timeout_phone_push": _num(12, 8, 720, "Runner: minutes one try of a phone message (phone_push.py) may take "
                                      "before it is killed and fails (D-234)", "automation"),
    "runner_timeout_inbox_verify": _num(0.5, 0.1, 720, "Runner: minutes the inbox_verify job (one check per "
                                        "pending post-send verification) may take before it is killed and fails "
                                        "(D-234)", "automation"),
    # at most 30: a start missed by more than 30 min is an error, never started late (D-257)
    "runner_start_catchup": _num(30, 0, 30, "Runner: a session-window start the runner missed (down at that "
                                 "time) still runs when it is back within this many minutes; a later one is "
                                 "an error that pauses automation (missed start, D-257)", "automation"),
    # D-732: who may make a project on the dashboard (permissions.may_create_project)
    "project_create_by": Setting("owners", _choice(("owners", "managers")), "Who may create a project: only owners, "
                                 "or managers too (a manager who creates one is its manager). A project whose chats "
                                 "run on the server gives its Claude access to the whole server",
                                 section="auth", kind="enum", choices=("owners", "managers")),
    "runner_runs_retention_days": _num(30, 1, 3650, "Runner: days of run records (runner_runs) kept before the "
                                       "runner's daily prune deletes them", "storage"),
    # --- backup / restore (phase 5c, docs/phase5c_plan.md; backup.py). Read from the RESTORED database
    # by install.restored, so it is the value the install had when the backup was made.
    "restore_starts_paused": _flag(True, "A restored install starts with automation paused (D-173) and the "
                                   "reason \"restored from a backup of <time>: check and resume\"",
                                   "storage"),
    # --- scheduled backups (phase 5c B3, D-287; backup.py, the runner's `backup` job): when the daily job runs
    # (UTC), how many of the newest bundles are kept beyond the protected floor (the latest daily and the 2
    # latest weekly ones are always kept and never overwritten, whatever this says), and which weekday's first
    # run is the weekly one.
    "backup_time": Setting("03:40", _clock, "UTC time (HH:MM) the runner makes the daily database backup "
                           "(takes effect within a minute; a time already past today means the next backup is tomorrow, "
                           "at the new time)", section="storage", kind="text"),
    "backup_keep": _int(14, 0, 3650, "How many of the newest scheduled backups are kept; older ones are deleted "
                        "after each new, verified one. The latest daily and the 2 latest weekly backups are "
                        "always kept, whatever this says (D-287)", "storage"),
    "backup_weekly_day": Setting("sun", _choice(BACKUP_WEEKDAYS), "Weekday whose first backup of the week is also "
                                 "a weekly one (the 2 latest weekly backups are never deleted)",
                                 section="storage", kind="enum", choices=BACKUP_WEEKDAYS),
    # --- the WAL archive (phase 5c B4, D-175; backup.py wal-run / wal-check, the runner's Litestream child and its
    # `wal_check` job): the retention takes effect at the next start of the runner (the Litestream config is
    # generated once per start); the others are read by every check. A failed check is only logged; the owner
    # hears of it (one alert and the red banner, never a pause) after db_wal_alert_after_checks in a row (D-366).
    "db_wal_retention_days": _int(7, 1, 30, "Days of database changes the WAL archive keeps: the database can be "
                                  "rolled back to any moment of at least this long a window (the archive is the "
                                  "snapshots plus the compressed changes since; takes effect when the runner "
                                  "restarts); 7 days need about 1.3-1.6 GB of disk at today's database size "
                                  "(D-175, D-349)", "storage"),
    "db_wal_max_mb": _int(128, 64, 4096, "Size in MB of the database's WAL file past which the runner's check "
                          "checkpoints it itself (Litestream normally does, at 32 MB) and counts a failed check: "
                          "the archive then has a gap until Litestream takes its next snapshot", "storage"),
    "db_wal_archive_max_mb": _int(2048, 128, 1_048_576, "Size in MB of the WAL archive past which the runner's check "
                                  "counts a failed check (the archive grows with the retention; this is the budget: "
                                  "7 days at today's database size need about 1.3-1.6 GB)",
                                  "storage"),
    "db_wal_min_free_mb": _int(1024, 64, 1_048_576, "Free MB the data volume must keep: below it the runner's check "
                               "counts a failed check before the WAL archive and the database fill the disk", "storage"),
    "db_wal_lag_alert_s": _int(120, 30, 3600, "Seconds a committed change may wait for the WAL archive before the "
                               "check counts a failed check (Litestream normally copies it within 1-2 s)", "storage"),
    "db_wal_alert_after_checks": _int(3, 1, 60, "How many checks of the continuous database backup (the WAL "
                                      "archive, one per minute) must fail in a row before the owner is told: one "
                                      "alert and the red banner on the dashboards, which goes away by itself at the "
                                      "next good check. Fewer failures are only logged. Automation is never paused "
                                      "for it (D-366, D-350)", "storage"),
    # --- auth (design §9.5, D-162: secure defaults that stay out of the way; dashboard/sessions.py and the
    # login of phase 6a W6 read them). Owner-only like every setting; changing one is a high-impact write
    # (step-up from 6b).
    "auth_idle_timeout_min": _int(30, 5, 480, "Dashboard: minutes without a request after which a browser "
                                  "session ends and the user signs in again", "auth"),
    "auth_absolute_lifetime_h": _int(12, 1, 168, "Dashboard: hours one login lasts at most, active or not",
                                     "auth"),
    "auth_remember_device_days": _int(7, 0, 90, "Dashboard: days a remembered device lets a password login skip "
                                      "the second factor (never the first factor, never a step-up); 0 = off "
                                      "(D-179)", "auth"),
    "auth_reauth_window_min": _int(10, 1, 60, "Dashboard: minutes after a full sign-in within which high-impact "
                                   "changes need no new authentication (step-up)", "auth"),
    "auth_max_sessions_per_user": _int(10, 1, 50, "Dashboard: browser sessions one user may have at once; a new "
                                       "login ends the oldest", "auth"),
    "auth_mds_max_age_days": _int(30, 7, 90, "Dashboard: days since the last successful check of the security-key "
                                  "list (FIDO metadata) after which a security key alone no longer signs in", "auth"),
    "auth_login_rate": Setting({"account_failures": 5, "ip_failures": 20, "window_min": 15}, _login_rate,
                               "Dashboard: failed sign-ins allowed per account and per client address within "
                               "window_min minutes before exponential backoff (repeated failures alert)",
                               section="auth", kind="login_rate"),
    "auth_trusted_proxies": Setting([], _address_ranges,
                                    "Dashboard: addresses or ranges of the reverse proxies in front of it; only a "
                                    "request from one of them may name the client's address (X-Forwarded-For)",
                                    section="auth", kind="address_ranges"),
    # --- sign-in through an OIDC provider (phase 6b P5, §3.6): written only by auth.oidc_configure, so that every
    # change went through the discovery check and one place says who may (permissions.OIDC_CONFIG_HUMAN_ONLY)
    "auth_oidc_enabled": Setting(False, _bool, "Dashboard: offer sign-in through your OpenID Connect provider (for "
                                 "example Authelia or Authentik). Its answer alone signs a person in: AFClaude does "
                                 "not check which second factor the provider asked for, so make sure it asks for one",
                                 section="auth", kind="boolean", readonly=True),
    "auth_oidc_issuer": Setting("", _oidc_issuer, "OpenID Connect: the provider's issuer URL (https), where its "
                                "discovery document is found", section="auth", kind="text", readonly=True),
    "auth_oidc_client_id": Setting("", _oidc_text(200), "OpenID Connect: the client id the provider gave AFClaude",
                                   section="auth", kind="text", readonly=True),
    OIDC_SECRET_KEY: Setting(False, _oidc_secret, "OpenID Connect: the client secret the provider gave AFClaude. "
                             "Write-only and stored encrypted: only whether one is set is ever shown",
                             section="auth", kind="secret", readonly=True),
    "auth_oidc_label": Setting("Single sign-on", _oidc_text(40, required=True),
                               "OpenID Connect: the name on the login page's button for this provider",
                               section="auth", kind="text", readonly=True),
    "auth_oidc_scopes": Setting("openid profile email groups", _oidc_scopes, "OpenID Connect: the scopes asked "
                                "from the provider, space-separated; openid is needed", section="auth", kind="text",
                                readonly=True),
    "auth_oidc_groups_claim": Setting("groups", _oidc_text(100, required=True), "OpenID Connect: the claim of the "
                                      "ID token or userinfo that lists a person's groups", section="auth",
                                      kind="text", readonly=True),
    "auth_oidc_group_map": Setting([], _oidc_group_map, "OpenID Connect: which provider group gives which role (a "
                                   "list of {group, grant}; grant is \"owner\" or project:<name>:viewer|editor|"
                                   "manager), recomputed at every sign-in. No matching group = an account with no "
                                   "access. A group mapped to owner gives its members every right",
                                   section="auth", kind="group_map", readonly=True),
    # written only by auth.oidc_configure (the lock) and auth.sso_only_off (the server's way back, D-293)
    "auth_sign_in_ways": Setting("all", _choice(("all", "sso")), "Dashboard: which ways to sign in are allowed: "
                                 "every way, or only through your sign-in provider (single sign-on). On the server, "
                                 "`afclaude admin sso-only off` switches it back to every way",
                                 section="auth", kind="enum", choices=("all", "sso"), readonly=True),
    "auth_oidc_backchannel_logout": Setting(True, _bool, "OpenID Connect: end a person's sessions when the provider "
                                            "tells AFClaude they signed out there (back-channel logout)",
                                            section="auth", kind="boolean", readonly=True),
    # --- host (phase 6a W7 / 5d; design §10.4, D-229). 5d's X3 (not built) adds working_root and the
    # rest of this section's settings; it reuses this key rather than redefining it.
    # phase 5a A4 (§3.7): the proposal_alert tick tells the owner once about a proposal the task-manager has not
    # decided after this many hours
    "proposal_alert_hours": _num(24, 1, 720, "Hours an agent proposal may wait for the task-manager's review "
                                             "before the owner is alerted (once per proposal)", "automation"),
    "claude_plan": Setting(CLAUDE_PLAN_UNSET, _choice(CLAUDE_PLANS),
                           "The owner's Claude subscription plan, asked once at first startup (D-229); "
                           "\"unset\" until the wizard's step is done (it must get a real choice, never "
                           "leave this as \"unset\") so AFClaude can adjust plan-dependent numbers (weekly "
                           "limit, session length, available models); changing it later does not retune "
                           "those on its own, a measured value always wins where one exists",
                           section="host", kind="enum", choices=CLAUDE_PLANS),
    "working_root": Setting(None, _working_root,
                            "AFClaude's working folder on the host (D-187): every session it runs has its cwd under "
                            "it. No default, chosen at setup or at a restore; no session starts while it is unset. "
                            "An absolute, normalised path that is not `/`, a home dir, the data dir or inside "
                            "another configured root; once set it changes only by a move (design 11.5)",
                            section="host", kind="path"),
    "working_root_origin": Setting(None, _origin, "How working_root was set: setup, restore, or legacy (this "
                                   "install's own launch root, recorded by the deploy step until the move to a "
                                   "dedicated root); read-only", section="host", kind="enum",
                                   choices=workroot.ORIGINS, readonly=True),
    "claude_config_mode": Setting(workroot.MODE_SEPARATE, _config_mode,
                                  "Claude config dir of AFClaude's sessions (D-173): \"separate\" = its own dir "
                                  "under the working root, \"shared\" = the default ~/.claude (the fallback, and "
                                  "this install's mode until its move); applies at a session's next start",
                                  section="host", kind="enum", choices=workroot.MODES),
    "claude_transcript_retention_days": _int(90, 30, 3650, "Days Claude Code keeps AFClaude's transcripts "
                                             "(cleanupPeriodDays of its own config dir's settings.json, default "
                                             "30): long enough that a task-manager can always be resumed", "host"),
    # --- the memory guard (D-659, D-663; docs/memory_protection_plan.md): the runner's memory_watch job writes them into the
    # guard's limits file. The lowest values still let node, the type check and a session's tool servers run; a floor above a
    # quarter of the memory would end commands on a host that is only busy.
    "memory_session_mb": Setting("auto", _memory_limit(1024, 1), "Memory in MB the commands of one AFClaude session may use "
                                 "together before the biggest is ended; \"auto\" = a quarter of the host's memory, at least 2048. "
                                 "One command gets three quarters of it, in sessions that start afterwards",
                                 section="host", kind="auto|number", bounds=(1024, MEMORY_MB_MAX)),
    "memory_total_mb": Setting("auto", _memory_limit(1024, 1), "Memory in MB the commands of all AFClaude sessions may use "
                               "together before the biggest is ended; \"auto\" = half of the host's memory",
                               section="host", kind="auto|number", bounds=(1024, MEMORY_MB_MAX)),
    "memory_floor_mb": Setting("auto", _memory_limit(256, 4), "Free memory in MB the host always keeps: below it the biggest "
                               "command of an AFClaude session is ended, whatever its size; \"auto\" = an eighth of the host's "
                               "memory, at most a quarter", section="host", kind="auto|number", bounds=(256, MEMORY_MB_MAX // 4)),
    "memory_procs": Setting("auto", _memory_procs(100, 10_000), "Processes the commands of one AFClaude session may run at once "
                            "before the command with the most is ended; \"auto\" = 500", section="host", kind="auto|number",
                            bounds=(100, 10_000)),
    "owner_session_continuation": _flag(True, "The owner's approved stalled sessions keep being resumed with the "
                                        "default Claude dir while AFClaude's sessions use their own (F2)",
                                        "host"),
}
RUNNER_TIMEOUT = "runner_timeout_"


def _setting_spec(key: str) -> Setting:
    s = SETTINGS.get(key)
    if s is None:
        raise ValueError(f"unknown setting {key!r} (known: {', '.join(SETTINGS)})")
    return s


def get_setting(conn: sqlite3.Connection | None, key: str) -> Any:
    """The effective value: the saved one, else the code default."""
    spec = _setting_spec(key)
    row = store.get_setting_row(conn, key) if conn is not None else None
    return copy.deepcopy(row["value"]) if row and row["value"] is not None else spec.default()


def effective_setting(conn: sqlite3.Connection | None, key: str) -> tuple[Any, str]:
    """What a runner uses (afclaude_config.setting): -> (value, source). The saved value is
    checked again (a row written around actions.py, or by a newer version with other rules,
    must not steer a runner): source "db"; no row = "default"; a saved value that fails the
    check = the code default with source "invalid: <why>"."""
    spec = _setting_spec(key)
    row = store.get_setting_row(conn, key) if conn is not None else None
    if not row or row["value"] is None:
        return spec.default(), "default"
    try:
        return spec.check(copy.deepcopy(row["value"]), conn), "db"
    except ValueError as e:
        return spec.default(), f"invalid: {e}"


LAUNCH_SETTINGS = ("working_root", "working_root_origin", "claude_config_mode", "owner_session_continuation")


def launch_plan(conn: sqlite3.Connection, kind: str | None, cwd: str | None, *, row_config_dir: str | None = None,
                bridge_readers: bool = True, for_validation: bool = False) -> workroot.LaunchPlan:
    """Where a launch runs (workroot.launch_plan) from this database's settings: the working root, the Claude config
    dir and the cwd. Every launch asks (keepalive.fire, the host check's end-to-end session): WorkingRootUnset
    while no root is chosen, WorkingRootError for any other launch that does not add up, and for a saved
    setting that fails its own check (never the code default in its place, D-235). `for_validation`: only for the
    test session of validation part B item 7, which the setup gate lets through before the setup is finished
    (setupstate.gate)."""
    values: dict[str, Any] = {}
    for k in LAUNCH_SETTINGS:
        v, source = effective_setting(conn, k)
        if source.startswith("invalid"):
            raise workroot.WorkingRootError(f"the saved setting {k} is {source}")
        values[k] = v
    place = workroot.launch_plan(values, kind, cwd, row_config_dir=row_config_dir, bridge_readers=bridge_readers)
    if values["working_root_origin"] == workroot.ORIGIN_LEGACY:
        return place                    # an install that predates the setup: no record read, so a damaged one can't block it
    why = setupstate.gate(setup_state(conn), values["working_root_origin"], for_validation=for_validation)
    if why is not None:                 # phase 5d X3: a new or restored install starts nothing before its setup is done
        raise workroot.SetupUnfinished(why)
    return place


def settings(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """{key: {value, default, source: db|default, version, updated_at, updated_by, section,
    type, important, doc, (min, max | choices)}}."""
    rows = store.setting_rows(conn)
    out: dict[str, dict[str, Any]] = {}
    for k, spec in SETTINGS.items():
        r = rows.get(k)
        saved = r is not None and r["value"] is not None
        out[k] = {"value": r["value"] if r is not None and saved else spec.default(), "default": spec.default(),
                  "source": "db" if saved else "default", "version": r["version"] if r else 0,
                  "updated_at": r["updated_at"] if r else None, "updated_by": r["updated_by"] if r else None,
                  **spec.describe()}
    if store.get_oidc_client_secret(conn) is not None:      # write-only: only whether one is set
        out[OIDC_SECRET_KEY].update(value=True, source="db")
    return out


def _setting_view(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    r = store.get_setting_row(conn, key)
    return {"key": key, "value": get_setting(conn, key), "version": r["version"] if r else 0,
            "source": "db" if r and r["value"] is not None else "default"}


def _write_setting(conn: sqlite3.Connection, ctx: Ctx, key: str, value: Any, version: Any) -> Result:
    """value None = reset to the default. A read-only setting is refused (its own action writes it), a chosen working
    root is not reset (a move), and the first choice of a working root writes its origin `setup` with it. -> Result."""
    spec = _setting_spec(key)
    if spec.readonly:
        raise ValueError(f"{key} is read-only: it is written by the action that owns it")
    row = store.get_setting_row(conn, key)
    _check_version(row, version, f"setting {key}")
    if key == "working_root" and value is None and row is not None and row["value"] is not None:
        raise ValueError("working_root: a chosen working root is not reset: changing it is a move with a path map "
                         "(design 11.5)")
    if value is not None:
        try:
            value = spec.check(value, conn)
        except ValueError as e:
            raise ValueError(f"{key}: {e}") from None
    old = row["value"] if row else None
    if old == value:
        return Result(_setting_view(conn, key), key, {"value": old}, {"value": value}, changed=False)
    if key == "automation_paused" and not (value if value is not None else spec.default()):
        _require_setup_for_resume(conn)       # a resume by any path passes both checks; only automation.set takes `force`
        _require_validation_for_resume(conn)
    store.put_setting(conn, key, value, ctx.actor)
    if key == "working_root":                 # the setup's choice (a restore or the legacy step writes its own origin)
        store.put_setting(conn, "working_root_origin", workroot.ORIGIN_SETUP, ctx.actor)
    return Result(_setting_view(conn, key), key, {"value": old}, {"value": value})


@action("setting.set", "setting")
def setting_set(conn: sqlite3.Connection, ctx: Ctx, key: Any, value: Any, version: Any = None) -> Result:
    if value is None:
        raise ValueError("value must not be null (use setting.reset)")
    return _write_setting(conn, ctx, key, value, version)


@action("setting.reset", "setting")
def setting_reset(conn: sqlite3.Connection, ctx: Ctx, key: Any, version: Any = None) -> Result:
    return _write_setting(conn, ctx, key, None, version)


@action("setting.import", "setting")
def setting_import(conn: sqlite3.Connection, ctx: Ctx, source: Any, values: Any, notes: Any = None) -> Result:
    """The one-time import of the file tunables (phase 2a, D-146; afclaude_config does it on
    first use, actor runner:import). values {setting key: value} from the file `source`;
    notes {file key: text} for what the file had but is not imported (obsolete, invalid,
    renamed), kept in the audit row so nothing is lost silently. Per key: a value that fails
    the check is not imported (noted); a key the DB already saved keeps its saved value (the
    DB wins); a value equal to the code default is not saved (it stays the default and follows
    later default changes). One transaction, one audit row (target = source).
    -> {source, imported, kept, default, notes}."""
    src = store._text(source, "source", required=True)
    if not isinstance(values, dict):
        raise ValueError("values must be an object {setting key: value}")
    if notes is not None and (not isinstance(notes, dict)
                              or not all(isinstance(k, str) and isinstance(t, str) for k, t in notes.items())):
        raise ValueError("notes must be an object {file key: text}")
    for k in values:
        _setting_spec(k)
    imported: dict[str, Any] = {}
    kept: dict[str, Any] = {}
    same: list[str] = []
    out_notes: dict[str, str] = dict(notes or {})
    for k, v in values.items():
        spec = SETTINGS[k]
        if spec.readonly or k == "working_root":      # the working root has its own steps (setup, restore, the legacy step)
            out_notes[k] = "not imported: read-only, written only by the action that owns it"
            continue
        try:
            v = spec.check(v, conn)
        except ValueError as e:
            out_notes[k] = f"not imported, invalid: {e}"
            continue
        row = store.get_setting_row(conn, k)
        if row is not None and row["value"] is not None:
            kept[k] = row["value"]
        elif v == spec.default():
            same.append(k)
        else:
            store.put_setting(conn, k, v, ctx.actor)
            imported[k] = v
    result = {"source": src, "imported": imported, "kept": kept, "default": same, "notes": out_notes}
    changed = bool(imported or kept or same or out_notes)
    before = {"settings": {k: None for k in imported}}
    after = {"settings": imported, "kept": kept or None, "default": same or None, "notes": out_notes or None}
    return Result(result, src, before, after, changed=changed)


# The week full by a set date, with a reserve (D-681, D-682; docs/full_by_date_design.md): one settings row outside
# SETTINGS (setting.set can't write it), read by afclaude_config.week_goal(). goal.set / goal.clear are the owner's; the
# runner stores a moved weekly reset (goal.moved) and clears a goal whose week is over (keepalive.week_goal_tick).
WEEK_GOAL_KEY = "week_goal"


def week_goal_row(conn: sqlite3.Connection) -> Optional[dict[str, Any]]:
    """The stored goal (week_goal.parse reads it), None without one."""
    row = store.get_setting_row(conn, WEEK_GOAL_KEY)
    value = row["value"] if row is not None else None
    return copy.deepcopy(value) if value is not None else None


@action("goal.set", "setting")
def goal_set(conn: sqlite3.Connection, ctx: Ctx, at: Any, kind: Any, weekly_reset: Any = None, week_pct: Any = None,
             read_at: Any = None, reserve: Any = 0, unit: Any = "pct", ratio: Any = None) -> Result:
    """The running week is to be full by `at` (ISO time; kind: promo_ends | full_by, how it was given), `reserve`
    (unit pct = weekly %, sessions = full session windows; ratio = the measured weekly % per session %, needed for
    sessions) stays free until the reset. week_pct, weekly_reset, read_at: the usage reading it is set on, required
    (never set blind, D-235). Set again = replaced. -> the stored row + "warnings"."""
    g, warnings = week_goal.check(at=at, kind=kind, reserve=reserve, unit=unit, weekly_reset=weekly_reset,
                                  week_pct=week_pct, read_at=read_at, ratio=ratio,
                                  top=float(get_setting(conn, "last_stretch_target_pct")), now=datetime.now(week_goal.UTC))
    before, after = week_goal_row(conn), week_goal.to_row(g)
    store.put_setting(conn, WEEK_GOAL_KEY, after, ctx.actor)
    return Result(dict(after, warnings=warnings), WEEK_GOAL_KEY, before, after)


@action("goal.moved", "setting")
def goal_moved(conn: sqlite3.Connection, ctx: Ctx, set_at: Any, weekly_reset: Any) -> Result:
    """The week's reset moved while the goal set at `set_at` is still for this week: its new time. The runner's step."""
    _runner_only(ctx, "goal.moved")
    before = week_goal_row(conn)
    if before is None or before.get("set_at") != set_at:
        raise store.InvalidTransition("the week goal was changed or cleared meanwhile")
    after = dict(before, cycle_reset=week_goal.reset_time(weekly_reset).isoformat())
    store.put_setting(conn, WEEK_GOAL_KEY, after, ctx.actor)
    return Result(after, WEEK_GOAL_KEY, before, after)


@action("goal.clear", "setting")
def goal_clear(conn: sqlite3.Connection, ctx: Ctx, set_at: Any = None, reason: Any = None) -> Result:
    """No goal any more: the normal rules at once. set_at (the runner's): only the goal set then, one set since stays.
    reason: why, kept in the audit row. No goal stored: a no-op. -> {"cleared": the row that was stored or None}."""
    before = week_goal_row(conn)
    if before is None or (set_at is not None and before.get("set_at") != set_at):
        return Result({"cleared": None}, WEEK_GOAL_KEY, before, before, changed=False)
    store.reset_setting(conn, WEEK_GOAL_KEY, ctx.actor)
    after = {**dict.fromkeys(before), **({"cleared": _reason(reason)} if reason else {})}
    return Result({"cleared": before}, WEEK_GOAL_KEY, before, after)


@action("automation.set", "setting")
def automation_set(conn: sqlite3.Connection, ctx: Ctx, paused: Any, reason: Any = None, force: Any = False) -> Result:
    """Pause / resume every runner (idempotent). Running sessions keep running. A pause records
    `reason` (why: a runner's failure, D-234/D-235; None keeps the current one); a resume clears
    it. One audit row with both values. A restored or moved install is not resumed before its setup is finished
    (resume_blocked_by_setup; `force` does not lift that). A restored install (meta.restore_record) is not resumed before
    its post-restore validation passed parts a and b (validation_pending; phase 5d X6, docs/phase5d_plan.md §3.6): refused with the pending
    items named, unless a person (host owner, user or machine user: the actor's principal, not the autonomy flag) passes `force`,
    which also lifts a damaged restore or validation record (named in the audit row).
    -> the automation_paused view + "reason"."""
    p = _bool(paused)
    override: str | None = None            # what a person's `force` lifted: the audit row says so
    if not p:
        _require_setup_for_resume(conn)
        # `force` counts for a person (the host owner, a user, a machine user), never for an agent: the actor's principal decides
        forced = _bool(force) and not ctx.autonomous and roles.parse_actor(ctx.actor).kind in ("host", "user", "machine")
        override = _require_validation_for_resume(conn, forced)
    r = (_reason(reason) if reason is not None else None) if p else ""
    keys = ("automation_paused", "automation_paused_reason")
    rows = {k: store.get_setting_row(conn, k) for k in keys}
    old = {k: (row["value"] if row else None) for k, row in rows.items()}
    new = {"automation_paused": p,
           "automation_paused_reason": old["automation_paused_reason"] if r is None else (r or None)}
    for k in keys:
        if new[k] != old[k]:
            store.put_setting(conn, k, new[k], ctx.actor)
    view = dict(_setting_view(conn, "automation_paused"), reason=get_setting(conn, "automation_paused_reason"))
    after: dict[str, Any] = {"value": new["automation_paused"], "reason": new["automation_paused_reason"]}
    if override is not None:
        after["forced_unvalidated"] = override[:300]
    return Result(view, "automation_paused", {"value": old["automation_paused"], "reason": old["automation_paused_reason"]}, after)


@action("automation.set_project", "project")
def automation_set_project(conn: sqlite3.Connection, ctx: Ctx, project: Any, paused: Any, reason: Any = None) -> Result:
    """Pause / resume one project's automation (D-244; idempotent): its runner checks hold while it
    is set, on top of the install-wide automation.set. project: id, name or directory. A pause
    records `reason` (None keeps the current one); a resume clears it. -> {project, name, paused,
    reason, version, updated_at, updated_by}."""
    pr = _project(conn, project)
    p = _bool(paused)
    r = (_reason(reason) if reason is not None else None) if p else ""
    row = store.get_project_pause(conn, pr["id"])
    old = {"paused": row["paused"] if row else None, "reason": row["reason"] if row else None}
    new_reason: str | None = old["reason"] if r is None else (r or None)
    new = {"paused": p, "reason": new_reason}
    if row is None and not p:
        cur = None                                  # never paused: a resume changes nothing
    elif new != old:
        cur = store.put_project_pause(conn, pr["id"], p, new_reason, ctx.actor)
    else:
        cur = row
    view = {"project": pr["id"], "name": pr["name"], "paused": bool(cur and cur["paused"]),
            "reason": cur["reason"] if cur else None, "version": cur["version"] if cur else 0,
            "updated_at": cur["updated_at"] if cur else None, "updated_by": cur["updated_by"] if cur else None}
    return Result(view, pr["id"], old, new if cur is not None else old)


# ---------------------------------------------------------------- installation identity (phase 5c)

RESTORE_SOURCE_KEYS = ("install_id", "install_epoch", "created_at", "app_version", "schema_version",
                       "bundle_sha256", "kind")


def install_epoch(conn: sqlite3.Connection) -> int:
    """meta.install_epoch (absent = 0): bumped by every restore (install.restored), so the bundles
    and processes of the install before it can be told apart from the one after it."""
    raw = store.get_meta(conn, "install_epoch")
    if raw is None:
        return 0
    if not raw.isdigit():
        raise ValueError(f"meta.install_epoch is not a non-negative integer: {raw!r}")
    return int(raw)


def _restore_source(source: Any) -> dict[str, Any]:
    """The bundle a restore came from (backup.py's manifest summary): exactly RESTORE_SOURCE_KEYS."""
    if not isinstance(source, dict) or set(source) != set(RESTORE_SOURCE_KEYS):
        raise ValueError(f"source must be an object with exactly {', '.join(RESTORE_SOURCE_KEYS)}")
    for k in ("install_id", "created_at", "bundle_sha256", "kind"):
        if not isinstance(source[k], str) or not source[k] or len(source[k]) > 200:
            raise ValueError(f"source.{k} must be a non-empty string")
    for k in ("install_epoch", "schema_version"):
        if isinstance(source[k], bool) or not isinstance(source[k], int) or source[k] < 0:
            raise ValueError(f"source.{k} must be a non-negative integer")
    if source["app_version"] is not None and not isinstance(source["app_version"], str):
        raise ValueError("source.app_version must be a string or null")
    return dict(source)


@action("install.stamp", "install")
def install_stamp(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """Give a database that predates the install marker its meta.install_id (store.init stamps one
    only on a brand-new database; backup.py refuses to bundle a database without one). A one-off:
    a database that already has an id is a ValueError, never re-stamped. -> {install_id}."""
    have = store.get_meta(conn, "install_id")
    if have is not None:
        raise ValueError(f"this database already has install_id {have}: nothing to stamp")
    iid = uuid.uuid4().hex
    store.set_meta(conn, "install_id", iid)
    store.set_meta(conn, "install_stamped_at", store.now_iso())
    return Result({"install_id": iid}, iid, {"install_id": None}, {"install_id": iid})


LEGACY_ROOT_KEYS = ("working_root", "claude_config_mode", "working_root_origin")


@action("install.legacy_root", "install")
def install_legacy_root(conn: sqlite3.Connection, ctx: Ctx, root: Any) -> Result:
    """The deploy step of phase 5d X1 (docs/phase5d_plan.md §0): record this install's current launch root (what
    ka_resume.sh and the host kit's root name today) as its working root, so D-187's "no default" is met by an
    explicit value: working_root = `root`, claude_config_mode = shared, working_root_origin = legacy (the marker
    that lets the legacy root through the launch check; the host check warns on it until the move replaces it).
    A working root that setup or a restore chose is never overwritten (a Conflict); the same call again is a
    no-op. -> the three values."""
    root = workroot.check_root(root)
    before = {k: get_setting(conn, k) for k in LEGACY_ROOT_KEYS}
    if before["working_root"] is not None and (before["working_root"] != root
                                                 or before["working_root_origin"] != workroot.ORIGIN_LEGACY):
        raise Conflict(f"working_root is already {before['working_root']!r} (origin {before['working_root_origin']!r}): "
                       "the legacy root is recorded only on an install that has none", current=before)
    after = {"working_root": root, "claude_config_mode": workroot.MODE_SHARED,
             "working_root_origin": workroot.ORIGIN_LEGACY}
    for k, v in after.items():
        if before[k] != v:
            store.put_setting(conn, k, v, ctx.actor)
    return Result(after, root, before, after, changed=before != after)


CLAUDE_CONFIG_META = "claude_config"
CLAUDE_CONFIG_KEYS = ("applied_at", "config_dir", "config_id", "root", "root_index", "spec_sha256", "files", "hooks",
                      "hooks_root_index")
CLAUDE_CONFIG_HOOK_KEYS = ("name", "source", "sha256", "copied_at")
_SHA256 = re.compile(r"^[0-9a-f]{64}\Z")


def claude_config_record(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """meta.claude_config (phase 5d X2): what the last provisioning of AFClaude's own Claude config dir applied (the
    sha256 of every file it wrote, the copies of the owner's guard hooks with their source and checksum); None before
    the first. A value that is not that object is a ValueError (D-235), never an empty answer."""
    raw = store.get_meta(conn, CLAUDE_CONFIG_META)
    if raw is None:
        return None
    try:
        rec = json.loads(raw)
    except ValueError:
        rec = None
    if not isinstance(rec, dict) or set(rec) != set(CLAUDE_CONFIG_KEYS):
        raise ValueError(f"meta.{CLAUDE_CONFIG_META} is not the record install.claude_config writes")
    return rec


def _claude_config_record(rec: Any) -> dict[str, Any]:
    if not isinstance(rec, dict) or set(rec) != set(CLAUDE_CONFIG_KEYS):
        raise ValueError(f"record must be an object with exactly {', '.join(CLAUDE_CONFIG_KEYS)}")
    for k in ("applied_at", "config_dir", "config_id", "root"):
        if not isinstance(rec[k], str) or not rec[k] or len(rec[k]) > 4096:
            raise ValueError(f"record.{k} must be a non-empty string")
    for k in ("root_index", "hooks_root_index"):
        if isinstance(rec[k], bool) or not isinstance(rec[k], int) or rec[k] < 0:
            raise ValueError(f"record.{k} must be a non-negative integer")
    if not isinstance(rec["spec_sha256"], str) or not _SHA256.match(rec["spec_sha256"]):
        raise ValueError("record.spec_sha256 must be a sha256 hex digest")
    files = rec["files"]
    if not isinstance(files, dict) or not files or not all(
            isinstance(k, str) and k and isinstance(v, str) and _SHA256.match(v) for k, v in files.items()):
        raise ValueError("record.files must map each written path to its sha256")
    hooks = rec["hooks"]
    if not isinstance(hooks, list) or not hooks:
        raise ValueError("record.hooks must list the copied guard hooks (D-296)")
    for h in hooks:
        if not isinstance(h, dict) or set(h) != set(CLAUDE_CONFIG_HOOK_KEYS) or not all(
                isinstance(h[k], str) and h[k] for k in CLAUDE_CONFIG_HOOK_KEYS) or not _SHA256.match(h["sha256"]):
            raise ValueError(f"every hook needs exactly {', '.join(CLAUDE_CONFIG_HOOK_KEYS)} (sha256 a digest)")
    return dict(rec)


@action("install.claude_config", "install")
def install_claude_config(conn: sqlite3.Connection, ctx: Ctx, record: Any) -> Result:
    """Record what the provisioning of AFClaude's own Claude config dir applied (claudehome.py, phase 5d X2, D-296): the
    spec's checksum, every file's sha256 and each copied guard hook with its source path, checksum and copy time, in
    meta.claude_config; the host check compares the owner's originals and the files on the host with it (drift = warn).
    The same record again is a no-op. -> the record."""
    rec = _claude_config_record(record)
    before = claude_config_record(conn)
    if before != rec:
        store.set_meta(conn, CLAUDE_CONFIG_META, json.dumps(rec, sort_keys=True))
    return Result(rec, CLAUDE_CONFIG_META, before, rec, changed=before != rec)


def setup_state(conn: sqlite3.Connection) -> dict[str, Any]:
    """meta.setup_state (phase 5d X3, setupstate.py) as it stands for this database: the steps done so far; empty when
    there is no record or it is another install's or epoch's. A damaged record is a ValueError (D-235)."""
    return setupstate.parse(store.get_meta(conn, setupstate.META_KEY), store.get_meta(conn, "install_id"),
                            install_epoch(conn))


def setup_pending(conn: sqlite3.Connection) -> Optional[str]:
    """setupstate.pending for this database (the runner's check before it starts a job): the next step of a new install's
    setup never finished, else None (always None for a restored or moved install). A damaged record or an invalid
    working_root_origin is a ValueError (D-235)."""
    origin, source = effective_setting(conn, "working_root_origin")
    if source.startswith("invalid"):
        raise ValueError(f"the saved setting working_root_origin is {source}")
    return setupstate.pending(store.get_meta(conn, setupstate.META_KEY), store.get_meta(conn, "install_id"),
                              install_epoch(conn), origin, store.get_meta(conn, "restored_from") is not None)


def resume_blocked_by_setup(conn: sqlite3.Connection) -> Optional[str]:
    """Why a restored or moved install may not be resumed: its setup is not finished, so the launch check
    (setupstate.gate) refuses every session and the next start would only fail; or None: never restored (a new
    install's runner waits by itself, setup_pending), the legacy root, or a finished setup. A damaged record or an
    invalid working_root_origin is a ValueError (D-235)."""
    if store.get_meta(conn, "restored_from") is None:
        return None
    origin, source = effective_setting(conn, "working_root_origin")
    if source.startswith("invalid"):
        raise ValueError(f"the saved setting working_root_origin is {source}")
    if origin == workroot.ORIGIN_LEGACY:
        return None                     # as launch_plan: no record read, so a damaged one can't block it
    rec = setup_state(conn)
    if setupstate.gate(rec, origin) is None:
        return None
    return (f"the setup of this restored install is not finished (next: "
            f"{setupstate.STEP_WORDS[setupstate.next_step(rec) or 'finish']}): run `afclaude setup`, in the container, "
            "to finish it, then resume")


def _require_setup_for_resume(conn: sqlite3.Connection) -> None:
    """Refuse to lift the pause while resume_blocked_by_setup says why; no `force`: every start would fail anyway."""
    if not _bool(get_setting(conn, "automation_paused")):
        return
    try:
        why = resume_blocked_by_setup(conn)
    except ValueError as e:
        why = str(e)
    if why is not None:
        raise ValueError(f"automation stays paused: {why}")


def _require_validation_for_resume(conn: sqlite3.Connection, forced: bool = False) -> str | None:
    """Refuse to lift the pause of a restored install while validation_pending says why (or its record is damaged, D-235). `forced`
    (a person's --force-unvalidated) lets it through. -> what was forced (for the audit row), None when nothing was pending."""
    if store.get_meta(conn, RESTORE_RECORD_META) is None or not _bool(get_setting(conn, "automation_paused")):
        return None
    damage: ValueError | None = None
    try:
        pending = validation_pending(conn)
    except ValueError as e:
        damage, pending = e, f"the restore or validation record is damaged ({e})"
    if pending is None:
        return None
    if not forced:
        raise ValueError(f"automation stays paused: {damage or pending}. The owner can lift it anyway with "
                         "`tasks.py automation resume --force-unvalidated`") from damage
    logging.getLogger(__name__).warning("automation resumed with --force-unvalidated: %s", pending)
    return pending


@action("install.setup_step", "install")
def install_setup_step(conn: sqlite3.Connection, ctx: Ctx, step: Any, detail: Any = None) -> Result:
    """Record one step of the setup as done (docs/phase5d_plan.md §3.3; the CLI and the wizard call it after the work
    of the step): refused when the step is unknown, already done, or one before it is not done (no skipping ahead,
    D-187). `install_mode` carries the mode (new | restore); `finish` ends the setup (the gate on launches lifts, the
    install stays paused). -> {step, next, finished}."""
    if not isinstance(step, str):
        raise ValueError("step must be a string")
    if detail is None:
        detail = {}
    if not isinstance(detail, dict):
        raise ValueError("detail must be an object")
    try:
        json.dumps(detail)
    except (TypeError, ValueError):
        raise ValueError("detail must be JSON") from None
    before = setup_state(conn)
    after = setupstate.add_step(before, step, detail, store.now_iso())
    store.set_meta(conn, setupstate.META_KEY, json.dumps(after))
    nxt = setupstate.next_step(after)
    return Result({"step": step, "next": nxt, "finished": setupstate.finished(after)}, step,
                  {"next": setupstate.next_step(before)}, {"next": nxt, "detail": detail})


@action("install.working_root", "install")
def install_working_root(conn: sqlite3.Connection, ctx: Ctx, root: Any, origin: Any) -> Result:
    """The working root the setup chose (phase 5d X3, D-187): working_root = `root` with working_root_origin `setup` (a new
    install) or `restore` (the restore branch asked for it). The root passes the setting's checks; one that is already
    set to another value stays (changing it is a move with a path map, design 11.5). The same call again is a no-op.
    -> {working_root, working_root_origin}."""
    if origin not in (workroot.ORIGIN_SETUP, workroot.ORIGIN_RESTORE):
        raise ValueError(f"origin must be {workroot.ORIGIN_SETUP} or {workroot.ORIGIN_RESTORE}, got {origin!r}")
    before = {k: get_setting(conn, k) for k in ("working_root", "working_root_origin")}
    if before["working_root_origin"] == workroot.ORIGIN_LEGACY:
        raise Conflict(f"working_root is the legacy root {before['working_root']!r}: it changes only by the move "
                       "(design 11.5), not by the setup", current=before)
    root = _working_root(root, conn)
    assert root is not None
    after = {"working_root": root, "working_root_origin": origin}
    for k, v in after.items():
        if before[k] != v:
            store.put_setting(conn, k, v, ctx.actor)
    return Result(after, root, before, after, changed=before != after)


SETUP_SETTINGS = ("claude_plan", "window_tz", "claude_config_mode")      # what `afclaude setup --answers` may set (phase 5d X3b)


@action("install.setup_setting", "install")
def install_setup_setting(conn: sqlite3.Connection, ctx: Ctx, key: Any, value: Any) -> Result:
    """A setting the setup's answers file names (the Claude plan, the time zone, the config mode's own row; `afclaude setup --answers`, phase 5d X3b), written
    under an `install.*` audit action because the cut-over driver counts every other action after a restore as work a rollback would
    lose. The same checks and the same row as setting.set; only these keys. -> the setting."""
    if key not in SETUP_SETTINGS:
        raise ValueError(f"key must be one of {', '.join(SETUP_SETTINGS)}")
    if value is None:
        raise ValueError("value must not be null")
    return _write_setting(conn, ctx, str(key), value, None)


PATH_MAP_AFCLAUDE_KINDS = ("task-manager", "review", "request", "own")     # driven_sessions kinds that are AFClaude's own (export.AFCLAUDE_KINDS)
PATH_MAP_LIST_MAX = 200
RESTORE_RECORD_META = "restore_record"
RESTORE_FILES_META = "restore_files"
VALIDATION_META = "restore_validation"


def restore_record(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """meta.restore_record (phase 5d X5): what the path-map restore of this install mapped, kept and could not map; None for an
    install that was not restored with a Claude part. A value that is not a JSON object is a ValueError (D-235)."""
    raw = store.get_meta(conn, RESTORE_RECORD_META)
    if raw is None:
        return None
    try:
        rec = json.loads(raw)
    except ValueError:
        rec = None
    if not isinstance(rec, dict):
        raise ValueError(f"meta.{RESTORE_RECORD_META} is not the record install.path_map writes")
    return rec


def _map_sampler_offsets(conn: sqlite3.Connection, ctx: Ctx, transcripts: Mapping[str, Any]) -> int:
    """The usage sampler's byte offsets (runner_state sampler, by path) for the transcripts a restore copied under another
    project dir: the copy goes on where the old file's count ended, so nothing in it is counted again. The old file (still
    listed when the old install is on this host) counts as read up to the copy's size: what it held then and was not counted
    yet is counted in the copy only. -> the offsets carried over."""
    marker, n = "/.claude/projects/", 0             # usage_sampler.PROJECTS
    old = {json.loads(p)[1]: int(v) for p, v in store.state_rows(conn, "sampler").items() if json.loads(p)[0] == "offsets"}
    for base in sorted({p.partition(marker)[0] + marker for p in old}):
        for rel, (new, size) in transcripts.items():
            off = old.get(base + rel)
            for p, v in ((base + new, None if off is None else min(off, size)), (base + rel, max(off or 0, size))):
                if v is not None:
                    store.state_set(conn, "sampler", _state_json(["offsets", p]), _state_json(v), ctx.actor, ctx.via)
            n += off is not None
    return n


@action("install.path_map", "install")
def install_path_map(conn: sqlite3.Connection, ctx: Ctx, map: Any, old_root: Any, new_root: Any, new_config_dir: Any,
                     claude: Any = None, same_host: Any = True, files: Any = None, transcripts: Any = None) -> Result:
    """The DB side of a restore into a new working root (phase 5d X5, docs/phase5d_plan.md §3.5; D-187, D-165): `map`
    (pathmap.PathMap.to_json) is applied to projects.path, driven_sessions.cwd, the prompt variables' values and the settings'
    values; the config dir of AFClaude's own session kinds becomes `new_config_dir` (a `stall` row, the owner's, keeps its own);
    working_root = `new_root` (origin `restore`, claude_config_mode `separate`); meta.restore_record keeps the report: every
    mapped table, every path-like value no pair covers and every one kept on purpose, never silently (D-235), plus `claude`
    (restore_claude.py's part: the renamed project dirs, rewritten files with both checksums, spec-owned members not written,
    the carried differences). The new root must pass the working root's own checks and, when the bundle's old install is on this
    host (`same_host`, D-400: the caller checked host.json), may not be, hold or lie inside `old_root`. Rows of `sessions`
    (the transcript index), `scheduled_jobs.cmd` and `standing_rules.match` that name an old path are listed in `kept` (derived or
    the owner's own); `scheduled_jobs.cwd` is mapped. `files` ({kit member name: sha256}: every file the restore wrote under
    the new config dir and root) is kept in meta.restore_files for the post-restore validation (X6, the kit's `claude-verify`).
    `transcripts` ({path under projects/: [its new path there, size]}, the renamed ones) carries the usage sampler's offsets
    over (_map_sampler_offsets).
    -> {mapped, unmapped, kept, working_root}."""
    for k, v in (("old_root", old_root), ("new_root", new_root), ("new_config_dir", new_config_dir)):
        if not isinstance(v, str) or not v.startswith("/"):
            raise ValueError(f"{k} must be an absolute path")
    pm = pathmap.PathMap.from_json(map)
    if not isinstance(same_host, bool):
        raise ValueError("same_host must be true or false")
    why = pathmap.new_root_refusal(old_root, new_root, same_host)
    if why:
        raise ValueError(why)
    if new_config_dir != workroot.afclaude_config_dir(new_root):
        raise ValueError(f"the config dir must be {workroot.afclaude_config_dir(new_root)} (derived from the working root)")
    _working_root(new_root)
    if claude is not None and not isinstance(claude, dict):
        raise ValueError("claude must be an object")
    if files is not None and (not isinstance(files, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and _SHA256.match(v) for k, v in files.items())):
        raise ValueError("files must be an object of member name -> sha256")
    if transcripts is not None and (not isinstance(transcripts, dict) or not all(
            isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], int) for v in transcripts.values())):
        raise ValueError("transcripts must be an object of path -> [new path, size]")
    before = {k: get_setting(conn, k) for k in ("working_root", "working_root_origin", "claude_config_mode")}
    unmapped: list[str] = []
    kept: list[str] = []
    mapped: dict[str, Any] = {"projects": 0, "driven_sessions": 0, "prompt_vars": 0, "settings": []}
    for r in conn.execute("SELECT id, name, path FROM projects WHERE path IS NOT NULL").fetchall():
        new = pm.walk(r["path"], f"projects.path of {r['name']}", unmapped)
        if new != r["path"]:
            conn.execute("UPDATE projects SET path=? WHERE id=?", (new, r["id"]))
            mapped["projects"] += 1
    for r in conn.execute("SELECT session_id, kind, cwd, config_dir FROM driven_sessions").fetchall():
        sid = str(r["session_id"])[:8]
        if r["kind"] not in PATH_MAP_AFCLAUDE_KINDS:
            if r["cwd"] or r["config_dir"] not in (None, workroot.DEFAULT_DIR):
                kept.append(f"driven_sessions {sid} ({r['kind']}): not AFClaude's own session, cwd and config dir stay")
            continue
        cwd = pm.walk(r["cwd"], f"driven_sessions.cwd of {sid}", unmapped) if r["cwd"] else r["cwd"]
        if (cwd, r["config_dir"]) != (r["cwd"], new_config_dir):
            conn.execute("UPDATE driven_sessions SET cwd=?, config_dir=? WHERE session_id=?", (cwd, new_config_dir, r["session_id"]))
            mapped["driven_sessions"] += 1
    for r in conn.execute("SELECT project_id, name, value FROM prompt_vars WHERE value IS NOT NULL").fetchall():
        new = pm.walk(r["value"], f"prompt_vars {r['name']} of project {r['project_id']}", unmapped)
        if new != r["value"]:
            conn.execute("UPDATE prompt_vars SET value=? WHERE project_id=? AND name=?", (new, r["project_id"], r["name"]))
            mapped["prompt_vars"] += 1
    for r in conn.execute("SELECT id, cwd FROM scheduled_jobs WHERE cwd IS NOT NULL").fetchall():
        new = pm.walk(r["cwd"], f"scheduled_jobs.cwd of job {r['id']}", unmapped)
        if new != r["cwd"]:
            conn.execute("UPDATE scheduled_jobs SET cwd=? WHERE id=?", (new, r["id"]))
            mapped["scheduled_jobs"] = mapped.get("scheduled_jobs", 0) + 1
    mapped["sampler_offsets"] = _map_sampler_offsets(conn, ctx, transcripts or {})
    olds = pm.olds()
    for table, cols, why_kept in (("sessions", ("path", "project_dir", "cwd"), "the transcript index: rebuilt by the scan of the new config dir"),
                                  ("scheduled_jobs", ("cmd",), "a pending job's command line is not rewritten: look at it"),
                                  ("standing_rules", ("match",), "the owner's own rule: kept as it is")):
        for col in cols:
            n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE " + " OR ".join([f"instr({col}, ?) > 0"] * len(olds)),
                             tuple(olds)).fetchone()[0] if olds else 0
            if n:
                kept.append(f"{table}.{col}: {n} row(s) name an old path; {why_kept}")
    own = ("working_root", "working_root_origin", "claude_config_mode")
    for r in conn.execute("SELECT key, value FROM settings").fetchall():
        if r["key"] in own:
            continue
        try:
            value = json.loads(r["value"])
        except ValueError:
            raise ValueError(f"setting {r['key']} is not JSON: not mapped") from None
        new = pm.walk(value, f"setting {r['key']}", unmapped)
        if new != value:
            conn.execute("UPDATE settings SET value=?, updated_at=?, updated_by=? WHERE key=?",
                         (json.dumps(new, ensure_ascii=False), store.now_iso(), ctx.actor, r["key"]))
            mapped["settings"].append(r["key"])
    after = {"working_root": new_root, "working_root_origin": workroot.ORIGIN_RESTORE,
             "claude_config_mode": workroot.MODE_SEPARATE}
    for k, v in after.items():
        if before[k] != v:
            store.put_setting(conn, k, v, ctx.actor)
    record = {"old_root": old_root, "new_root": new_root, "new_config_dir": new_config_dir, "map": pm.to_json(),
              "mapped": mapped, "unmapped": unmapped[:PATH_MAP_LIST_MAX], "unmapped_count": len(unmapped),
              "kept": kept[:PATH_MAP_LIST_MAX], "kept_count": len(kept), "claude": claude or {},
              "recorded_at": store.now_iso()}
    store.set_meta(conn, RESTORE_RECORD_META, json.dumps(record, sort_keys=True))
    store.set_meta(conn, RESTORE_FILES_META, json.dumps(files or {}, sort_keys=True))
    return Result({"mapped": mapped, "unmapped": unmapped, "kept": kept, "working_root": new_root}, "path_map",
                  before, dict(after, mapped=mapped, unmapped=len(unmapped), kept=len(kept)))


def restore_files(conn: sqlite3.Connection) -> dict[str, str]:
    """meta.restore_files (phase 5d X6): {kit member name: sha256} of every file the path-map restore wrote under the new config
    dir and root; empty for an install that was not restored with a Claude part. A damaged value is a ValueError (D-235)."""
    raw = store.get_meta(conn, RESTORE_FILES_META)
    if raw is None:
        return {}
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in doc.items()):
        raise ValueError(f"meta.{RESTORE_FILES_META} is not the file list install.path_map writes")
    return dict(doc)


VALIDATION_PARTS = ("a", "b", "c")
VALIDATION_MUST = ("a", "b")                    # the parts that must have passed before the pause is lifted (c is the first continue's)
VALIDATION_ITEM_KEYS = ("item", "name", "ok", "detail")


def restore_validation(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """meta.restore_validation (phase 5d X6): the post-restore validation's result, {"version", "restore_recorded_at" (the restore
    record it belongs to), "parts": {a|b|c: {"ok", "at", "items": [{item, name, ok, detail}]}}}; None before the first part ran.
    A value that is not that is a ValueError (D-235)."""
    raw = store.get_meta(conn, VALIDATION_META)
    if raw is None:
        return None
    try:
        rec = json.loads(raw)
    except ValueError:
        rec = None
    if not isinstance(rec, dict) or not isinstance(rec.get("parts"), dict) or set(rec["parts"]) - set(VALIDATION_PARTS):
        raise ValueError(f"meta.{VALIDATION_META} is not the record install.validation writes")
    return rec


def validation_pending(conn: sqlite3.Connection) -> str | None:
    """Why the pause of a restored install may not be lifted yet (docs/phase5d_plan.md §3.6: it stays until validation passed and the
    owner resumed), or None: the install has no restore record (not restored with a Claude part: nothing to validate), or the
    validation of THIS restore passed its parts a and b."""
    rec = restore_record(conn)
    if rec is None:
        return None
    val = restore_validation(conn)
    if val is None or val.get("restore_recorded_at") != rec.get("recorded_at"):
        return "the post-restore validation has not run for this restore (`afclaude validate --part a`, then `--part b`)"
    bad = [p for p in VALIDATION_MUST if not (val["parts"].get(p) or {}).get("ok")]
    if not bad:
        return None
    names = []
    for p in bad:
        items = (val["parts"].get(p) or {}).get("items") or []
        failed = [f"item {i['item']} {i['name']}" for i in items if not i.get("ok")]
        names.append(f"part {p.upper()} " + (f"failed ({', '.join(failed)})" if failed else "has not run"))
    return "the post-restore validation did not pass: " + "; ".join(names)


@action("install.validation", "install")
def install_validation(conn: sqlite3.Connection, ctx: Ctx, part: Any, ok: Any, items: Any) -> Result:
    """Record one part of the post-restore validation (validate_restore.py, phase 5d X6; part c, the first continue, is
    not recorded automatically: it is checked by hand): `items` is [{item, name, ok, detail}], `ok` must be true
    exactly when every item is. Belongs to the restore record
    in meta.restore_record (a record of another restore is replaced). -> {part, ok}."""
    if part not in VALIDATION_PARTS:
        raise ValueError(f"part must be one of {', '.join(VALIDATION_PARTS)}")
    if not isinstance(ok, bool) or not isinstance(items, list) or not items:
        raise ValueError("ok must be true or false and items a non-empty list")
    for i in items:
        if not isinstance(i, dict) or set(i) != set(VALIDATION_ITEM_KEYS) or not isinstance(i["item"], int) \
                or not isinstance(i["ok"], bool) or not isinstance(i["name"], str) or not isinstance(i["detail"], str):
            raise ValueError(f"every item needs exactly {', '.join(VALIDATION_ITEM_KEYS)}")
    if ok != all(i["ok"] for i in items):
        raise ValueError("ok does not match the items")
    rec = restore_record(conn)
    if rec is None:
        raise ValueError("this install was not restored with a Claude part (no meta.restore_record): nothing to validate")
    before = restore_validation(conn)
    if before is None or before.get("restore_recorded_at") != rec.get("recorded_at"):
        before = {"version": 1, "restore_recorded_at": rec.get("recorded_at"), "parts": {}}
    after = json.loads(json.dumps(before))
    after["parts"][part] = {"ok": ok, "at": store.now_iso(), "items": items}
    store.set_meta(conn, VALIDATION_META, json.dumps(after, sort_keys=True))
    return Result({"part": part, "ok": ok}, VALIDATION_META, {"part": before["parts"].get(part, {}).get("ok")},
                  {"part": part, "ok": ok, "failed": [i["item"] for i in items if not i["ok"]]})


@action("masterkey.check", "install")
def masterkey_check(conn: sqlite3.Connection, ctx: Ctx, value: str, key_id: str) -> Result:
    """Write meta.master_key_check on the first use of a master key (masterkey.py, phase 5b K3; the
    check is an HMAC, no secret). A stored check that differs is a ValueError (masterkey.ensure
    verifies first; this guards a race); the same value is a no-op. -> {key_id}."""
    have = store.get_meta(conn, "master_key_check")
    if have is not None and have != value:
        raise ValueError("meta.master_key_check belongs to another master key: refusing to replace it")
    if have is None:
        store.set_meta(conn, "master_key_check", value)
    return Result({"key_id": key_id}, key_id, {"check": have}, {"check": value}, changed=have is None)


@action("masterkey.rotate", "install", secret=("values", "oidc_secret"))
def masterkey_rotate(conn: sqlite3.Connection, ctx: Ctx, old_check: str, check: str, key_id: str,
                     values: Any, oidc_secret: Any = None) -> Result:
    """Swap every sealed value for its re-sealed one and record the new key's check, all or nothing (phase 6a S11,
    `afclaude key rotate`: key_rotate.py holds the locks and the key files). values: [[credential id, sealed now,
    sealed under the new key], ...], exactly the sealed rows there are; oidc_secret: [sealed now, sealed under the
    new key] of the OIDC client secret, None when none is set. -> {resealed, key_id}."""
    if ctx.via != "cli":        # only the command can hold the locks and keep the new key: elsewhere this loses it
        raise Forbidden(f"masterkey.rotate is for `afclaude key rotate` only, not {ctx.via}")
    _refuse_autonomous(conn, ctx, "masterkey.rotate")
    _refuse_machine(ctx, "masterkey.rotate")
    if store.get_meta(conn, "master_key_check") != old_check:
        raise ValueError("meta.master_key_check changed since the rotation read it: nothing was rotated")
    swaps = {int(i): (str(old), _sealed(new, "a re-sealed value")) for i, old, new in values}
    if any(new.split(":")[1] != key_id for _old, new in swaps.values()):
        raise ValueError("a re-sealed value is not under the new key: nothing was rotated")
    now = {r["id"]: r["secret"] for r in store.sealed_credentials(conn)}
    if len(swaps) != len(values) or now != {i: old for i, (old, _new) in swaps.items()}:
        raise ValueError("the sealed values changed since the rotation read them: nothing was rotated")
    for i, (old, new) in swaps.items():
        if not store.reseal_credential(conn, i, old, new):
            raise ValueError(f"credential row {i} changed during the rotation: nothing was rotated")
    count = len(swaps)
    have = store.get_oidc_client_secret(conn)
    if (have is None) != (oidc_secret is None):
        raise ValueError("the OIDC client secret changed since the rotation read it: nothing was rotated")
    if oidc_secret is not None:
        old, new = str(oidc_secret[0]), _sealed(oidc_secret[1], "a re-sealed value")
        if new.split(":")[1] != key_id or not store.reseal_oidc_client_secret(conn, old, new):
            raise ValueError("the OIDC client secret was not re-sealed under the new key: nothing was rotated")
        count += 1
    store.set_meta(conn, "master_key_check", _sha256_hex(check, "check"))
    return Result({"resealed": count, "key_id": key_id}, key_id, {"check": old_check},
                  {"check": check, "resealed": count})


@action("writers.set", "install")
def writers_set(conn: sqlite3.Connection, ctx: Ctx, value: Any) -> Result:
    """Set meta.writers (K5 part 2b, D-344): `container` = only the container's processes write the
    database (store.connect refuses every other process's writes, reads go on), `host` = any process
    does (the rollback). `container` is set from inside the container only: the host's own code could
    lock itself out of the database it is running on. -> {writers}; the same value is a no-op."""
    if value not in (store.WRITERS_CONTAINER, store.WRITERS_HOST):
        raise ValueError(f"writers must be {store.WRITERS_CONTAINER} or {store.WRITERS_HOST}, got {value!r}")
    if value == store.WRITERS_CONTAINER and not store.in_container():
        raise ValueError("writers=container is set inside the container only: run `afclaude tasks writers "
                         "container` through the host wrapper")
    have = store.get_meta(conn, store.WRITERS_KEY)
    if have != value:
        store.set_meta(conn, store.WRITERS_KEY, value)
    return Result({"writers": value}, value, {"writers": have}, {"writers": value}, changed=have != value)


@action("models.forget", "models")
def models_forget(conn: sqlite3.Connection, ctx: Ctx, family: Any) -> Result:
    """The way back from an adopted Claude model that was withdrawn or does not work (D-408, models.py): `family`
    (opus|sonnet|haiku) returns to the version before it, or the built-in one, and the forgotten id is never
    adopted again. It applies at a session's next start. -> {family, forgotten, model}."""
    import models
    rows = store.state_rows(conn, models.COMPONENT)
    state = state_unflatten(models.COMPONENT, rows)
    old, new = models.forget(state, family, ctx.actor)
    after = state_flatten(models.COMPONENT, state)
    for path, payload in after.items():
        store.state_set(conn, models.COMPONENT, path, payload, ctx.actor, ctx.via)
    for path in rows.keys() - after.keys():
        store.state_delete(conn, models.COMPONENT, path)
    return Result({"family": family, "forgotten": old, "model": new}, family, {"model": old}, {"model": new})


@action("install.restored", "install")
def install_restored(conn: sqlite3.Connection, ctx: Ctx, source: Any, live_host: Any = None) -> Result:
    """Mark this (just restored) database as a restore of `source` (backup.py restore, design
    §11.3): install_epoch + 1, meta.restored_from / restored_at, and, when restore_starts_paused
    is on (D-173, read from this database), or the source is a rollback or a move (always), automation paused with the
    reason "restored from a backup of <time>: check and resume" (a pause the backup already carried is kept; a move
    bundle's own pause, set by the move, is not: "moved from another server (bundle of <time>): check the host setup,
    then resume").
    A rollback that does not cross a move (rollback.py passes `live_host` only then) keeps a finished or half-done setup (phase 5d X5, the X3 review note): the epoch bump alone would make
    meta.setup_state count as none and the owner would answer root, mode, plan and sign-in again, for a database that
    is the same install's on the same host with the same folders. `live_host` (rollback.py: the live database's
    working_root and claude_config_mode) must equal the restored database's own values, and the record must be valid for
    the restored database's epoch; then it is stamped with the new epoch (a rollback across a move, or any other change of
    root or mode, drops it: the setup runs again). A restore or a move never keeps it: its host side is new (validation
    X6 comes on top of the setup, it does not replace it).
    Every browser session ends and every remembered device is forgotten: the copy still holds those that were
    signed out, revoked or dropped with an old password after it was made (each person signs in again, once).
    -> {install_id, install_epoch, restored_from, paused, reason, setup_kept}."""
    src = _restore_source(source)
    iid = store.get_meta(conn, "install_id")
    if iid != src["install_id"]:
        raise ValueError(f"the database's install_id {iid} is not the bundle's {src['install_id']}")
    old_epoch = install_epoch(conn)
    epoch = max(old_epoch, src["install_epoch"]) + 1
    old_from = store.get_meta(conn, "restored_from")
    store.set_meta(conn, "install_epoch", epoch)
    store.set_meta(conn, "restored_from", json.dumps(src, sort_keys=True))
    store.set_meta(conn, "restored_at", store.now_iso())
    paused = _bool(get_setting(conn, "automation_paused"))
    reason: str | None = get_setting(conn, "automation_paused_reason") or None
    if src["kind"] in ("rollback", "move") or _bool(get_setting(conn, "restore_starts_paused")):   # always: D-173, D-379
        why = (f"rolled back to {src['created_at']}: check and resume (D-173)" if src["kind"] == "rollback"
               else f"moved from another server (bundle of {src['created_at']}): check the host setup, then resume (D-173)"
               if src["kind"] == "move"
               else f"restored from a backup of {src['created_at']}: check and resume (D-173)")
        if paused and reason and src["kind"] != "move":
            why = f"{why}; paused at backup time: {reason}"
        reason = automation_set(conn, ctx, True, why[:REASON_MAX]).result["reason"]
        paused = True
    logins = _end_all_logins(conn)
    setup_kept = False
    if src["kind"] == "rollback" and isinstance(live_host, dict):
        try:
            rec = setupstate.parse(store.get_meta(conn, setupstate.META_KEY), iid, old_epoch)    # valid for the restored epoch, else empty
        except setupstate.SetupStateError as e:      # a rollback must not fail after the swap over a record the epoch bump drops anyway
            logging.getLogger(__name__).warning("rollback: meta.setup_state is damaged (%s): not kept, the setup runs again", e)
            rec = setupstate.empty(iid, old_epoch)
        same = live_host == {k: get_setting(conn, k) for k in ("working_root", "claude_config_mode")}
        if rec["steps"] and same:
            store.set_meta(conn, setupstate.META_KEY, json.dumps(dict(rec, install_epoch=epoch)))
            setup_kept = True
    out = {"install_id": iid, "install_epoch": epoch, "restored_from": src, "paused": paused, "reason": reason,
           "setup_kept": setup_kept}
    return Result(out, iid, {"install_epoch": old_epoch, "restored_from": old_from},
                  {"install_epoch": epoch, "restored_from": src, "paused": paused, "setup_kept": setup_kept, **logins})


MOVED_META = ("moved_at", "moved_bundle", "moved_bundle_sha256", "moved_undo_history")
MOVE_UNDO_HISTORY = ("take", "leave")


@action("install.moved", "install")
def install_moved(conn: sqlite3.Connection, ctx: Ctx, bundle: Any, sha256: Any, undo_history: Any,
                  sessions_confirmed: Any = None, session_check: Any = "checked", selection: Any = None) -> Result:
    """Record on the OLD database that this install moved to another server (move.py, phase 5c B6, D-379): meta.moved_at,
    moved_bundle (the file name), moved_bundle_sha256 and moved_undo_history. Written by the move itself, as the holder
    of its fence, after the bundle exists; the bundle does not hold it. The audit params name the live sessions the
    user confirmed saved (`sessions_confirmed`) or the skipped check (`session_check` "skipped"). `selection` (a move
    with the Claude part, 5e E2): {mode, confirmed, current, rule, credentials}, the digest of the list the owner confirmed,
    the digest of what was carried and how the second was accepted: the audit row only. -> {moved_at, bundle}."""
    if not isinstance(bundle, str) or not bundle or "/" in bundle or len(bundle) > 300:
        raise ValueError("bundle must be the bundle's file name")
    if not isinstance(sha256, str) or not re.match(r"^[0-9a-f]{64}$", sha256):
        raise ValueError("sha256 must be 64 hex digits")
    if undo_history not in MOVE_UNDO_HISTORY:
        raise ValueError(f"undo_history must be one of {'|'.join(MOVE_UNDO_HISTORY)}, got {undo_history!r}")
    if session_check not in ("checked", "skipped"):
        raise ValueError(f"session_check must be checked or skipped, got {session_check!r}")
    if sessions_confirmed is not None and (not isinstance(sessions_confirmed, list)
                                           or not all(isinstance(n, str) for n in sessions_confirmed)):
        raise ValueError("sessions_confirmed must be a list of session names")
    if selection is not None and (not isinstance(selection, dict) or not all(
            isinstance(k, str) and isinstance(v, (str, bool, type(None))) for k, v in selection.items())):
        raise ValueError("selection must map names to text, a boolean or null")
    if store.get_meta(conn, "moved_at") is not None:
        raise Conflict(f"this install already moved (meta.moved_at {store.get_meta(conn, 'moved_at')}): "
                       "`python3 backup.py unfence --new-server-not-running` first")
    at = store.now_iso()
    after = {"moved_at": at, "moved_bundle": bundle, "moved_bundle_sha256": sha256, "moved_undo_history": undo_history}
    for k, v in after.items():
        store.set_meta(conn, k, v)
    audited = dict(after, session_check=session_check, sessions_confirmed=sessions_confirmed, selection=selection)     # the audit row only
    return Result({"moved_at": at, "bundle": bundle}, bundle, {k: None for k in audited}, audited)


@action("install.unfenced", "install")
def install_unfenced(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """The owner ended a move fence (`backup.py unfence --new-server-not-running`, move.py): the moved_* meta of
    install.moved is cleared, the audit row keeps which bundle it was. Automation stays paused (the owner resumes after
    checking). -> {bundle, moved_at}; nothing recorded as moved is a no-op."""
    before = {k: store.get_meta(conn, k) for k in MOVED_META}
    for k in MOVED_META:
        conn.execute("DELETE FROM meta WHERE key=?", (k,))
    out = {"bundle": before["moved_bundle"], "moved_at": before["moved_at"]}
    return Result(out, before["moved_bundle"] or "", before, {k: None for k in MOVED_META},
                  changed=any(v is not None for v in before.values()))


# ---- scheduled backups (phase 5c B3, docs/phase5c_plan.md §3.1a, D-287): two actions with two grants. The
# daily job's path may only INSERT a verified bundle's row (backup.record: it holds no update or delete: the
# table's triggers refuse those for every connection) and read; deleting past retention is backup.prune, which
# the job's separate, more-privileged actor runs after the new bundle verified. Each refuses the other's actor
# here as well as in the matrix; the host owner's hand run (cli | owner) may do both.
BACKUP_RECORD_ACTOR = "runner:backup"
BACKUP_PRUNE_ACTOR = "runner:backup_prune"
BACKUP_FILE_RE = re.compile(r"^afclaude-backup-[0-9a-f]{8}-[0-9]{8}T[0-9]{9}Z\.tar\.gz$")
BACKUP_MANIFEST_KEYS = ("install_id", "install_epoch", "schema_version", "created_at")


def backup_grant(ctx: Ctx, name: str, runner_actor: str) -> None:
    """The write-once grant: `runner_actor` (this action's own runner actor) or the host owner; any other
    actor, the other backup actor included, is refused (Forbidden)."""
    if ctx.actor != runner_actor and roles.parse_actor(ctx.actor).kind != "host":
        raise Forbidden(f"{name} is the grant of {runner_actor} (or the host owner's hand run), not of "
                        f"{ctx.actor}: scheduled backups are write-once (D-287)")


@action("backup.record", "backup")
def backup_record(conn: sqlite3.Connection, ctx: Ctx, file: Any, tier: Any, manifest: Any, sha256: Any,
                  size: Any, directory: Any) -> Result:
    """Record a finished, verified bundle (the daily job after backup.verify; `backup.py run`): one new row, never an
    update. The file must be there, in `directory`, of the stated size, and its name new (the table's UNIQUE file
    refuses a name that exists, a protected bundle's included). -> {id, file, tier}."""
    backup_grant(ctx, "backup.record", BACKUP_RECORD_ACTOR)
    if not isinstance(file, str) or not BACKUP_FILE_RE.match(file):
        raise ValueError(f"file must be a bundle name (afclaude-backup-<id>-<utc>.tar.gz), got {file!r}")
    if tier not in store.BACKUP_TIERS:
        raise ValueError(f"tier must be one of {'|'.join(store.BACKUP_TIERS)}, got {tier!r}")
    if not isinstance(manifest, dict) or not all(k in manifest for k in BACKUP_MANIFEST_KEYS):
        raise ValueError(f"manifest must be the bundle's manifest (with {', '.join(BACKUP_MANIFEST_KEYS)})")
    if not isinstance(sha256, str) or not re.match(r"^[0-9a-f]{64}$", sha256):
        raise ValueError("sha256 must be 64 hex digits")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise ValueError(f"size must be a positive integer, got {size!r}")
    path = os.path.join(str(directory), file)
    if not os.path.isfile(path) or os.path.getsize(path) != size:
        raise ValueError(f"{path} is not a file of {size} bytes")
    try:
        bid = store.add_backup(conn, file=file, created_at=str(manifest["created_at"]), tier=tier, size=size,
                               sha256=sha256, verified_at=store.now_iso(), install_id=str(manifest["install_id"]),
                               install_epoch=int(manifest["install_epoch"]),
                               schema_version=int(manifest["schema_version"]),
                               manifest=json.dumps(manifest, sort_keys=True))
    except sqlite3.IntegrityError as e:
        raise Conflict(f"backup {file} is already recorded (write-once: a bundle is never replaced): {e}") from e
    after = {"id": bid, "file": file, "tier": tier, "size": size}
    return Result(after, file, None, after, changed=True)


def backup_keep(conn: sqlite3.Connection) -> int:
    return int(get_setting(conn, "backup_keep"))


@action("backup.prune", "backup")
def backup_prune(conn: sqlite3.Connection, ctx: Ctx, keep: Any = None) -> Result:
    """Delete the scheduled backups' rows past retention: every bundle that is neither among the newest `keep`
    (the setting backup_keep when not given; 0 is allowed) nor protected (the latest daily-or-weekly and the 2
    latest weekly bundles: refused by the table's triggers even with `keep` 0). Audited. The FILES are the
    caller's to remove once this has committed (backup.prune: a file left behind by a failed removal is then an
    orphan, never a row without its file). -> {deleted: [file, ...], kept, keep}."""
    backup_grant(ctx, "backup.prune", BACKUP_PRUNE_ACTOR)
    n = backup_keep(conn) if keep is None else keep
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError(f"keep must be a non-negative integer, got {keep!r}")
    rows = store.prune_backups(conn, n)
    kept = int(conn.execute("SELECT COUNT(*) FROM backups").fetchone()[0])
    before = {"deleted": [{"file": r["file"], "tier": r["tier"], "created_at": r["created_at"]} for r in rows]}
    after = {"deleted": [r["file"] for r in rows], "kept": kept, "keep": n}
    return Result(after, "backups", before, after, changed=bool(rows))


# ---- the "a backup failed" state (D-350): set by a failed backup, cleared by the next good one. Not a pause: the
# runners keep going. Any runner actor and the host owner's hand run write it (the Litestream WAL archive check
# reports as source `wal_archive`); there is no manual dismiss, the next successful backup clears it.
BACKUP_PROBLEM_SOURCE_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
BACKUP_PROBLEM_TEXT_MAX = 1500


def backup_problem_grant(ctx: Ctx, name: str) -> None:
    if roles.parse_actor(ctx.actor).kind not in ("runner", "host"):
        raise Forbidden(f"{name} is written by runner actors and the host owner's hand run, not by {ctx.actor}")


def _backup_problem_source(source: Any) -> str:
    if not isinstance(source, str) or not BACKUP_PROBLEM_SOURCE_RE.match(source):
        raise ValueError(f"source must be lower-case letters, digits and _ (2-31 characters), got {source!r}")
    return source


@action("backup.problem_set", "backup")
def backup_problem_set(conn: sqlite3.Connection, ctx: Ctx, source: Any, kind: Any, cause: Any, subject: Any,
                       detail: Any = "", since: Any = None, failures: Any = None) -> Result:
    """A backup of `source` failed (D-350): record it, or add this failure to the run of failures that holds
    (since stays). cause: disk | other (the owner's words). since / failures: a checker that counts its own
    failures in a row (the WAL archive check, D-366: the banner starts at its Nth) gives the streak's first moment
    (ISO UTC) and count. -> {source, since, failures, new}."""
    backup_problem_grant(ctx, "backup.problem_set")
    src = _backup_problem_source(source)
    if cause not in store.BACKUP_PROBLEM_CAUSES:
        raise ValueError(f"cause must be one of {'|'.join(store.BACKUP_PROBLEM_CAUSES)}, got {cause!r}")
    if since is not None and (not isinstance(since, str) or store.parse_iso(since) is None):
        raise ValueError(f"since must be an ISO UTC time, got {since!r}")
    if failures is not None and (not isinstance(failures, int) or isinstance(failures, bool) or failures < 1):
        raise ValueError(f"failures must be a whole number from 1, got {failures!r}")
    put = store.put_backup_problem(
        conn, source=src, kind=str(_short(kind, "kind", 40)), cause=cause, subject=str(_short(subject, "subject", 200)),
        detail=str(_short(detail or "", "detail", BACKUP_PROBLEM_TEXT_MAX, required=False) or ""), at=store.now_iso(),
        since=since, failures=failures)
    after = {"source": src, "kind": kind, "cause": cause, "failures": put["failures"]}
    return Result({"source": src, **put}, src, None if put["new"] else {"failures": put["failures"] - 1}, after,
                  changed=True)


@action("backup.problem_clear", "backup")
def backup_problem_clear(conn: sqlite3.Connection, ctx: Ctx, source: Any) -> Result:
    """A backup of `source` worked (D-350): the problem goes away by itself. -> {source, cleared}; no audit row
    when there was none (a good backup every day is not an event)."""
    backup_problem_grant(ctx, "backup.problem_clear")
    src = _backup_problem_source(source)
    old = next((r for r in store.backup_problem_rows(conn) if r["source"] == src), None)
    cleared = store.clear_backup_problem(conn, src)
    before = {"source": src, "kind": old["kind"], "since": old["since"], "failures": old["failures"]} if old else None
    return Result({"source": src, "cleared": cleared}, src, before, None, changed=cleared)


def _fresh_group(days: Mapping[str, Any]) -> str:
    used = {w["group"] for w in days.values() if w}
    i = 1
    while f"g{i}" in used:
        i += 1
    return f"g{i}"


@action("window.set", "setting")
def window_set(conn: sqlite3.Connection, ctx: Ctx, day: Any, start: Any, n: Any = None, mode: Any = "linked",
               group: Any = None, version: Any = None) -> Result:
    """Edit the per-weekday windows (§4.2.1, F4). start None = no window ("off").
    mode: linked (every day of `day`'s link group moves together), individual (only
    `day`; it gets a fresh group), week (all seven days, one fresh group), link (`day`
    joins `group` and takes its window; start/n are ignored). version = the
    window_days setting's version. -> {key, value, version, source, changed_days}."""
    if mode not in WINDOW_MODES:
        raise ValueError(f"mode must be one of {'|'.join(WINDOW_MODES)}, got {mode!r}")
    if mode != "week" and day not in DAYS:
        raise ValueError(f"day must be one of {', '.join(DAYS)}, got {day!r}")
    cur = get_setting(conn, "window_days")
    new = copy.deepcopy(cur)
    if mode == "link":
        src = next((w for w in cur.values() if w and w["group"] == group), None)
        if src is None:
            raise ValueError(f"no window has link group {group!r}")
        new[day] = dict(src)
    else:
        if start is not None and n is None:
            raise ValueError("n (number of session windows) is needed with a start")
        if mode == "week":
            g = _fresh_group(cur)
            for d in DAYS:
                new[d] = None if start is None else {"start": start, "n": n, "group": g}
        elif mode == "linked" and cur[day] is not None:
            g = cur[day]["group"]
            for d in DAYS:
                if cur[d] and cur[d]["group"] == g:
                    new[d] = None if start is None else {"start": start, "n": n, "group": g}
        else:                                   # individual, or linked on a day that is off
            new[day] = None if start is None else {"start": start, "n": n, "group": _fresh_group(cur)}
    res = _write_setting(conn, ctx, "window_days", new, version)
    res.result["changed_days"] = [d for d in DAYS if cur[d] != res.result["value"][d]]
    return res


# ---------------------------------------------------------------- prompt overrides (§4.3)

PROMPT_NAME_RE = re.compile(r"^[a-z0-9_]+\.md$")


def prompt_default(name: object) -> str:
    """The default text of prompts/<name> (name = file name, e.g. continue.md)."""
    if not isinstance(name, str) or not PROMPT_NAME_RE.match(name) or name == "README.md":
        raise ValueError(f"bad prompt name {name!r} (a file name under prompts/, e.g. continue.md)")
    path = os.path.join(PROMPTS_DIR, name)
    try:
        with open(path) as fh:
            return fh.read()
    except FileNotFoundError:
        raise store.NotFound(f"no prompt {name}") from None


placeholders = prompts.placeholders     # the {placeholder} names of a template (None: unbalanced braces)


def check_prompt(name: object, body: object) -> str:
    """An override must keep the default's placeholder set (literal braces doubled; the prompt's
    optional variables may be left out) and render with dummy values. -> the default text."""
    default = prompt_default(name)
    assert isinstance(name, str)
    try:
        reg = prompts.check_name(name[:-3])       # the registry's name; prompt_default checked the file's
    except prompts.UnknownPrompt as e:
        raise store.NotFound(f"prompt {name} is not in the prompt registry (prompts.PROMPTS)") from e
    if not isinstance(body, str) or not body.strip():
        raise ValueError("the prompt body must not be empty")
    if len(body) > PROMPT_MAX:
        raise ValueError(f"the prompt is too long ({len(body)} > {PROMPT_MAX} characters)")
    want, have = prompts.variables(reg), placeholders(body)     # the registry's: system + project variables
    if have is None:
        raise ValueError("unbalanced braces: write literal braces as {{ and }}")
    if not prompts.fits(reg, have):
        raise ValueError(f"placeholders must be exactly those of the default {sorted(want)}; "
                         f"missing {sorted(want - have - set(prompts.PROMPTS[reg].optional))}, unknown {sorted(have - want)}")
    try:
        body.format(**{p: "x" for p in have})
    except (KeyError, IndexError, ValueError, AttributeError) as e:
        raise ValueError(f"the prompt does not render: {type(e).__name__}: {e}") from None
    prompts.try_render(reg, body)      # in the prompt and every bundle that sends it: nothing bad reaches a session
    return default


def prompt_text(conn: sqlite3.Connection, name: str) -> str:
    """What a sender sends: the override if there is one, else the file (prompts.text, phase 4a P4;
    name = file name, e.g. continue.md)."""
    prompt_default(name)
    assert isinstance(name, str)
    return prompts.text(name[:-3], conn)


@action("prompt.set", "prompt")
def prompt_set(conn: sqlite3.Connection, ctx: Ctx, name: Any, body: Any, version: Any = None) -> Result:
    default = check_prompt(name, body)
    row = store.get_prompt_override(conn, name)
    _check_version(row, version, f"prompt {name}")
    old = row["body"] if row else None
    sha = hashlib.sha256(default.encode()).hexdigest()
    if old == body:
        if row is None or (row["base_sha256"] == sha and not row["base_outdated"]):
            return Result(row, name, {"body": old}, {"body": body}, changed=False)
        # the same body again after the default moved on: the owner re-confirms the override against
        # the new default (base_outdated cleared, base_sha256 updated), audited as its own change
        before = {"body": old, "base_sha256": row["base_sha256"], "base_outdated": row["base_outdated"]}
        r = store.put_prompt_override(conn, name, body, sha, ctx.actor)
        return Result(r, name, before, {"body": body, "base_sha256": sha, "base_outdated": 0})
    r = store.put_prompt_override(conn, name, body, sha, ctx.actor)
    return Result(r, name, {"body": old}, {"body": body})


@action("prompt.reset", "prompt")
def prompt_reset(conn: sqlite3.Connection, ctx: Ctx, name: Any, version: Any = None) -> Result:
    prompt_default(name)
    row = store.get_prompt_override(conn, name)
    _check_version(row, version, f"prompt {name}")
    if row is None or row["body"] is None:
        return Result(row, name, None, None, changed=False)
    r = store.reset_prompt_override(conn, name, ctx.actor)
    return Result(r, name, {"body": row["body"]}, {"body": None})


# ---------------------------------------------------------------- prompt defaults (D-227)

CODE_VERSION_FILE = os.path.join(HERE, "CODE_VERSION")   # baked into the image (docker/Dockerfile)


def _code_version() -> str | None:
    """git commit or image build id, best-effort (D-227: never an error, just unknown). Checks
    AFCLAUDE_CODE_VERSION first (an operator override), then CODE_VERSION next to the code:
    the image has no .git (.dockerignore), so the build writes the commit it was built from
    there (build arg AFCLAUDE_CODE_VERSION via docker/compose.yml; a dev mount of a checkout
    over the code hides the file), else the repo's own git commit (host / dev checkout)."""
    env = os.environ.get("AFCLAUDE_CODE_VERSION")
    if env:
        return env
    try:
        with open(CODE_VERSION_FILE) as fh:
            baked = fh.read().strip()
        if baked:
            return baked
    except OSError:
        pass
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=HERE, capture_output=True,
                             text=True, timeout=5, check=True)
        sha = out.stdout.strip()
        return sha or None
    except (OSError, subprocess.SubprocessError):
        return None


def _prompt_default_files() -> dict[str, tuple[str, str]]:
    """{name: (body, sha256)} for every prompts/*.md except README.md, the code's current
    defaults (D-169: defaults ship with the code; the DB only ever records them)."""
    out: dict[str, tuple[str, str]] = {}
    try:
        names = os.listdir(PROMPTS_DIR)
    except OSError:
        return out
    for fname in sorted(names):
        if fname == "README.md" or not PROMPT_NAME_RE.match(fname):
            continue
        path = os.path.join(PROMPTS_DIR, fname)
        if not os.path.isfile(path):
            continue
        with open(path) as fh:
            body = fh.read()
        out[fname] = (body, hashlib.sha256(body.encode()).hexdigest())
    return out


def prompt_defaults_preview(conn: sqlite3.Connection) -> dict[str, Any]:
    """The dry-run: what `prompt.defaults_sync` would import right now. Read-only (no gate, no
    transaction, not an audited action; mirrors log_prune_preview)."""
    files = _prompt_default_files()
    changed = []
    for name, (_body, sha) in files.items():
        cur = store.get_prompt_default(conn, name)
        if cur is None:
            changed.append({"name": name, "change": "new", "sha256": sha})
        elif cur["sha256"] != sha:
            changed.append({"name": name, "change": "updated", "sha256": sha,
                            "previous_sha256": cur["sha256"]})
    return {"files": sorted(files), "changed": changed, "code_version": _code_version()}


@action("prompt.defaults_sync", "prompt_defaults")
def prompt_defaults_sync(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """Import prompts/*.md (except README.md) into prompt_defaults -- the code's current
    defaults, which still ship as files (D-169); the DB holds the owner's edits
    (prompt_overrides, D-193/D-197). Meant to run at every deploy (`python3 store.py
    import-prompts`, docker/entrypoint.sh, actor runner:deploy), so it must stay idempotent: a
    file whose sha256 already matches writes nothing (store.put_prompt_default). Where an
    override exists, also refreshes prompt_overrides.base_outdated: whether its base_sha256 (the
    default it was edited against) still matches the current default's sha256, so a reader can
    flag a stale edit without re-reading the file (no-op, defensive, if that column is somehow
    missing: store.mark_override_base_outdated). The result also lists `unfit_overrides`: those whose
    placeholders no longer equal their prompt's variables (every send of them fails, StaleOverride),
    which `store.py import-prompts` alerts on without failing the deploy. No audit row when nothing
    changed (is_noop)."""
    code_version = _code_version()
    files = _prompt_default_files()
    changed = []
    for name, (body, sha) in files.items():
        row, did_change = store.put_prompt_default(conn, name, body, sha, code_version)
        if did_change:
            changed.append({"name": name, "sha256": sha, "previous_sha256": row.get("previous_sha256")})
    defaults_sha = {name: sha for name, (_b, sha) in files.items()}
    unfit = []
    for o in store.list_prompt_overrides(conn):
        default_sha = defaults_sha.get(o["name"])
        outdated = None if default_sha is None or o["base_sha256"] is None else o["base_sha256"] != default_sha
        store.mark_override_base_outdated(conn, o["name"], outdated)
        reg = o["name"][:-3]
        if reg in prompts.PROMPTS and not prompts.fits(reg, placeholders(o["body"])):
            unfit.append(reg)       # every send of it fails (prompts.StaleOverride): the CLI alerts now
    after = {"changed": changed, "total_files": len(files), "code_version": code_version}
    return Result({**after, "unfit_overrides": unfit}, "prompt_defaults", None, after, changed=bool(changed))


# ---------------------------------------------------------------- project prompt variables (D-197)
# Prompts are system-wide (D-193); a project only fills the variables prompts.PROJECT_VARS declares
# (prompts.py, phase 4a P1). Owner-only for now: D-197 gives them to the project's managers and
# editors, which the roles of phase 5a bring; an autonomous session never sets them.

def _prompt_var_audit(project: store.Row, row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return None if row is None else {"project": project["name"], "name": row["name"], "value": row["value"]}


@action("prompt_var.set", "prompt_var")
def prompt_var_set(conn: sqlite3.Connection, ctx: Ctx, project: Any, name: Any, value: Any,
                   version: Any = None) -> Result:
    prompts.check_var(name, value)
    p = store._project_row(conn, project)
    row = store.get_prompt_var(conn, p["id"], name)
    _check_version(row, version, f"prompt variable {name} of {p['name']}")
    target = f"{p['id']}:{name}"
    if row is not None and row["value"] == value:
        return Result(row, target, None, None, changed=False)
    after = store.put_prompt_var(conn, p["id"], name, value, ctx.actor)
    return Result(after, target, _prompt_var_audit(p, row), _prompt_var_audit(p, after))


@action("prompt_var.reset", "prompt_var")
def prompt_var_reset(conn: sqlite3.Connection, ctx: Ctx, project: Any, name: Any, version: Any = None) -> Result:
    """Back to the variable's declared default (value NULL; the row and its version stay)."""
    prompts.check_var(name)
    p = store._project_row(conn, project)
    row = store.get_prompt_var(conn, p["id"], name)
    _check_version(row, version, f"prompt variable {name} of {p['name']}")
    target = f"{p['id']}:{name}"
    if row is None or row["value"] is None:
        return Result(row, target, None, None, changed=False)
    after = store.put_prompt_var(conn, p["id"], name, None, ctx.actor)
    return Result(after, target, _prompt_var_audit(p, row), _prompt_var_audit(p, after))


@action("prompt_var.migrate", "prompt_var")
def prompt_var_migrate(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """The migrate step (prompts.py migrate): the seeds of the project at this checkout
    (prompts.CHECKOUT_SEED), each only where that project never had a row for it, so a value
    someone set or reset stays; a row that still equals the previous seed (prompts.OLD_CHECKOUT_SEED,
    never changed by anyone) moves to the new one (the old value is in the audit row, "was").
    Idempotent: a second run writes nothing (no audit row)."""
    plan = prompts.migrate_plan(conn)
    for w in plan:
        prompts.check_var(w["name"], w["value"])
        store.put_prompt_var(conn, w["project_id"], w["name"], w["value"], ctx.actor)
    after = {"seeded": plan}
    return Result(after, plan[0]["project_id"] if plan else None, None, after, changed=bool(plan))


# ---------------------------------------------------------------- execution requests (§4.6)
#
# Phase 3b (docs/phase3b_plan.md §2, §3.1): work_on_now (target = a project; run-now, D-153) joins
# continue_now and review_now. A request goes open -> started | refused | failed; the runner
# (S5) records that through request.start / request.finish, audited: that is what the requester
# sees, unlike the run row itself (D-256). The runner's job "request" consumes them (S5, run_now.py).

REQUEST_KINDS = ("continue_now", "review_now", "work_on_now", "proposal_review", "sprint_start", "sprint_stop")
# sprint mode S1 (docs/sprint_plan.md §3.1; D-403): sprint_start / sprint_stop (target = a project) queue an owner's
# sprint start / stop; the runner's request job handles them (run_now.py)
SPRINT_REQUESTS = ("sprint_start", "sprint_stop")
# The switch of the whole mode. False: request.add and sprint.start refuse a sprint start, and the keep-alive drives no
# open row and reads none (keepalive's sprint section).
SPRINT_READY = True
# phase 5a A5 (D-194): proposal_review (target = a project) wakes a task-manager for an agent's proposal; only
# the runner files it (request.wake, from the inbox job), at most one open per project
REQUEST_STATUSES = ("open", "started", "refused", "failed", "done", "cancelled")   # done, cancelled: legacy
REQUEST_FINISH = {"refused": ("open",), "failed": ("open", "started")}   # outcome -> from


def may_request(conn: sqlite3.Connection, ctx: Ctx, kind: str, target: str | None) -> None:
    """Who may request a run-now (D-184/D-190): today the owner only (request.add is owner-only: the
    CLI and an MCP call of the owner's own session act as the owner; the permission matrix refuses an
    autonomous session before this). The hook for phase 5a's roles (a manager for their project: a forced run past the
    usage; an editor never); raises Forbidden."""
    return None


@action("request.add", "request")
def request_add(conn: sqlite3.Connection, ctx: Ctx, kind: Any, target: Any = None, mode: Any = None,
                stop_pct: Any = None, reason: Any = None) -> Result:
    """Queue continue_now (target = a stalled session id), review_now (no target) or work_on_now
    (target = a project, name or id; stored as its id). One open request per (kind, target):
    asking again returns the open one. A project whose task-manager session doesn't exist yet
    is a valid target: its first start creates it (D-281). The caller wakes the runner after the
    commit (runner.wake; phase 3b S5: it runs the request at once, run_now.py).
    sprint_start / sprint_stop (sprint mode S1, D-403; target = the project): the sprint of that project; the start
    may carry `mode` (week-full | extra-reset, default the setting sprint_end_mode) and `stop_pct` (85-97, default
    the setting sprint_session_stop_pct); sprint_stop may carry a `reason`. They are stored with the request."""
    store._enum(kind, REQUEST_KINDS, "kind")
    if kind == "proposal_review":
        raise ValueError("proposal_review is filed by the runner for an agent's proposal (request.wake), "
                         "not asked for: use work_on_now")
    if kind == "continue_now":
        target = store._text(target, "target", required=True)
        if store.get_session(conn, target) is None:
            raise store.NotFound(f"unknown session {target}")
    elif kind in ("work_on_now", *SPRINT_REQUESTS):
        if target is None:
            raise ValueError(f"{kind} needs a target (a project)")
        target = str(store._project_row(conn, target)["id"])
    elif target is not None:
        raise ValueError("review_now takes no target")
    if kind != "sprint_start" and (mode is not None or stop_pct is not None):
        raise ValueError("mode and stop_pct belong to sprint_start only")
    if kind != "sprint_stop" and reason is not None:
        raise ValueError("reason belongs to sprint_stop only")
    params: dict[str, Any] | None = None
    if kind == "sprint_start":
        params = {"mode": _sprint_mode(conn, mode), "stop_pct": _sprint_stop_pct(stop_pct)}
    elif kind == "sprint_stop" and reason is not None:
        params = {"reason": _short(reason, "reason", 500)}
    may_request(conn, ctx, kind, target)
    open_ = store.open_request(conn, kind, target)
    if open_:
        if kind == "sprint_start" and json.loads(open_["params"] or "{}") != params:
            raise store.InvalidTransition(f"a sprint start for this project is already queued with other choices "
                                          f"(request #{open_['id']}): it was not changed, wait until it is handled")
        return Result(open_, open_["id"], open_, open_, changed=False)
    if kind == "sprint_start":
        _sprint_ready()
    if kind == "sprint_start":
        cur = store.open_sprint(conn)
        if cur is not None:
            raise store.InvalidTransition(_sprint_taken(conn, cur))
    r = store.add_request(conn, ctx.actor, kind, target, params)
    return Result(r, r["id"], None, r)


@action("request.wake", "request")
def request_wake(conn: sqlite3.Connection, ctx: Ctx, project: Any) -> Result:
    """Phase 5a A5 (D-194): wake the task-manager of `project` (name or id) for an agent's proposal: a
    `proposal_review` request, which the runner's request job runs at once like a run-now (run_now.py: no
    window or budget gate, the preflight applies, D-186). At most one open per project (the wake-loop guard):
    asking again returns the open one, unchanged. The inbox job's step (inbox_worker.proposal_wake), not for
    MCP callers; the caller wakes the runner after the commit."""
    _runner_only(ctx, "request.wake")
    target = str(store._project_row(conn, project)["id"])
    open_ = store.open_request(conn, "proposal_review", target)
    if open_:
        return Result(open_, open_["id"], open_, open_, changed=False)
    r = store.add_request(conn, ctx.actor, "proposal_review", target)
    return Result(r, r["id"], None, r)


def _request(conn: sqlite3.Connection, request_id: Any) -> store.Row:
    r = store.get_request(conn, store._position(request_id, "request id"))
    if r is None:
        raise store.NotFound(f"no request #{request_id}")
    return r


def _run_id(run_id: Any) -> int | None:
    return None if run_id is None else store._position(run_id, "run id")


@action("request.start", "request")
def request_start(conn: sqlite3.Connection, ctx: Ctx, request_id: Any, tmux: Any = None, run_id: Any = None,
                  session_id: Any = None, note: Any = None) -> Result:
    """open -> started: the runner's run `run_id` started the requested session in tmux `tmux`
    (session_id: its id, when known). Instead of a tmux session, a `note` says what was done
    (a continue delivered into a live rc thread, D-288: no session of ours exists); it is shown as
    the request's reason. Exactly one of tmux, note. The runner's step, not for MCP callers."""
    _runner_only(ctx, "request.start")
    before = _request(conn, request_id)
    if (tmux is None) == (note is None):
        raise ValueError("request.start needs a tmux name or a note, not both or neither")
    name = None if tmux is None else _tmux_name(tmux)
    sid = None if session_id is None else store._session_id(session_id)
    if before["status"] != "open":
        raise store.InvalidTransition(f"request #{before['id']} is {before['status']}, not open")
    out: dict[str, Any] = {"tmux": name, "session_id": sid}
    if note is not None:
        out["reason"] = _short(note, "note", 2000)
    result = json.dumps(out, ensure_ascii=False)
    after = store.set_request_state(conn, int(before["id"]), "started", result, _run_id(run_id))
    return Result(after, after["id"], before, after)


@action("request.finish", "request")
def request_finish(conn: sqlite3.Connection, ctx: Ctx, request_id: Any, status: Any, reason: Any,
                   run_id: Any = None) -> Result:
    """open -> refused (it can't run now: running, at its limit, held, unknown target) or
    open | started -> failed (it broke; the runner also alerts and pauses, D-235/D-282), with
    the reason. The runner's step, not for MCP callers."""
    _runner_only(ctx, "request.finish")
    st = store._enum(status, tuple(REQUEST_FINISH), "status")
    why = _short(reason, "reason", 2000)
    before = _request(conn, request_id)
    if before["status"] not in REQUEST_FINISH[st]:
        raise store.InvalidTransition(f"request #{before['id']} is {before['status']}: it can't become {st}")
    result = json.dumps({"reason": why}, ensure_ascii=False)
    after = store.set_request_state(conn, int(before["id"]), st, result, _run_id(run_id))
    return Result(after, after["id"], before, after)


# ---------------------------------------------------------------- the host part's renewal (host_renew.py; D-692, D-718)


@action("host.renew", "runner_state")
def host_renew_press(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """The owner's "Install now": the runner asks the server part to renew itself at once (host_renew.step). Refused, with
    its reason, when the database already says it can't be now (host_renew.press_refusal); the runner looks again, sessions
    included, before it asks. Owners, and AFClaude's own task-manager (D-712)."""
    import host_renew
    why = host_renew.press_refusal(conn, store._utcnow())
    if why:
        raise store.InvalidTransition(why)
    before = runner_state_get(conn).get(host_renew.PRESS)
    press = {"at": store.now_iso(), "actor": ctx.actor, "answer": None}
    store.state_set(conn, "runner", _state_json([host_renew.PRESS]), _state_json(press), ctx.actor, ctx.via)
    return Result(press, None, before, press)


@action("host.renew_claim", "runner_state")
def host_renew_claim(conn: sqlite3.Connection, ctx: Ctx, by: Any) -> Result:
    """Before `kit-renew`: write this version's `asked` entry, in one transaction, so that two asks at once give one call. What
    the database says against it is asked again here: a run or a deploy may have begun since host_renew.busy looked.
    The runner's step, not for MCP callers."""
    _runner_only(ctx, "host.renew_claim")
    import host_renew
    now = store._utcnow()
    rec, _ = host_renew.state(conn)
    asked = store.parse_iso(str(rec["at"])) if rec and rec.get("outcome") == "asked" else None
    if asked is not None and now - asked < host_renew.ASK_WAIT:
        raise store.InvalidTransition("it is being installed already")
    why = host_renew.db_busy(conn, now)
    if why:
        raise store.InvalidTransition(f"not now: {why}")
    new = host_renew._entry(rec, now, at=store.iso(now), by=_short(by, "by", 200), outcome="asked", reason=None, ended=None)
    store.state_set(conn, "runner", _state_json([host_renew.STATE]), _state_json(new), ctx.actor, ctx.via)
    return Result(new, None, rec, new)


# ---------------------------------------------------------------- sprints (sprint mode S1, D-403/D-404)
#
# docs/sprint_plan.md §2: a sprint is a stored row (store.SPRINTS_SCHEMA), at most one open per install; the owner's
# start / stop come in as requests (request.add: sprint_start / sprint_stop) and the runner's request job writes the
# row through these actions (run_now.py; S2 adds the job that acts on it). Owner-only like run-now: an autonomous
# MCP caller is refused, and the permission matrix gives them to the runner alone.

def _sprint_mode(conn: sqlite3.Connection | None, mode: Any) -> str:
    """The owner-facing mode (week-full | extra-reset); None = the setting sprint_end_mode."""
    if mode is None:
        return str(get_setting(conn, "sprint_end_mode"))
    return store._enum(mode, SPRINT_END_MODES, "mode")


def _sprint_ready() -> None:
    """Refuse a sprint start while SPRINT_READY is off (InvalidTransition)."""
    if not SPRINT_READY:
        raise store.InvalidTransition("sprint mode can't be started yet")


def _sprint_taken(conn: sqlite3.Connection, cur: store.Row) -> str:
    """Why no second sprint opens beside the open one `cur`, in plain words (D-263: the owner reads it)."""
    p = store.get_project(conn, int(cur["project_id"]))
    doing = "waiting for your extra reset" if cur["status"] == "waiting_extra_reset" else "going"
    return f"a sprint of {p['name'] if p else 'another project'} is {doing}: only one sprint at a time"


def _sprint_stop_pct(value: Any) -> float | None:
    """A start's own session stop % (None = the setting sprint_session_stop_pct applies); the setting's range."""
    if value is None:
        return None
    lo, hi = _setting_spec("sprint_session_stop_pct").bounds or (85.0, 97.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise ValueError(f"stop_pct must be a number from {lo:g} to {hi:g}, got {value!r}")
    return float(value)


def _sprint(conn: sqlite3.Connection, sprint_id: Any) -> store.Row:
    sid = store._position(sprint_id, "sprint id")
    r = store.get_sprint(conn, sid)
    if r is None:
        raise store.NotFound(f"no sprint #{sid}")
    return r


@action("sprint.start", "sprint")
def sprint_start(conn: sqlite3.Connection, ctx: Ctx, project: Any, mode: Any = None, session_id: Any = None,
                 stop_pct: Any = None, weekly_reset_at: Any = None) -> Result:
    """Open a sprint for `project` (name or id): mode (week-full | extra-reset, default the setting), the
    task-manager session at the start, the start's own stop %, the normal weekly reset then (ISO time). One open
    sprint per install: a second is refused (InvalidTransition). The runner's step (run_now.py), not for MCP callers."""
    _runner_only(ctx, "sprint.start")
    _sprint_ready()
    p = store._project_row(conn, project)
    m = _sprint_mode(conn, mode).replace("-", "_")
    sid = None if session_id is None else store._session_id(session_id)
    stop = _sprint_stop_pct(stop_pct)
    reset = None if weekly_reset_at is None else store._text(weekly_reset_at, "weekly_reset_at", required=True)
    cur = store.open_sprint(conn)
    if cur is not None:
        raise store.InvalidTransition(_sprint_taken(conn, cur))
    row = store.add_sprint(conn, int(p["id"]), m, ctx.actor, sid, stop, reset)
    return Result(row, row["id"], None, row)


@action("sprint.update", "sprint")
def sprint_update(conn: sqlite3.Connection, ctx: Ctx, sprint_id: Any, status: Any = None, session_id: Any = None,
                  weekly_reset_at: Any = None, extra_reset_at: Any = None) -> Result:
    """Change an open sprint (a field left out stays): status (open | waiting_extra_reset), session_id (the /clear
    successor), weekly_reset_at, extra_reset_at (ISO times). Ending goes through sprint.end. The runner's step,
    not for MCP callers."""
    _runner_only(ctx, "sprint.update")
    before = _sprint(conn, sprint_id)
    if before["status"] not in store.SPRINT_OPEN:
        raise store.InvalidTransition(f"sprint #{before['id']} is {before['status']}: it can't change any more")
    new: dict[str, object] = {}
    if status is not None:
        new["status"] = store._enum(status, store.SPRINT_OPEN, "status")
    if session_id is not None:
        new["session_id"] = store._session_id(session_id)
    for c, v in (("weekly_reset_at", weekly_reset_at), ("extra_reset_at", extra_reset_at)):
        if v is not None:
            new[c] = store._text(v, c, required=True)
    if not new:
        raise ValueError("sprint.update: nothing to change")
    after = store.update_sprint(conn, int(before["id"]), **new)
    return Result(after, after["id"], before, after, changed=after != before)


@action("sprint.end", "sprint")
def sprint_end(conn: sqlite3.Connection, ctx: Ctx, sprint_id: Any, reason: Any, failed: Any = False) -> Result:
    """Close an open sprint with its reason (status ended, or failed when `failed`, D-235). The runner's step, not
    for MCP callers."""
    _runner_only(ctx, "sprint.end")
    before = _sprint(conn, sprint_id)
    if before["status"] not in store.SPRINT_OPEN:
        raise store.InvalidTransition(f"sprint #{before['id']} is already {before['status']}")
    why = _short(reason, "reason", 2000)
    after = store.update_sprint(conn, int(before["id"]), status="failed" if failed else "ended",
                                ended_at=store.now_iso(), end_reason=why)
    return Result(after, after["id"], before, after)


# ---------------------------------------------------------------- driven sessions (phase 3b)
#
# driven.set: a driven_sessions row of the phase 3b kinds (docs/phase3b_plan.md §2, §3.1). The tmux
# name is stored, never computed from the id (S2 makes every launcher write its row first). A
# live name (ended_at NULL) belongs to one row; a project has one live task-manager row. The own
# sessions (kind 'own') keep their own writer, own_session_add.

DRIVEN_KINDS = names.KINDS
# the readable afc-... names (§3.2: [a-z0-9-], at most 40 characters; 3b S6 retired the ka-<id8> ones):
# names.py's, the same the bridge accepts (\Z: no trailing newline)
TMUX_RE = names.TMUX_RE


def _tmux_name(value: Any) -> str:
    name = store._text(value, "tmux", required=True)
    if not TMUX_RE.match(name):
        raise ValueError(f"tmux must be afc-<a-z 0-9 -, at most 36>, got {name!r}")
    return name


@action("driven.set", "driven_session")
def driven_set(conn: sqlite3.Connection, ctx: Ctx, session_id: Any, kind: Any = None, tmux: Any = None,
               project: Any = None, task_id: Any = None, started_at: Any = None, ended_at: Any = None,
               live: Any = None, end_reason: Any = None) -> Result:
    """Add or change a driven session's row: kind (DRIVEN_KINDS), tmux (its name), project (name
    or id; required for a task-manager), task_id, started_at, ended_at (ISO times; a set ended_at
    frees the name), live (true: an ended row is live again, ended_at cleared; S2's launchers when
    they continue a session whose row ended). A new row needs kind and tmux. A row of another kind
    ('own', legacy rows) is not changed here. The runners' step (S2 on), and the backfill's; not
    for MCP callers."""
    _runner_only(ctx, "driven.set")
    sid = store._session_id(session_id)
    before = store.get_driven_session(conn, sid)
    if before is not None and before["kind"] not in DRIVEN_KINDS:
        raise ValueError(f"the row of {sid} is of kind {before['kind']!r}: driven.set changes only "
                         f"{'|'.join(DRIVEN_KINDS)} rows")
    fields: dict[str, Any] = {}
    if kind is not None:
        fields["kind"] = store._enum(kind, DRIVEN_KINDS, "kind")
    if tmux is not None:
        fields["tmux"] = _tmux_name(tmux)
    if project is not None:
        fields["project_id"] = int(store._project_row(conn, project)["id"])
    if task_id is not None:
        fields["task_id"] = int(_task(conn, task_id)["id"])
    for k, v in (("started_at", started_at), ("ended_at", ended_at)):
        if v is not None:
            t = store._text(v, k, required=True)
            try:
                store.parse_iso(t)
            except ValueError:
                raise ValueError(f"{k} must be an ISO time, got {t!r}") from None
            fields[k] = t
    if live is not None:
        if live is not True:
            raise ValueError(f"live must be true (to end a row, give ended_at), got {live!r}")
        if ended_at is not None:
            raise ValueError("live and ended_at contradict each other")
        if before is not None and before["ended_at"] is not None:
            fields["ended_at"] = None
    if before is None and ("kind" not in fields or "tmux" not in fields):
        raise ValueError(f"a new driven session needs kind and tmux ({sid})")
    row = dict(before or {}, **fields)
    if row["kind"] == "task-manager" and row.get("project_id") is None:
        raise ValueError("a task-manager row needs its project")
    if row.get("ended_at") is None:
        holders = store.live_driven_with(conn, tmux=row["tmux"], other_than=sid) if row.get("tmux") else []
        if holders:
            taken = holders[0]
            raise Conflict(f"tmux {row['tmux']} is the live name of {taken['session_id']} ({taken['kind']})",
                           current=taken)
        if row["kind"] == "task-manager":
            other = store.live_driven_with(conn, task_manager_of=row["project_id"], other_than=sid)
            if other:
                raise Conflict(f"project #{row['project_id']} already has the live task-manager "
                               f"{other[0]['session_id']} (tmux {other[0]['tmux']})", current=other[0])
    if before is not None and all(before.get(k) == v for k, v in fields.items()):
        return Result(before, sid, before, before, changed=False)
    after = store.upsert_driven_session(conn, sid, **fields)
    _driven_run(conn, before, after, None if end_reason is None else store._text(end_reason, "end_reason"))
    return Result(after, sid, before, after)


@action("driven.launched", "driven_session")
def driven_launched(conn: sqlite3.Connection, ctx: Ctx, session_id: Any, config_dir: Any, cwd: Any) -> Result:
    """The place of a launch (phase 5d X1): the Claude config dir (an absolute path, or `default` for ~/.claude) and the
    working directory the session is started or continued with, written to its row by every launch before ka_resume.sh
    runs (keepalive.fire). The row exists already (claim_tmux / the task-manager's start wrote it); any kind. A launch
    that leaves them as they are is a no-op. The runners' step, not for MCP callers."""
    _runner_only(ctx, "driven.launched")
    sid = store._session_id(session_id)
    before = store.get_driven_session(conn, sid)
    if before is None:
        raise ValueError(f"session {sid} has no driven_sessions row: its launcher stores it first")
    cdir = store._text(config_dir, "config_dir", required=True)
    if cdir != workroot.DEFAULT_DIR and (not cdir.startswith("/") or os.path.normpath(cdir) != cdir):
        raise ValueError(f"config_dir must be an absolute, normalised path or {workroot.DEFAULT_DIR!r}, got {cdir!r}")
    where = store._text(cwd, "cwd", required=True)
    if not where.startswith("/") or os.path.normpath(where) != where:
        raise ValueError(f"cwd must be an absolute, normalised path, got {where!r}")
    fields = {"config_dir": cdir, "cwd": where}
    if all(before.get(k) == v for k, v in fields.items()):
        return Result(before, sid, before, before, changed=False)
    after = store.upsert_driven_session(conn, sid, **fields)
    return Result(after, sid, {k: before.get(k) for k in fields}, fields)


# a Remote Control id as Claude Code writes it; anything else is never made into a link
BRIDGE_ID_RE = re.compile(r"^session_[A-Za-z0-9]{8,64}\Z")
CLAUDE_LINK = "https://claude.ai/code/"


@action("driven.link", "driven_session")
def driven_link(conn: sqlite3.Connection, ctx: Ctx, session_id: Any, bridge_id: Any) -> Result:
    """The claude.ai link of a driven session (rc_url, docs/rc_server_mode.md 4.4), made from its Remote Control
    id (BRIDGE_ID_RE) and the fixed CLAUDE_LINK. A link that is already stored is a no-op. The audit record says
    only that there is one, never the link. The runners' step (status_snapshot.py), not for MCP callers."""
    _runner_only(ctx, "driven.link")
    sid = store._session_id(session_id)
    before = store.get_driven_session(conn, sid)
    if before is None or before["kind"] not in DRIVEN_KINDS:
        raise ValueError(f"session {sid} is not one AFClaude drives")
    if not isinstance(bridge_id, str) or not BRIDGE_ID_RE.match(bridge_id):
        raise ValueError(f"not a Remote Control id ({sid})")        # the value itself is not repeated
    url = CLAUDE_LINK + bridge_id
    if before["rc_url"] == url:
        return Result(None, sid, None, None, changed=False)
    store.upsert_driven_session(conn, sid, rc_url=url)
    return Result(None, sid, {"rc_url": "set" if before["rc_url"] else None},
                  {"rc_url": "replaced" if before["rc_url"] else "set"})


def _driven_run(conn: sqlite3.Connection, before: store.Row | None, after: store.Row | None,
                end_reason: str | None) -> None:
    """The run of a driven agent session (§3.8): opened when its row goes live, closed when it ends. The
    task-manager's own session is the reviewer, not a run."""
    if after is None or after["kind"] == "task-manager":
        return
    sid = after["session_id"]
    was_live = before is not None and before.get("ended_at") is None
    if after.get("ended_at") is None and not was_live:
        if store.open_run(conn, sid, None) is None:
            store.start_agent_run(conn, after.get("project_id"), sid, None, "session", after.get("task_id"))
    elif after.get("ended_at") is not None and was_live:
        run_id = store.open_run(conn, sid, None)
        if run_id is not None:
            _close_run(conn, run_id, end_reason or "ended")


def current_session(conn: sqlite3.Connection, sid: str) -> str:
    """D-328: the id the session `sid` goes on as after its /clears: the keepalive state's "cleared"
    links (keepalive.follow_clear; keepalive.current_session reads the same chain), `sid` itself
    when it was never cleared. A follow-up or a retry goes there, never to a pre-/clear id."""
    return store.session_family(conn, sid)[-1]


CLEARED_INBOX = ("pending", "noted", "delivered")   # still on their way to (or answered by) the session
# the driven row's fields the new id takes over (the same process, tmux session and holder; started_at is the /clear's)
CLEARED_COPY = ("kind", "tmux", "project_id", "task_id", "holder_kind", "rc_url", "last_seen", "config_dir", "cwd")


@action("session.cleared", "driven_session")
def session_cleared(conn: sqlite3.Connection, ctx: Ctx, old_session: Any, new_session: Any) -> Result:
    """D-328: the keep-alive cleared a driven session after its hand-off (`/clear`), and Claude Code
    went on in the same process under a new session id: everything that names the session moves
    to the new one in one transaction. The old row ends, a new live row takes its kind, tmux name,
    project, task, holder, Remote Control link and last-seen time (CLEARED_COPY); the project whose task-manager it was points at the new id; the inbox
    messages still on their way to it (CLEARED_INBOX) go to the new one. The old row must be a
    live driven row and the new id unknown (else ValueError: nothing moves). The keep-alive's step;
    not for MCP callers."""
    _runner_only(ctx, "session.cleared")
    old, new = store._session_id(old_session), store._session_id(new_session)
    if old == new:
        raise ValueError("a cleared session has a new id: old_session and new_session are the same")
    before = store.get_driven_session(conn, old)
    if before is None or before["kind"] not in DRIVEN_KINDS or before.get("ended_at"):
        raise ValueError(f"{old} has no live driven row ({'none' if before is None else before['kind']}"
                         f"{', ended' if before and before.get('ended_at') else ''}): nothing to follow")
    if store.get_driven_session(conn, new) is not None:
        raise ValueError(f"{new} has a driven row already: not a fresh session after a /clear")
    now = store.now_iso()
    store.upsert_driven_session(conn, old, ended_at=now)
    after = store.upsert_driven_session(conn, new, **{k: before[k] for k in CLEARED_COPY if before.get(k) is not None},
                                        started_at=now)
    projects = [str(r[0]) for r in conn.execute("SELECT name FROM projects WHERE manager_session=?", (old,))]
    for name in projects:
        store.update_project(conn, name, manager_session=new)
    marks = ",".join("?" for _ in CLEARED_INBOX)
    moved = conn.execute(f"UPDATE inbox_messages SET session_id=? WHERE session_id=? AND status IN ({marks})",
                         (new, old) + CLEARED_INBOX).rowcount
    runs_moved = store.move_run_session(conn, old, new)     # the agent run goes on in the same process (A4)
    out = dict(after or {}, cleared_from=old, projects=projects, inbox_moved=moved)
    if runs_moved:
        out["runs_moved"] = runs_moved
    return Result(out, new, dict(before, projects=projects), out)


# ---------------------------------------------------------------- compaction hand-offs (§5.5)

@action("handoff.write", "handoff")
def handoff_write(conn: sqlite3.Connection, ctx: Ctx, session_id: Any, body: Any, project: Any = None) -> Result:
    """A session's hand-off for its compacted self (D-144/D-155): validated by store.handoff_body.
    Any session may write its own, an autonomous one included (D-185: an agent's direct write);
    through MCP a session that names itself may not write another session's. Its own = any id of
    its "cleared" chain (D-328: the MCP server keeps its process's first id across /clears, the save
    prompt names the current one; store.session_family), nothing wider."""
    if ctx.session is not None and isinstance(session_id, str) \
            and session_id.strip() not in store.session_family(conn, ctx.session):
        raise Forbidden(f"a session writes only its own hand-off (this is {ctx.session}, not {session_id})")
    h = store.add_handoff(conn, session_id, body, project, created_by=ctx.actor)
    return Result(h, h["id"], None, h)


@action("handoff.consume", "handoff")
def handoff_consume(conn: sqlite3.Connection, ctx: Ctx, handoff_id: Any, start_key: Any) -> Result:
    """The runner injected the hand-off into the continue message of the start `start_key`:
    mark it (and the older unconsumed ones of the session) consumed. Not for MCP callers."""
    if ctx.via == "mcp":
        raise Forbidden("hand-offs are consumed by the runner, not through MCP")
    before = store.get_handoff(conn, store._position(handoff_id, "handoff id"))
    after = store.consume_handoff(conn, handoff_id, start_key)
    return Result(after, after["id"], before, after)


# ---------------------------------------------------------------- the one-time start insert (5e, docs/phase5e_plan.md §5)
#
# A line for one session's next run start that is neither the owner's (the inbox notes are his triaged
# messages) nor a hand-off: the cut-over's "AFClaude moved, these are the new paths" (tools/cutover_5e.py).
# One runner_state row per session: component `start_insert`, key `start_insert:<session id>`, payload
# {text, source, created_at, consumed_at} (+ consumed_by, or superseded_at/_by for an older record of a "cleared"
# chain whose newer one went out). start_insert.set writes it (set again = replaced, unconsumed);
# the keep-alive joins the unconsumed text into the start's continue, marked as a system line
# (keepalive.start_insert_line), and start_insert.consume stamps consumed_at once that start went out.
# Who: start_insert.set is the owner's (the cut-over's one-off container runs as `cli`, the host owner) and
# AFClaude's own task-manager's, like writers.set; never an editor or an agent (the line goes into a
# task-manager's start unasked); start_insert.consume is the runner's (INTERNAL).

START_INSERT_COMPONENT = "start_insert"
START_INSERT_TEXT_MAX = 4000      # bytes (UTF-8): with the held messages and the notes the start stays one tmux line
START_INSERT_SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def start_insert_key(session_id: object) -> str:
    """The runner_state path of a session's start insert (JSON array of the one key)."""
    if not isinstance(session_id, str) or not store.SESSION_ID_RE.match(session_id):
        raise ValueError(f"session_id must be a full session id (uuid), got {session_id!r}")
    return json.dumps([f"start_insert:{session_id}"])


def start_insert_get(conn: sqlite3.Connection, session_id: str) -> Optional[dict[str, Any]]:
    """The session's start insert record ({text, source, created_at, consumed_at}) or None. A row that is
    not such a record raises ValueError (D-235: the caller aborts the start)."""
    row = conn.execute("SELECT payload FROM runner_state WHERE account_id=? AND component=? AND path=?",
                       (store.DEFAULT_ACCOUNT, START_INSERT_COMPONENT, start_insert_key(session_id))).fetchone()
    if row is None:
        return None
    rec = json.loads(str(row[0]))
    if not (isinstance(rec, dict) and isinstance(rec.get("text"), str) and rec["text"].strip()
            and isinstance(rec.get("source"), str) and isinstance(rec.get("created_at"), str)
            and all(rec.get(k) is None or isinstance(rec.get(k), str) for k in ("consumed_at", "superseded_at"))):
        raise ValueError(f"the start insert of {session_id} is not a {{text, source, created_at, consumed_at}} record")
    return dict(rec)


def start_insert_pending(conn: sqlite3.Connection, session_id: str) -> list[tuple[str, dict[str, Any]]]:
    """The open (neither consumed nor superseded) start inserts of `session_id`'s "cleared" chain (D-328: written
    for the id the project named, read under the id it went on as), oldest first by created_at -> [(session id, record)]."""
    out = []
    for sid in store.session_family(conn, session_id):
        rec = start_insert_get(conn, sid) if store.SESSION_ID_RE.match(sid) else None
        if rec is not None and rec["consumed_at"] is None and rec.get("superseded_at") is None:
            out.append((sid, rec))
    return sorted(out, key=lambda p: str(p[1]["created_at"]))


@action("start_insert.set", "start_insert")
def start_insert_set(conn: sqlite3.Connection, ctx: Ctx, session_id: Any, text: Any, source: Any) -> Result:
    """Write (or replace) the session's one-time start insert, unconsumed. -> the record with its session_id.
    The audit row names the text by size and sha256 (the record is its only copy, as the inbox's)."""
    path = start_insert_key(session_id)
    body = store._text(text, "text", required=True).strip()
    if not body:
        raise ValueError("text must not be empty")
    if len(body.encode()) > START_INSERT_TEXT_MAX:
        raise ValueError(f"text is longer than {START_INSERT_TEXT_MAX} bytes (UTF-8)")
    # one line typed into a running session: a line break would submit the rest as its own unmarked prompt,
    # a control character (Ctrl-C, Esc) would reach the TUI, a bracket would close the system line's marker early
    bad = sorted({repr(c) for c in body if unicodedata.category(c) == "Cc" or c in "[]"})
    if bad:
        raise ValueError(f"text must be one line without control characters or square brackets (found {', '.join(bad)})")
    if not isinstance(source, str) or not START_INSERT_SOURCE_RE.match(source):
        raise ValueError("source must be a short name of [a-z0-9._-] (e.g. cutover-5e)")
    before = start_insert_get(conn, session_id)
    rec: dict[str, Any] = {"text": body, "source": source, "created_at": store.now_iso(), "consumed_at": None}
    store.state_set(conn, START_INSERT_COMPONENT, path, json.dumps(rec, ensure_ascii=False), ctx.actor, ctx.via)

    def audited(r: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
        return None if r is None else dict(r, text=_digest(str(r["text"])))
    return Result(dict(rec, session_id=session_id), session_id, audited(before), audited(rec))


@action("start_insert.consume", "start_insert")
def start_insert_consume(conn: sqlite3.Connection, ctx: Ctx, session_ids: Any, by: Any, superseded: Any = None) -> Result:
    """The runner's start `by` carried the start inserts of `session_ids`: stamp consumed_at and consumed_by
    (one-time). `superseded`: older open records of the same "cleared" chain that did NOT go out (the newest one
    did): superseded_at and superseded_by, consumed_at stays null. A missing record or one already consumed or
    superseded raises (it went out once more, or never existed). Not for MCP."""
    _runner_only(ctx, "consuming a start insert")
    if not isinstance(session_ids, list) or not session_ids:
        raise ValueError("session_ids must be a non-empty list of session ids")
    if superseded is None:
        superseded = []
    if not isinstance(superseded, list) or set(superseded) & set(session_ids):
        raise ValueError("superseded must be a list of session ids other than session_ids")
    who = _short(by, "by", INBOX_VIA_MAX)
    now = store.now_iso()
    befores: dict[str, Any] = {}
    afters: dict[str, Any] = {}
    for sid, how in [(s, "consumed") for s in session_ids] + [(s, "superseded") for s in superseded]:
        rec = start_insert_get(conn, sid)
        if rec is None:
            raise store.NotFound(f"no start insert for {sid}")
        done = rec["consumed_at"] or rec.get("superseded_at")
        if done is not None:
            raise Conflict(f"the start insert of {sid} was consumed or superseded already ({done})")
        change = {f"{how}_at": now, f"{how}_by": who}
        store.state_set(conn, START_INSERT_COMPONENT, start_insert_key(sid),
                        json.dumps(dict(rec, **change), ensure_ascii=False), ctx.actor, ctx.via)
        befores[sid] = {f"{how}_at": None}
        afters[sid] = change
    return Result({"consumed": list(session_ids), "superseded": list(superseded), "at": now},
                  ",".join(afters)[:300], befores, afters)


# ---------------------------------------------------------------- the owner's inbox (D-178, D-241)
#
# The owner's messages to the task-manager (store.inbox_messages; inbox.py, inbox_api.py). The row
# holds the text as typed and is its only copy (D-241): the audit rows name a text by its size and
# sha256, never repeat it. inbox.post is the owner's (the dashboard, the CLI); the triage and the
# delivery steps are the runner's (inbox_api.py's worker, the keep-alive), never MCP's; inbox.reply
# is the task-manager's answer (`tasks.py inbox reply`, --needs-input when the reply waits for the
# owner); inbox.dismiss is the owner's: an answered thread leaves the dashboard (D-304, D-324). A
# follow-up the owner writes in a thread's card, or under a message that waits for its reply (D-377), is an
# inbox.post with `parent`; a reply to a notice (D-409) is an inbox.post with `notice`: the notice's one thread.

INBOX_REASON_MAX = 300
INBOX_ERROR_MAX = 1000
INBOX_VIA_MAX = 200
NEW_PROJECT_REASON = "the project's task-manager is not created yet: its first start takes it along"


def _digest(text: str | None) -> dict[str, Any] | None:
    if text is None:
        return None
    return {"chars": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}


def _inbox_audit(m: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A message for the audit row: every field but the texts, which are named by size and sha256. Kept
    verbatim: `options`, the suggested answers of the newest reply (D-440), short wording of the task-manager's
    that a click of the owner is checked against."""
    if m is None:
        return None
    out = {k: v for k, v in m.items() if k not in ("text", "answer", "answer_parts", "triage_usage", "notice_quote")
           and not (k == "decision_id" and v is None)}
    out.update(text=_digest(m.get("text")), answer=_digest(m.get("answer")))
    replies = store.inbox_replies(m)
    if replies and replies[-1].get("options"):
        out["options"] = replies[-1]["options"]
    return out


def _inbox_change(before: store.Row, after: store.Row) -> Result:
    return Result(after, after["id"], _inbox_audit(before), _inbox_audit(after))


def _runner_only(ctx: Ctx, what: str) -> None:
    if ctx.via == "mcp":
        raise Forbidden(f"{what} is the runner's step (inbox_api.py, the keep-alive), not for MCP callers")


def _short(value: Any, what: str, limit: int, required: bool = True) -> str | None:
    t = store._text(value, what, required=required)
    if t is not None and len(t) > limit:
        t = t[:limit - 3] + "..."
    return t


def _inbox_session(conn: sqlite3.Connection, project: Any = None) -> str:
    """The task-manager session a message for `project` (a name, id or directory; None: the first project's
    task-manager, rank order, D-064) goes to. A project that has none yet: its new_project_session, where the
    message waits for the first start (D-230). No task-manager at all: ValueError (D-235), never a guess."""
    if project is not None:
        p = store.get_project(conn, project)
        if p is None:
            raise ValueError(f"unknown project {project!r}")
        if not p.get("manager_session"):
            return store.new_project_session(p["id"])
        return str(p["manager_session"])
    tms = store.manager_sessions(conn)
    if not tms:
        raise ValueError("no project has a task-manager session: nowhere to post to")
    return str(tms[0]["session"])


def _notice_session(conn: sqlite3.Connection, n: Mapping[str, Any]) -> str:
    """D-409: the task-manager a reply to notice `n` goes to: its project's, for an install-wide notice AFClaude's
    own. No AFClaude project on this install: ValueError (D-235), never another project's."""
    pid = n["project_id"] if n["project_id"] is not None else permissions.afclaude_project_id(conn)
    if pid is None:
        raise ValueError("this notice belongs to no project and no AFClaude project is registered: "
                         "nowhere to send the reply")
    return _inbox_session(conn, int(pid))


def _notice_quote(n: Mapping[str, Any]) -> str:
    """D-409: the notice's title and text as stored with a reply to it (inbox_messages.notice_quote)."""
    return json.dumps({"title": n["title"], "text": n["text"]}, ensure_ascii=False)


@action("inbox.post", "inbox")
def inbox_post(conn: sqlite3.Connection, ctx: Ctx, text: Any, session_id: Any = None, project: Any = None,
               parent: Any = None, notice: Any = None, option: Any = False, seen: Any = None,
               decision: Any = None, files: Any = None) -> Result:
    """A message from the owner to a task-manager, pending until the triage sorts it. The target is a
    project (its task-manager from the registry, phase 3b S3) or a session id; with neither, the first
    project's task-manager (rank order, D-064: AFClaude today). A project without a task-manager session
    yet, or no task-manager at all, is an error (D-235), not a guess. `parent`: the id of a message of a
    thread: the text is a follow-up in that thread (D-324), for the thread's own session, linked to the
    thread's first message. The first message is answered or still waiting for its reply (D-377: the owner
    adds to a message that was not answered yet, as to an answered one); a failed one is retried first.
    `notice`: the id of a notice still shown: the text is the owner's reply to it (D-409). The first reply
    starts the notice's thread (notices of no project: AFClaude's task-manager), later ones follow it up.
    `option`: the follow-up is a click on a suggested answer of the thread's newest reply (D-440): `text` must be
    one still offered, and it is stored as origin option (the task-manager's wording, not the owner's typed words).
    `seen`: with `option` only, and required then: how many replies the clicked card showed. With more by now the
    click is refused: a newer reply may offer the same text under another question.
    `decision` (X3): an id, the text is about that decision and goes to its project's task-manager (for all projects:
    AFClaude's own), in the decision's one thread; or "new", a new decision for `project` (none: all projects). Only
    from who may change a decision there (D-735). A follow-up in such a thread stays about the decision."""
    ids = _file_ids(files)
    if ids and (option or decision is not None):
        raise ValueError("a suggested answer and a message about a decision carry no file")
    if decision is not None:
        if any(x is not None for x in (session_id, parent, notice)) or option:
            raise ValueError("a message about a decision names nothing else")
        return _post_about(conn, ctx, text, decision, project)
    if not isinstance(option, bool):
        raise ValueError(f"option must be true or false, got {option!r}")
    if option and (parent is None or notice is not None):
        raise ValueError("a suggested answer is a follow-up: name its thread (parent)")
    _check_seen(seen)
    if option != (seen is not None):
        raise ValueError("seen (the replies the card showed) goes with a suggested answer: both or neither")
    if session_id is not None and project is not None:
        raise ValueError("name a project or a session, not both")
    root_id = notice_id = sid = quote = about = None
    if notice is not None:
        if session_id is not None or project is not None or parent is not None:
            raise ValueError("a reply to a notice goes to the notice's task-manager: name no project, session "
                             "or parent")
        n = store.notice_row(conn, notice)
        if n["dismissed_at"] is not None:
            raise store.InvalidTransition(f"notice #{n['id']} was dismissed: write it in the message box instead")
        root = store.inbox_notice_root(conn, n["id"])
        if root is None:
            sid, notice_id, quote = _notice_session(conn, n), n["id"], _notice_quote(n)
        else:
            parent = root["id"]
    if parent is not None:
        if session_id is not None or project is not None:
            raise ValueError("a follow-up goes to its thread's task-manager: name no project or session")
        p = store.inbox_row(conn, parent)
        root = store.inbox_row(conn, p["parent_id"]) if p["parent_id"] is not None else p
        if root["status"] == "error":
            raise store.InvalidTransition(f"inbox message #{root['id']} failed: retry it before following it up")
        sid, root_id = current_session(conn, root["session_id"]), root["id"]
        about = root.get("decision_id")
        if about is not None:
            _require_decider(conn, ctx, _about_project(conn, about))
        if option:
            import inbox     # late: inbox imports actions
            rows = store.inbox_thread_rows(conn, root_id)
            if _unshown_replies(rows, seen) or text not in inbox.offered_options(rows):
                raise store.InvalidTransition("that suggested answer is no longer offered")
        if root["notice_id"] is not None:    # D-409: what the owner saw: the notice if shown, else the card's quote
            shown = store.get_notice(conn, root["notice_id"])
            quote = _notice_quote(shown) if shown is not None and shown["dismissed_at"] is None else root["notice_quote"]
    elif sid is None:
        sid = session_id if session_id is not None else _inbox_session(conn, project)
    m = store.add_inbox(conn, text, sid, ctx.actor, parent_id=root_id, notice_id=notice_id, notice_quote=quote,
                        noted=NEW_PROJECT_REASON if store.new_project_id(sid) is not None else None,
                        origin="option" if option else "typed", decision_id=about)
    audit = _inbox_audit(m)
    if ids:
        store.attach_files(conn, ids, m["id"], ctx.actor)
        audit = {**(audit or {}), "files": ids}
    return Result(m, m["id"], None, audit)


def _file_ids(files: Any) -> list[int]:
    if files is None:
        return []
    if not isinstance(files, list) or not all(type(i) is int for i in files) or len(set(files)) != len(files):
        raise ValueError("files must be a list of upload ids, each once")
    if len(files) > store.FILES_PER_MESSAGE:
        raise ValueError(f"At most {store.FILES_PER_MESSAGE} files go with one message.")
    return files


# ---------------------------------------------------------------- files (D-451, D-579; files.py)

@action("file.add", "file")
def file_add(conn: sqlite3.Connection, ctx: Ctx, name: Any, mime: Any, size: Any, sha256: Any,
             staged: Any) -> Result:
    """A whole upload (files.Incoming: `staged`, its name in the tmp folder) gets its name and its row. Only the
    web process's upload endpoint calls it: mime, size and hash are its own reading of the bytes."""
    import files as files_mod
    if mime not in files_mod.EXT or type(size) is not int or size < 0 or not re.fullmatch(r"[0-9a-f]{64}", str(sha256)):
        raise ValueError("not a stored upload")
    clean = files_mod.clean_name(str(name))
    file_id = store.add_file(conn, clean, mime, size, sha256, ctx.actor)
    files_mod.keep(files_mod.folder(conn), str(staged), files_mod.blob_name({"sha256": sha256, "mime": mime}))
    return Result({"id": file_id, "name": clean, "mime": mime, "bytes": size}, file_id, None,
                  {"mime": mime, "bytes": size, "sha256": sha256})


@action("file.prune", "file")
def file_prune(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """Daily, with log.prune: the uploads no message took within a day (files.sweep then removes their bytes)."""
    import files as files_mod
    ids = store.prune_files(conn, _iso(store._utcnow() - timedelta(seconds=files_mod.UNSENT_S)))
    return Result({"removed": len(ids), "ids": ids}, "files", None, {"ids": ids}, changed=True)


REMOVE_REASON_MAX = DASHBOARD_LIMITS["reason"]
REMOVED_NOTE = ("It is gone from AFClaude now; backups made before today still hold it until they are themselves "
                "removed.")
KEPT_NOTE = "Bytes another message still has stay on the disk."


def _row_ids(value: Any) -> list[int]:
    items = [] if value is None else value
    if not isinstance(items, list) or any(type(i) is not int for i in items) or len(set(items)) != len(items):
        raise ValueError("ids must be a list of numbers, each once")
    return items


@action("file.remove", "file")
def file_remove(conn: sqlite3.Connection, ctx: Ctx, reason: Any, files: Any = None, pictures: Any = None) -> Result:
    """Remove named files and pictures for good (D-733: a person, or Claude by itself once one has served its
    purpose). The message, question or notice stays and says so. The caller runs files.sweep afterwards."""
    file_ids, picture_ids = _row_ids(files), _row_ids(pictures)
    if not file_ids and not picture_ids:
        raise ValueError("name at least one file or picture")
    why = " ".join(owner_words.clean_text(reason).split()) if isinstance(reason, str) else ""
    if not why or len(why) > REMOVE_REASON_MAX:
        raise ValueError(f"a removal needs a short reason (at most {REMOVE_REASON_MAX} characters)")
    store.mark_removed(conn, "files", file_ids, ctx.actor, why)
    store.mark_removed(conn, "pictures", picture_ids, ctx.actor, why)
    kept = [i for i in file_ids if conn.execute(
        "SELECT 1 FROM files WHERE removed_at IS NULL AND sha256=(SELECT sha256 FROM files WHERE id=?)", (i,)).fetchone()]
    out = {"files": file_ids, "pictures": picture_ids, "reason": why, **({"kept": kept} if kept else {})}
    note = (KEPT_NOTE if kept and len(kept) == len(file_ids) and not picture_ids
            else f"{REMOVED_NOTE} {KEPT_NOTE}" if kept else REMOVED_NOTE)
    return Result({**out, "kept": kept, "note": note}, "files", None, out, changed=True)


@action("file.compress", "file")
def file_compress(conn: sqlite3.Connection, ctx: Ctx, files: Any = None, pictures: Any = None) -> Result:
    """Rewrite named files and pictures smaller, losslessly. `files`: what files.compressed wrote ({id, old,
    sha256, size, staged}); the new bytes get their name before the rows name them, the old ones go with
    files.sweep. Every row with the same content changes with the named one (else nothing would be freed).
    `pictures`: ids. `saved`: what the disk gets back."""
    import files as files_mod
    items, picture_ids, saved = files or [], _row_ids(pictures), 0
    changed: list[int] = []
    for item in items:
        row = store.get_file(conn, item["id"])
        if row is None or row["removed_at"] or row["sha256"] != item["old"] or not 0 <= item["size"] < row["bytes"]:
            raise ValueError(f"file #{item['id']} changed meanwhile; look again")
        files_mod.keep(files_mod.folder(conn), str(item["staged"]),
                       files_mod.blob_name({"sha256": item["sha256"], "mime": row["mime"]}))
        # bytes that another file already has cost nothing more
        there = conn.execute("SELECT 1 FROM files WHERE sha256=? AND removed_at IS NULL", (item["sha256"],)).fetchone()
        changed += [int(r[0]) for r in conn.execute(
            "SELECT id FROM files WHERE sha256=? AND removed_at IS NULL ORDER BY id", (item["old"],))]
        conn.execute("UPDATE files SET sha256=?, bytes=? WHERE sha256=? AND removed_at IS NULL",
                     (item["sha256"], item["size"], item["old"]))
        saved += row["bytes"] - (0 if there else item["size"])
    for number in picture_ids:
        found = store.get_picture(conn, number)
        small = files_mod.smaller_png(found[1]) if found and found[0] == "image/png" else None
        if found is None or small is None:
            raise ValueError(f"picture #{number} can't be made smaller here; it can only be removed")
        conn.execute("UPDATE pictures SET data=?, bytes=?, sha256=? WHERE id=?",
                     (small, len(small), hashlib.sha256(small).hexdigest(), number))
        saved += len(found[1]) - len(small)
    if not items and not picture_ids:
        raise ValueError("name at least one file or picture")
    out = {"files": changed, "pictures": picture_ids, "saved": saved}
    return Result(out, "files", None, out, changed=True)


def _about_project(conn: sqlite3.Connection, about: str) -> int | None:
    """The project of what a message's decision_id names now, None: all projects."""
    if about.startswith("new:"):
        return None if about == "new:all" else int(about[4:])
    pid: int | None = _decision_row(conn, about)["project_id"]
    return pid


def _require_decider(conn: sqlite3.Connection, ctx: Ctx, pid: int | None) -> None:
    if not owner_words.may_speak(conn, ctx.actor, pid):
        raise Forbidden("Only an owner can change a decision that holds for all projects." if pid is None
                        else "Only someone who may write in this project can change its decisions.")


def _post_about(conn: sqlite3.Connection, ctx: Ctx, text: Any, decision: Any, project: Any) -> Result:
    """inbox.post about a decision (X3)."""
    if decision == "new":
        pid = None if project is None else _project_of(conn, project)
        about = "new:all" if pid is None else f"new:{pid}"
    else:
        if project is not None:
            raise ValueError("a message about a decision goes to that decision's project: name none")
        cur = _decision_row(conn, decision)
        about, pid = str(cur["id"]), cur["project_id"]
    _require_decider(conn, ctx, pid)
    home = pid if pid is not None else permissions.afclaude_project_id(conn)
    if home is None:
        raise ValueError("no AFClaude project is registered: nowhere to send this")
    sid = _inbox_session(conn, home)
    root = None
    if decision != "new":        # one thread a decision, while its task-manager is the same
        root = next((m for m in reversed(store.decision_messages(conn, about))
                     if m["parent_id"] is None and m["status"] != "error"
                     and current_session(conn, m["session_id"]) == current_session(conn, sid)), None)
    m = store.add_inbox(conn, text, sid, ctx.actor, parent_id=None if root is None else root["id"], decision_id=about,
                        noted=NEW_PROJECT_REASON if store.new_project_id(sid) is not None else None)
    return Result(m, m["id"], None, _inbox_audit(m))


def _project_of(conn: sqlite3.Connection, project: Any) -> int:
    p = store.get_project(conn, project, nearest=False)
    if p is None:
        raise store.NotFound(f"no project {project!r}")
    return int(p["id"])


@action("inbox.triage", "inbox")
def inbox_triage(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, verdict: Any, reason: Any,
                 cost_usd: Any = None, usage: Any = None) -> Result:
    """The Haiku verdict (D-241): "note" -> noted (it waits for the next message into the session),
    "now" -> stays pending until it is delivered."""
    _runner_only(ctx, "the triage")
    store._enum(verdict, store.INBOX_VERDICTS, "verdict")
    if cost_usd is not None and (isinstance(cost_usd, bool) or not isinstance(cost_usd, (int, float))):
        raise ValueError(f"cost_usd must be a number, got {cost_usd!r}")
    if usage is not None and not isinstance(usage, dict):
        raise ValueError("usage must be an object")
    before = store.inbox_row(conn, message_id)
    if before["verdict"] is not None:
        raise store.InvalidTransition(f"inbox message #{before['id']} was already triaged ({before['verdict']})")
    after = store.update_inbox(conn, before["id"], ("pending",), verdict=verdict,
                               verdict_reason=_short(reason, "reason", INBOX_REASON_MAX),
                               triaged_at=store.now_iso(), triage_cost_usd=cost_usd, triage_usage=usage,
                               status="noted" if verdict == "note" else "pending",
                               hold=None, hold_since=None, retry_after=None)   # a triage hold is over
    return _inbox_change(before, after)


@action("inbox.triage_hold", "inbox")
def inbox_triage_hold(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, reason: Any, retry_after: Any,
                      attempts: Any = None) -> Result:
    """The triage call failed for a cause that passes by itself (the account's usage limit, D-244; the login, a
    timeout, an overloaded API, D-355): the message stays pending and untriaged, held until `retry_after` (an ISO
    time: the limit's reset, or a backoff), then triaged again. `attempts` (D-355): the failed calls so far, kept on
    the message (the worker's retry cap); not given: unchanged."""
    _runner_only(ctx, "a triage hold")
    if attempts is not None and (isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0):
        raise ValueError(f"attempts must be a non-negative integer, got {attempts!r}")
    text = store._text(retry_after, "retry_after", required=True)
    try:
        at = store.parse_iso(text)
    except ValueError:
        at = None
    if at is None or at.tzinfo is None:
        raise ValueError(f"retry_after must be an ISO time with a zone, got {retry_after!r}")
    before = store.inbox_row(conn, message_id)
    if before["status"] != "pending" or before["verdict"] is not None:
        raise store.InvalidTransition(f"inbox message #{before['id']} is not waiting for its triage "
                                      f"(status {before['status']}, verdict {before['verdict']})")
    after = store.update_inbox(conn, before["id"], ("pending",), hold=_short(reason, "reason", INBOX_REASON_MAX),
                               hold_since=before["hold_since"] or store.now_iso(), retry_after=store.iso(at),
                               triage_attempts=before["triage_attempts"] if attempts is None else attempts)
    return _inbox_change(before, after)


def _pending_now(conn: sqlite3.Connection, message_id: Any) -> store.Row:
    m = store.inbox_row(conn, message_id)
    if m["status"] != "pending" or m["verdict"] != "now":
        raise store.InvalidTransition(f"inbox message #{m['id']} is not waiting for delivery "
                                      f"(status {m['status']}, verdict {m['verdict']})")
    return m


@action("inbox.hold", "inbox")
def inbox_hold(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, reason: Any) -> Result:
    """A "now" message can't be typed in yet (the owner is typing, a compaction runs, ...): why,
    and since when (kept while the reason stays the same: a no-op, no audit row)."""
    _runner_only(ctx, "a delivery hold")
    before = _pending_now(conn, message_id)
    why = _short(reason, "reason", INBOX_REASON_MAX)
    if before["hold"] == why:
        return Result(before, before["id"], None, None, changed=False)
    after = store.update_inbox(conn, before["id"], ("pending",), hold=why,
                               hold_since=before["hold_since"] or store.now_iso())
    return _inbox_change(before, after)


@action("inbox.defer", "inbox")
def inbox_defer(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, reason: Any) -> Result:
    """A "now" message whose writer may not wake the task-manager any more (D-186, the role as it is at the
    delivery) and no session of it at work: noted, it goes with the next message."""
    _runner_only(ctx, "a deferral")
    before = _pending_now(conn, message_id)
    after = store.update_inbox(conn, before["id"], ("pending",), status="noted", verdict="note",
                               verdict_reason=_short(reason, "reason", INBOX_REASON_MAX), hold=None, hold_since=None)
    return _inbox_change(before, after)


@action("inbox.deliver", "inbox")
def inbox_deliver(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, plan: Any) -> Result:
    """A "now" message was typed into the session (D-186) with the send plan `plan`."""
    _runner_only(ctx, "the delivery")
    before = _pending_now(conn, message_id)
    after = store.update_inbox(conn, before["id"], ("pending",), status="delivered", delivered_at=store.now_iso(),
                               delivered_via=_short(plan, "plan", INBOX_VIA_MAX), hold=None)
    return _inbox_change(before, after)


@action("inbox.redeliver", "inbox")
def inbox_redeliver(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, reason: Any) -> Result:
    """A delivered "now" message whose turn was refused for an expired Claude login (D-685): nobody read it, so it waits
    again (why: `reason`) and goes in once more after the sign-in; a note that went along is noted again."""
    _runner_only(ctx, "a new delivery")
    before = store.inbox_row(conn, message_id)
    if before["status"] == "included":
        return _inbox_change(before, store.update_inbox(conn, before["id"], ("included",), status="noted",
                                                        included_at=None, included_by=None))
    after = store.update_inbox(conn, before["id"], ("delivered",), status="pending", delivered_at=None, delivered_via=None,
                               hold=_short(reason, "reason", INBOX_REASON_MAX), hold_since=store.now_iso())
    return _inbox_change(before, after)


@action("inbox.include", "inbox")
def inbox_include(conn: sqlite3.Connection, ctx: Ctx, message_ids: Any, by: Any) -> Result:
    """Noted messages went into the session with the message `by` (a start, a compaction's
    hand-off, a delivered "now" message, the owner's next prompt through the UserPromptSubmit hook, D-393):
    noted -> included. A message already included (the other of those paths was first) is done, not an error:
    left out of the result (and the audit); a message in any other state still raises. -> the rows this call
    marked."""
    _runner_only(ctx, "an inclusion")
    if not isinstance(message_ids, list) or not message_ids:
        raise ValueError("message_ids must be a non-empty list of message ids")
    who = _short(by, "by", INBOX_VIA_MAX)
    now = store.now_iso()
    befores, afters = [], []
    for mid in message_ids:
        b = store.inbox_row(conn, mid)
        if b["status"] == "included":
            continue
        try:
            a = store.update_inbox(conn, b["id"], ("noted",), status="included", included_at=now, included_by=who)
        except store.InvalidTransition:
            if store.inbox_row(conn, mid)["status"] == "included":    # included between the read and the update
                continue
            raise
        befores.append(b)
        afters.append(a)
    if not afters:
        return Result([], None, None, None, changed=False)
    return Result(afters, ",".join(str(a["id"]) for a in afters),
                  [{"id": b["id"], "status": b["status"]} for b in befores],
                  [{"id": a["id"], "status": a["status"], "included_by": who} for a in afters])


@action("inbox.fail", "inbox")
def inbox_fail(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, error: Any) -> Result:
    """The triage or the delivery failed (D-235): the message shows the error on the dashboard
    until the owner retries it; it is never dropped."""
    _runner_only(ctx, "a failure")
    before = store.inbox_row(conn, message_id)
    after = store.update_inbox(conn, before["id"], ("pending", "delivered"), status="error",
                               error=_short(error, "error", INBOX_ERROR_MAX), error_at=store.now_iso(), hold=None,
                               retry_after=None)
    return _inbox_change(before, after)


@action("inbox.retry", "inbox")
def inbox_retry(conn: sqlite3.Connection, ctx: Ctx, message_id: Any) -> Result:
    """The owner retries a failed message: pending again (triaged again if it has no verdict yet,
    otherwise delivered or noted per its verdict). The old error stays in the audit row. A message
    to a session cleared since goes to the id it goes on as (current_session, D-328)."""
    before = store.inbox_row(conn, message_id)
    status = "noted" if before["verdict"] == "note" else "pending"
    cur = current_session(conn, before["session_id"])
    if cur != before["session_id"] and before["status"] == "error":
        conn.execute("UPDATE inbox_messages SET session_id=? WHERE id=?", (cur, before["id"]))
    after = store.update_inbox(conn, before["id"], ("error",), status=status, error=None, error_at=None,
                               hold=None, hold_since=None, retry_after=None, triage_attempts=0)   # D-355: a fresh retry budget
    return _inbox_change(before, after)


@action("inbox.reply", "inbox")
def inbox_reply(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, answer: Any, needs_input: Any = False,
                pictures: Any = None, options: Any = None) -> Result:
    """The task-manager's answer, shown on the dashboard. A second reply is its own entry (D-387: its own bubble) and
    brings a dismissed thread back (D-304). `needs_input` (D-324): the reply asks the owner something or waits
    for their decision; its thread then shows under "Needs your input" until the owner answers or dismisses it.
    Each reply sets the flag anew: a later one without it clears it. pictures: see pictures.py; they belong to
    this reply's bubble.
    `options` (D-440): suggested answers the owner can send with a click, only with needs_input; each names with a
    verb what it approves (store.reply_options). Like the flag, they are the newest reply's: each reply sets them
    anew."""
    checked = pictures_mod.prepare(pictures)
    text = store._text(answer, "answer", required=True)
    if len(text) > store.INBOX_TEXT_MAX:
        raise ValueError(f"answer is too long ({len(text)} > {store.INBOX_TEXT_MAX} characters)")
    if not isinstance(needs_input, bool):
        raise ValueError(f"needs_input must be true or false, got {needs_input!r}")
    suggested = store.reply_options(options)
    if suggested and not needs_input:
        raise ValueError("options are suggested answers to a reply that waits for the owner: they need needs_input "
                         "(--needs-input)")
    before = store.inbox_row(conn, message_id)
    full = f"{before['answer']}\n\n{text}" if before["answer"] else text
    now = store.now_iso()
    part: dict[str, Any] = {"text": text, "at": now}
    if suggested:
        part["options"] = suggested     # D-440: on the reply itself, so a later reply never inherits them
    parts = [*store.inbox_replies(before), part]                           # D-387: each reply stays its own entry
    after = store.update_inbox(conn, before["id"], ("pending", "delivered", "noted", "included", "answered"),
                               status="answered", answer=full, answered_at=now, hold=None,
                               answer_parts=json.dumps(parts, ensure_ascii=False),
                               dismissed_at=None, needs_input=int(needs_input))
    res = _inbox_change(before, after)
    if checked:
        added = store.add_pictures(conn, checked, ctx.actor, inbox_id=before["id"], reply=len(parts) - 1)
        res = Result({**res.result, "pictures": added}, res.target_id, res.before, {**res.after, "pictures": added})
    return res


def _check_seen(seen: Any) -> None:
    """The `seen` of a dismissal or a suggested answer: None, or how many replies the card showed."""
    if seen is not None and (isinstance(seen, bool) or not isinstance(seen, int) or seen < 0):
        raise ValueError(f"seen must be a number of replies, got {seen!r}")


def _unshown_replies(rows: list[store.Row], seen: int | None) -> bool:
    """The thread of `rows` has more replies than the card showed (the page can be minutes old).
    `seen` None (the CLI, an old page): not checked."""
    return seen is not None and sum(len(store.inbox_replies(m)) for m in rows) > seen


@action("inbox.dismiss", "inbox")
def inbox_dismiss(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, seen: Any = None) -> Result:
    """The owner dismisses an answered thread (its first message, even a failed one; a reply on a follow-up answers it too, D-377): it leaves the dashboard (D-304, D-324) until
    a follow-up, or a reply to one, comes after. `seen`: how many replies the dismissed card showed (as
    notice.dismiss); when the thread has more by now, nothing is dismissed and the result says `kept`."""
    _check_seen(seen)
    before = store.inbox_row(conn, message_id)
    if before["parent_id"] is not None:
        raise store.InvalidTransition(f"inbox message #{before['id']} is a follow-up: dismiss its thread "
                                      f"#{before['parent_id']}")
    if before["notice_id"] is not None:                # D-409: the notice's card shows the thread
        n = store.get_notice(conn, before["notice_id"])
        if n is not None and n["dismissed_at"] is None:
            raise store.InvalidTransition(f"inbox message #{before['id']} is a reply to notice #{n['id']}, which is "
                                          "still shown: dismiss the notice")
    if before["dismissed_at"] is not None and not store.inbox_revived(conn, before):
        raise store.InvalidTransition(f"inbox message #{before['id']} is already dismissed")
    if not store.inbox_thread_answered(conn, before["id"]):     # D-377: a reply on a follow-up answers the thread too
        raise store.InvalidTransition(f"inbox message #{before['id']} has no reply yet: nothing to dismiss")
    if _unshown_replies(store.inbox_thread_rows(conn, before["id"]), seen):
        return Result({**before, "kept": True}, before["id"], before, before, changed=False)
    after = store.update_inbox(conn, before["id"], ("pending", "delivered", "noted", "included", "answered", "error"),
                               dismissed_at=store.now_iso())
    return _inbox_change(before, after)


# ---------------------------------------------------------------- notices for the owner (D-306)
#
# A notice is a title and a short text on the dashboard's "Needs your input" section until the owner
# dismisses it: anything meant for the owner that is not an immediate chat answer. notice.post is the
# task-manager's (`tasks.py notice post`, MCP afclaude_notice), notice.dismiss the owner's (the inbox
# API, the CLI) and, for its own out-of-date ones, the task-manager's (D-564). A review report doc (review:*) with a "For the owner" section writes its own notice
# (review_notice below, from doc.set and doc.sync; only that section reaches the page, D-347),
# audited as notice.post / notice.update in the doc action's transaction.

REVIEW_SUMMARY_MAX = 1200          # characters of a review's owner part in its notice


# D-345/D-347: a notice the task-manager writes for the owner is plain words. Each rule is (regex,
# what the owner can't read); the first match of every rule is named in the refusal. Review notices
# (review_notice) are generated: they get the same check in readable_notice, with a fixed sentence instead of a refusal.
NOTICE_JARGON = (
    (re.compile(r"\b[DPQ]-\d+\b|(?<![\w&])#\d+\b"), "an internal id (decision, proposal, question or message number)"),
    (re.compile(r"\btasks\.py\b|\bgit\s+(?:merge|rebase|cherry-pick|checkout|push|log|diff)\b"), "a command"),
    (re.compile(r"\b[\w./-]+\.(?:py|sh|js|json|md|html|sql|db|ya?ml|toml)(?::\d+)?\b"), "a file name or file:line reference"),
    (re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"), "a commit hash"),
    (re.compile(r"\b(?:feature|fix|hotfix|wt|work)/[\w.-]+|\bAFClaude-wt-[\w.-]+|\bMerge branch\b", re.I), "a branch or worktree name"),
    (re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"), "a code identifier (with underscores)"),
    (re.compile(r"\b[HML]\d{1,2}\b"), "a review finding label"),
    (re.compile(r"^\W*nothing (?:for you )?to do\W*$", re.I | re.M), "a 'Nothing to do' line (the owner sees there is no answer field)"),
)


LINK_RE = re.compile(r"\bhttps?://[^\s<>()\[\]]+", re.I)        # a full address the owner can press (D-428)


def notice_unreadable(title: object, text: object) -> list[str]:
    """What in an owner notice the owner can't read or act on (D-345/D-347): one line per finding,
    empty when it is plain words. A block to copy (owner_text.BLOCK: a command the owner pastes, D-676/D-680) and
    a full https address (D-428) are not checked."""
    import owner_text
    out = []
    for where, value in (("title", title), ("text", text)):
        s = LINK_RE.sub(" ", owner_text.outside_blocks(str(value)))
        for rx, what in NOTICE_JARGON:
            m = rx.search(s)
            if m:
                out.append(f"{where}: {m.group(0).strip()!r} is {what}")
    return out


@action("notice.post", "notice")
def notice_post(conn: sqlite3.Connection, ctx: Ctx, title: Any, text: Any, project: Any = None,
                pictures: Any = None, replaces: Any = None, reason: Any = None) -> Result:
    """A notice for the owner (D-306): `title`, `text` (the full content, D-279), optionally about
    one project. It stays on the dashboard until the owner dismisses it. Refused when it holds
    something the owner can't read (D-345/D-347, notice_unreadable): write what happened, what it
    means for them and what they can do, in plain words. pictures: see pictures.py; their captions are checked
    like the text. replaces: a shown notice this one updates; it is dismissed with `reason` in the same
    transaction, by the rules of notice.dismiss (D-564)."""
    if reason is not None and replaces is None:
        raise ValueError("a reason goes with replaces: the notice this one updates")
    checked = pictures_mod.prepare(pictures)
    captions = [p["caption"] for p in checked if p["caption"]]
    problems = notice_unreadable(title, "\n".join([text, *captions]) if captions and isinstance(text, str) else text)
    if problems:
        raise ValueError("notice refused, the owner can't read it (D-345): " + "; ".join(problems) +
                         ". Rephrase in plain words: what happened, what it means for the owner, what they can do "
                         "(no ids, commands, file names, hashes, branch names or code names; no 'Nothing to do' line).")
    pid = store._project_row(conn, project)["id"] if project is not None else None
    n = store.add_notice(conn, title, text, pid, ctx.actor)
    if checked:
        n = {**n, "pictures": store.add_pictures(conn, checked, ctx.actor, notice_id=n["id"])}
    if replaces is not None:
        old = store.notice_row(conn, replaces)
        gone = _dismiss_notice(conn, ctx, old, reason, None, n["id"], None)
        _audit_row(conn, ctx, "notice.dismiss", "notice", old["id"], *Result(None, None, old, gone).audit_pair())
    return Result(n, n["id"], None, n)


@action("notice.post_once", "notice")
def notice_post_once(conn: sqlite3.Connection, ctx: Ctx, title: Any, text: Any, source: Any) -> Result:
    """A runner's install-wide notice for the owner, once per `source` (the notices' unique key, e.g. one per
    new Claude model without a price, D-382): a notice with that source already there, shown or dismissed, is
    left as it is (a no-op, no audit row). Refused like notice.post when the owner can't read it (D-345/D-347).
    -> {"posted": True when it was posted now, "notice": the notice}."""
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string")
    problems = notice_unreadable(title, text)
    if problems:
        raise ValueError("notice refused, the owner can't read it (D-345): " + "; ".join(problems))
    before = store.notice_by_source(conn, source)
    if before is not None:
        return Result({"posted": False, "notice": before}, before["id"], before, before, changed=False)
    n = store.add_notice(conn, title, text, None, ctx.actor, source=source)
    return Result({"posted": True, "notice": n}, n["id"], None, n)


# ---- refused permission prompts (D-425; permission_log.py)

@action("refusal.import", "refusal")
def refusal_import(conn: sqlite3.Connection, ctx: Ctx, rows: Any) -> Result:
    """The hook's log lines (permission_log.parse) into the database, each once (its uid). The project: the one the
    session is the task-manager of, else the one its folder is in, else none. -> {"new": how many were new}."""
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    new = 0
    for e in rows:
        cwd = str(e.get("cwd") or "")
        p = store.session_project(conn, str(e.get("session") or "")) or (store.get_project(conn, cwd) if cwd.startswith("/") else None)
        new += store.add_refusal(conn, e, int(p["id"]) if p else None, ctx.actor)
    return Result({"new": new}, None, {"new": 0}, {"new": new}, changed=new > 0)


@action("refusal.followed", "refusal")
def refusal_followed(conn: sqlite3.Connection, ctx: Ctx, rows: Any) -> Result:
    """What the sessions did after the refusals `rows` ({id, did_next}; did_next None: nothing was found)."""
    for r in rows:
        store.set_refusal_followed(conn, int(r["id"]), r["did_next"])
    return Result(len(rows), None, {"followed": 0}, {"followed": len(rows)}, changed=bool(rows))


def _refusal_cause(conn: sqlite3.Connection, ctx: Ctx, cause_id: Any, state: str, note: Optional[str]) -> Result:
    before = store.get_refusal_cause(conn, cause_id) if isinstance(cause_id, int) and not isinstance(cause_id, bool) else None
    if before is None:
        raise store.NotFound(f"no refused kind of call #{cause_id}")
    after = store.set_refusal_cause(conn, before["id"], state, note, ctx.actor)
    return Result(after, before["id"], before, after)


@action("refusal.solve", "refusal")
def refusal_solve(conn: sqlite3.Connection, ctx: Ctx, cause_id: Any, note: Any) -> Result:
    """A kind of refused call has a permanent way that needs no prompt; `note` says which. It opens again by itself when
    such a call is refused once more. Records only: it changes no permission."""
    if not isinstance(note, str) or not note.strip():
        raise ValueError("a note is needed: how is it done without a prompt now?")
    return _refusal_cause(conn, ctx, cause_id, "solved", note.strip()[:1000])


@action("refusal.reopen", "refusal")
def refusal_reopen(conn: sqlite3.Connection, ctx: Ctx, cause_id: Any, note: Any = None) -> Result:
    """Undo refusal.solve (note None keeps the old one)."""
    return _refusal_cause(conn, ctx, cause_id, "open", note.strip()[:1000] if isinstance(note, str) and note.strip() else None)


DISMISS_REASON_MAX = 500
# D-564, D-568: only what no longer holds goes, and an updated notice takes its place unless the matter is fully solved
DISMISS_RULE = ("remove a notice only when it no longer holds, say why in a reason, and say which it is: solved "
                "(--solved: the matter is fully over) or replaced by an updated notice (--replaced-by N, or post the "
                "new one with --replaces M)")


def _warning_still_true(conn: sqlite3.Connection, source: str) -> str | None:
    """Why a runner's warning with this `source` still holds, None when it doesn't or nothing records its cause (a
    push or alert that failed once, a question in a terminal). A failing backup, a pause and an expired login are
    no notices: the page shows them from their own state (owner_text.shown_on_page)."""
    if source.startswith("sampler:unpriced-model:"):              # usage_sampler.UNPRICED_SOURCE
        import compact_timing   # late: only here
        if compact_timing.price_base(source.split(":", 2)[2]) is None:
            return "that model still has no price"
    elif source.startswith("sprint:") and source.endswith(":week-full"):
        row = store.get_sprint(conn, int(source.split(":")[1]))
        if row is not None and row["status"] == "waiting_extra_reset":
            return "the sprint still waits for the extra reset"
    elif source.startswith("models:trouble:"):                    # models.TROUBLE_SOURCE + when it began
        trouble = state_unflatten("models", store.state_rows(conn, "models")).get("trouble") or {}
        if trouble.get("since") == source.split(":", 2)[2]:
            return "the check for new models still fails"
    return None


def _task_manager_may_dismiss(conn: sqlite3.Connection, n: store.Row) -> None:
    """D-564: what a task-manager must leave on the page: a notice whose thread waits for an answer (or failed), and
    a runner's warning whose cause is still there."""
    root = store.inbox_notice_root(conn, n["id"])
    if root is not None:
        import inbox     # late: inbox imports actions
        rows = store.inbox_thread_rows(conn, root["id"])
        covered = inbox.covered(rows)
        reset = timedelta(hours=float(get_setting(conn, "ui_chat_reset_hours")))
        if (not store.inbox_thread_answered(conn, root["id"]) or
                any(m["status"] == "error" or (m["id"] not in covered and inbox.waiting(m, reset=reset)) for m in rows)):
            raise store.InvalidTransition(f"notice #{n['id']} has a reply of the owner without an answer: answer it first")
    if str(n["created_by"]).startswith("runner:"):
        still = _warning_still_true(conn, n["source"] or "")
        if still is not None:
            raise store.InvalidTransition(f"notice #{n['id']} is a warning that still holds: {still}")


def _replacement(conn: sqlite3.Connection, old: store.Row, replaced_by: Any) -> store.Row:
    """The notice that takes `old`'s place: shown, newer, of the same project or install-wide (an install-wide
    `old` also by one of AFClaude's own project, whose task-manager looks after those)."""
    new = store.notice_row(conn, replaced_by)
    projects = (None, old["project_id"] if old["project_id"] is not None else permissions.afclaude_project_id(conn))
    if new["id"] <= old["id"] or new["dismissed_at"] is not None or new["project_id"] not in projects:
        raise store.InvalidTransition(f"notice #{new['id']} can't replace #{old['id']}: it must be a newer one that is "
                                      "still shown, of the same project or install-wide")
    return new


def _dismiss_notice(conn: sqlite3.Connection, ctx: Ctx, before: store.Row, reason: Any, solved: Any,
                    replaced_by: Any, seen: int | None) -> store.Row:
    """Dismiss `before` (notice.dismiss, and notice.post's `replaces`) -> the row after, plus what the audit row
    keeps of why: dismiss_reason, and solved or replaced_by (D-564)."""
    if before["dismissed_at"] is not None:
        raise store.InvalidTransition(f"notice #{before['id']} is already dismissed")
    why = reason.strip() if isinstance(reason, str) else ""
    tm = roles.parse_actor(ctx.actor).kind == "task-manager"
    if solved and replaced_by is not None or tm and not (why and (solved or replaced_by is not None)):
        raise ValueError(DISMISS_RULE)
    note: dict[str, Any] = {"dismiss_reason": why} if why else {}
    if solved:
        note["solved"] = True
    if replaced_by is not None:
        note["replaced_by"] = _replacement(conn, before, replaced_by)["id"]
    if tm:
        if len(why) > DISMISS_REASON_MAX:
            raise ValueError(f"the reason is shown to the owner: at most {DISMISS_REASON_MAX} characters")
        if problems := notice_unreadable("", why):
            raise ValueError("the reason is shown to the owner: plain words (" + "; ".join(problems) + ")")
        _task_manager_may_dismiss(conn, before)
    after = store.update_notice(conn, before["id"], dismissed_at=store.now_iso())
    _dismiss_notice_thread(conn, ctx, before["id"], seen)
    return {**after, **note}


@action("notice.dismiss", "notice")
def notice_dismiss(conn: sqlite3.Connection, ctx: Ctx, notice_id: Any, seen: Any = None, reason: Any = None,
                   solved: Any = None, replaced_by: Any = None) -> Result:
    """The owner dismisses a notice: it leaves the dashboard (D-306). So may the project's task-manager once it no
    longer holds (D-564): with a `reason` in plain words and either `solved` (the matter is fully over) or
    `replaced_by` (a newer notice with the current state), and not while _task_manager_may_dismiss says it has to
    stay. Its reply thread (D-409) goes with it to the past items when it is answered and nothing in it waits; else
    it stays as a thread card in the message area, so the task-manager's reply still reaches the owner. `seen`: how
    many replies the dismissed card showed; when the thread has more by now (the page can be minutes old), it stays
    as a card too. None (the CLI): not checked."""
    _check_seen(seen)
    before = store.notice_row(conn, notice_id)
    after = _dismiss_notice(conn, ctx, before, reason, solved, replaced_by, seen)
    return Result({k: v for k, v in after.items() if k in before}, before["id"], before, after)


def _self(ctx: Ctx) -> int:
    """The user a put-away is for: always the one acting, never a parameter (D-635)."""
    kind, _, rest = ctx.actor.partition(":")
    if kind != "user":
        raise Forbidden("only a signed-in user puts something away, and only for themselves")
    return int(rest)


def _seen_stamp(seen_at: Any) -> str:
    """The time of the newest message a put-away card showed, as stored: never later than now, and now when not
    given."""
    now = store._utcnow()
    if seen_at is None:
        return store.iso(now) or ""
    if not isinstance(seen_at, str) or (given := store.parse_iso(seen_at)) is None or given.tzinfo is None:
        raise ValueError("seen_at is a time with its zone (ISO 8601)")
    return store.iso(min(given, now)) or ""


@action("notice.put_away", "put_away")
def notice_put_away(conn: sqlite3.Connection, ctx: Ctx, notice_id: Any, seen_at: Any = None) -> Result:
    """One user puts a notice away for themselves (D-635); anyone who may see it, viewers too. seen_at: the time
    of the newest message their card showed (default now): a later one of someone else brings it back (D-636)."""
    uid, n = _self(ctx), store.notice_row(conn, notice_id)
    stamp = _seen_stamp(seen_at)
    old = store.notice_put_away(conn, uid).get(n["id"])
    if old is not None and old["seen_at"] == stamp:
        return Result({"notice_id": n["id"]}, n["id"], None, None, changed=False)
    store.set_notice_put_away(conn, uid, n["id"], stamp)
    return Result({"notice_id": n["id"]}, n["id"], None, {"user_id": uid, "seen_at": stamp})


@action("inbox.put_away", "put_away")
def inbox_put_away(conn: sqlite3.Connection, ctx: Ctx, message_id: Any, seen_at: Any = None) -> Result:
    """One user puts an answered conversation away for themselves (D-731); its first message names it. seen_at: as
    notice.put_away: a later reply, or a later message of someone else, brings it back (D-636)."""
    uid, m = _self(ctx), store.inbox_row(conn, message_id)
    if m["parent_id"] is not None:
        raise store.InvalidTransition(f"inbox message #{m['id']} is a follow-up: put its thread away")
    if m["notice_id"] is not None:
        n = store.get_notice(conn, m["notice_id"])
        if n is not None and n["dismissed_at"] is None:
            raise store.InvalidTransition(f"inbox message #{m['id']} is a reply to a notice still shown")
    if not store.inbox_thread_answered(conn, m["id"]):
        raise store.InvalidTransition(f"inbox message #{m['id']} has no reply yet: nothing to put away")
    stamp = _seen_stamp(seen_at)
    old = store.inbox_put_away(conn, uid).get(m["id"])
    if old is not None and old["seen_at"] == stamp:
        return Result({"message_id": m["id"]}, m["id"], None, None, changed=False)
    store.set_inbox_put_away(conn, uid, m["id"], stamp)
    return Result({"message_id": m["id"]}, m["id"], None, {"user_id": uid, "seen_at": stamp})


@action("postbox.put_away", "put_away")
def postbox_put_away(conn: sqlite3.Connection, ctx: Ctx, entry_id: Any) -> Result:
    """One user swipes a postbox entry away, for themselves (D-634). Whether they may see it is the endpoint's
    check; a mark on an entry they can't see shows and hides nothing."""
    uid = _self(ctx)
    entry = store._position(entry_id, "entry id")
    added = store.set_postbox_put_away(conn, uid, entry)
    return Result({"entry_id": entry}, entry, None, {"user_id": uid}, changed=added)


def _dismiss_notice_thread(conn: sqlite3.Connection, ctx: Ctx, notice_id: int, seen: int | None) -> None:
    """D-409: the thread on a notice just dismissed leaves with it (audited as inbox.dismiss), unless it has no
    reply yet, a message of it still waits for one (inbox.waiting, as the card showed it in yellow) or failed
    (its error and Retry stay in view), or it has more replies than the card showed (`seen`)."""
    root = store.inbox_notice_root(conn, notice_id)
    if root is None or not store.inbox_thread_answered(conn, root["id"]):
        return
    import inbox     # late: inbox imports actions
    rows = store.inbox_thread_rows(conn, root["id"])
    covered = inbox.covered(rows)
    reset = timedelta(hours=float(get_setting(conn, "ui_chat_reset_hours")))
    if any(m["status"] == "error" or (m["id"] not in covered and inbox.waiting(m, reset=reset)) for m in rows):
        return
    if _unshown_replies(rows, seen):
        return
    done = store.update_inbox(conn, root["id"], ("pending", "delivered", "noted", "included", "answered", "error"),
                              dismissed_at=store.now_iso())
    _audit_row(conn, ctx, "inbox.dismiss", "inbox", root["id"], _inbox_audit(root), _inbox_audit(done))


REVIEW_OWNER_HEAD = re.compile(r"^(#{2,6})\s+for the owner\b[\s:\u2013\u2014-]*(.*)$", re.I)
REVIEW_OWNER_NONE = re.compile(r"^\W*(?:nothing|none|n/?a|no)\b[^\n]{0,60}$", re.I)   # "Nothing for you." = no notice
REVIEW_NOTICE_TITLE = "A review is finished"
REVIEW_NOTICE_TEXT = ("A review has finished and has something for you, but what it wrote was not in plain words. "
                      "The task-manager will follow up.")


def review_owner_part(text: str, fallback_title: str) -> tuple[str, str] | None:
    """The owner's part of a review report (D-347: only clear text for the owner reaches the page):
    the section under a '## For the owner' heading (any level 2-6; text after the heading's colon is
    its title), up to the next heading of the same or a higher level, cut at a line to
    REVIEW_SUMMARY_MAX. The title: that one, else the report's first '# ' heading, else
    `fallback_title`. None when there is no such section, or it is empty or says "Nothing for you"
    (a review with nothing for the owner posts no notice; the task-manager has the report)."""
    lines = text.splitlines()
    head = None
    for i, line in enumerate(lines):
        m = REVIEW_OWNER_HEAD.match(line.strip())
        if m:
            head = (i, len(m.group(1)), m.group(2).strip().strip("*_ ").strip())
            break
    if head is None:
        return None
    i, level, own_title = head
    block: list[str] = []
    for line in lines[i + 1:]:
        m2 = re.match(r"^(#{1,6})\s", line)
        if m2 and len(m2.group(1)) <= level:
            break
        block.append(line.rstrip())
    body = "\n".join(block).strip()
    if not body or REVIEW_OWNER_NONE.match(body):
        return None
    if len(body) > REVIEW_SUMMARY_MAX:
        cut = body.rfind("\n", 0, REVIEW_SUMMARY_MAX - 2)
        body = body[:cut if cut > 0 else REVIEW_SUMMARY_MAX - 2].rstrip() + " \u2026"
    title = own_title
    if not title:
        title = next((ln[2:].strip() for ln in lines if ln.startswith("# ")), "") or fallback_title
    return title[:store.NOTICE_TITLE_MAX].replace("\n", " "), body


def _doc_note(conn: sqlite3.Connection, ctx: Ctx, project: store.Row, name: str, line: str) -> None:
    """A line for the task-manager in the project's progress doc, inside the running action's
    transaction, audited as doc.append (the page doesn't show it, D-347)."""
    doc = store.ensure_doc(conn, project["id"], name, ctx.actor)
    body = f"- {store._utcnow().astimezone(ZoneInfo('Europe/Berlin')).strftime('%H:%M')} [notices] {line}\n"
    eid = store.add_doc_entry(conn, doc["id"], "append", body, ctx.actor, ctx.via)
    store.add_audit(conn, ctx.actor, ctx.via, "doc.append", "doc", f"{project['name']}/{name}", None,
                    {"entry": eid, "op": "append", "chars": len(body), "sha256": store.sha256_text(body)}, None,
                    session=ctx.actor_session)


def readable_notice(title: str, text: str) -> tuple[str, str, list[str]]:
    """A generated notice (title, text) the owner can read (D-345/D-347): `notice_unreadable` finds nothing
    in it, or the part it finds something in becomes a fixed plain sentence (no refusal: a runner must
    not die on wording). -> (title, text, what was unreadable, empty when nothing was replaced)."""
    bad_title, bad_text = notice_unreadable(title, ""), notice_unreadable("", text)
    return (REVIEW_NOTICE_TITLE if bad_title else title), (REVIEW_NOTICE_TEXT if bad_text else text), bad_title + bad_text


def review_notice(conn: sqlite3.Connection, ctx: Ctx, project: store.Row, name: str) -> None:
    """D-306/D-347: a review report doc (review:*) was written: when it has a '## For the owner' part
    (review_owner_part) post a notice with that part only, or refresh the one still shown; a
    dismissed one stays dismissed (a rewrite of the report doesn't bring it back). No such part: no
    notice (the task-manager reads the report). The text passes notice_unreadable or becomes a fixed
    sentence (readable_notice). Its own audit row, in the doc action's transaction."""
    if not name.startswith("review:"):
        return
    doc = store.get_doc(conn, project["id"], name)
    if doc is None:
        return
    part = review_owner_part(store.doc_render(conn, doc["id"]), REVIEW_NOTICE_TITLE)
    if part is None:
        return
    source = f"{project['name']}/{name}"
    before = store.notice_by_source(conn, source)
    if before is not None and before["dismissed_at"] is not None:
        return
    title, summary, bad = readable_notice(*part)
    if before is not None and (before["title"], before["text"]) == (title, summary):
        return
    if bad:       # the original goes to the task-manager, never to the page
        _doc_note(conn, ctx, project, "progress",
                  f"owner notice of the report {source} replaced by a fixed sentence, it was not plain words "
                  f"({'; '.join(bad)[:300]}); title was {part[0][:120]!r}, text was {part[1][:600]!r}")
    if before is None:
        n = store.add_notice(conn, title, summary, project["id"], ctx.actor, source=source)
        store.add_audit(conn, ctx.actor, ctx.via, "notice.post", "notice", n["id"], None, n, None, session=ctx.actor_session)
        return
    after = store.update_notice(conn, before["id"], title=title, text=summary, updated_at=store.now_iso())
    b, a = Result(None, None, before, after).audit_pair()
    store.add_audit(conn, ctx.actor, ctx.via, "notice.update", "notice", after["id"], b, a, None, session=ctx.actor_session)


# ---------------------------------------------------------------- project docs (phase 2d part 2, §7.2, §7.7)
#
# PROGRESS / GOALS / EXCEPTIONS / ALERTS / review reports per project (store.DOCS_SCHEMA; the files are
# mapped by project_docs.py). The entries are append-only; the audit row names the entry (id, op,
# size, sha256), not its text, which is in doc_entries already. D-185/D-182: a project's docs are
# written by its task-manager (agents propose); the roles that enforce this come with phase 5a,
# until then any CLI/MCP caller may write (like tasks).

def _doc_ref(conn: sqlite3.Connection, project: Any, name: Any) -> tuple[store.Row, str]:
    p = store._project_row(conn, project)
    store.doc_kind(name)
    return p, str(name)


def _doc_state(conn: sqlite3.Connection, doc: store.Row | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    text = store.doc_render(conn, doc["id"])
    return {"chars": len(text), "sha256": store.sha256_text(text), "last_entry": store.doc_last_entry(conn, doc["id"])}


def _doc_result(doc: store.Row, project: store.Row, **extra: Any) -> dict[str, Any]:
    return dict({"project": project["name"], "name": doc["name"], "kind": doc["kind"]}, **extra)


@action("doc.append", "doc")
def doc_append(conn: sqlite3.Connection, ctx: Ctx, project: Any, name: Any, text: Any) -> Result:
    """Append an entry to a log doc (progress, exceptions, alerts), exactly as given: the caller
    adds the trailing newline (tasks.py and the MCP tool do)."""
    p, n = _doc_ref(conn, project, name)
    if store.doc_kind(n) != "log":
        raise ValueError(f"{n} is a whole document, not a log: use doc.set")
    body = store.doc_text(text)
    doc = store.ensure_doc(conn, p["id"], n, ctx.actor)
    eid = store.add_doc_entry(conn, doc["id"], "append", body, ctx.actor, ctx.via)
    after = {"entry": eid, "op": "append", "chars": len(body), "sha256": store.sha256_text(body)}
    return Result(_doc_result(doc, p, entry=eid), f"{p['name']}/{n}", None, after, changed=True)


@action("doc.set", "doc")
def doc_set(conn: sqlite3.Connection, ctx: Ctx, project: Any, name: Any, text: Any, version: Any = None) -> Result:
    """Replace a doc's whole text (goals, a review; for a log a full rewrite): one 'replace' entry,
    the earlier versions stay as history. The same text again is a no-op."""
    p, n = _doc_ref(conn, project, name)
    body = store.doc_text(text, allow_empty=True)
    doc = store.get_doc(conn, p["id"], n)
    _check_version(doc, version, f"doc {p['name']}/{n}")
    before = _doc_state(conn, doc)
    if doc is not None and store.doc_render(conn, doc["id"]) == body:
        return Result(_doc_result(doc, p, entry=None, unchanged=True), f"{p['name']}/{n}", before, before,
                      changed=False)
    doc = doc if doc is not None else store.ensure_doc(conn, p["id"], n, ctx.actor)
    eid = store.add_doc_entry(conn, doc["id"], "replace", body, ctx.actor, ctx.via)
    review_notice(conn, ctx, p, n)
    after = {"entry": eid, "op": "replace", "chars": len(body), "sha256": store.sha256_text(body)}
    return Result(_doc_result(doc, p, entry=eid), f"{p['name']}/{n}", before, after, changed=True)


def doc_sync_plan(kind: str, chunks: list[str], text: str) -> tuple[int, list[str]] | None:
    """How to make a doc whose current entries are `chunks` read `text`: None = it already does;
    else (keep, new): keep the first `keep` entries, then add `new` (keep == len(chunks): plain
    appends; less: the first of `new` is a 'replace' entry with that keep). A log keeps the longest
    run of whole entries the text starts with and cuts the rest of the text into entries
    (store.split_chunks); a body doc is replaced as a whole."""
    if "".join(chunks) == text:
        return None
    if kind == "body":
        return 0, [text]
    keep, pos = 0, 0
    while keep < len(chunks) and text.startswith(chunks[keep], pos):
        pos += len(chunks[keep])
        keep += 1
    new = store.split_chunks(text[pos:])
    if keep < len(chunks) and not new:
        new = [""]          # the text ends where an entry began: a replace with an empty body cuts the rest
    return keep, new


def merge3(base: str, ours: str, theirs: str) -> str | None:
    """Line-based 3-way merge of two texts that both changed from `base`: `ours` (the DB) and
    `theirs` (the file, hand-edited). Each side's changes are applied where they touch different
    lines of base; where both insert at the same place, ours goes first (a log: the runners'
    notes, then the hand-appended lines); the same change on both sides counts once.
    -> the merged text, None if both changed the same lines differently (a conflict)."""
    a = base.splitlines(keepends=True)

    def hunks(side: int, text: str) -> list[tuple[int, int, int, list[str]]]:
        b = text.splitlines(keepends=True)
        return [(i1, i2, side, b[j1:j2]) for tag, i1, i2, j1, j2
                in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if tag != "equal"]

    out: list[str] = []
    pos = 0
    prev: tuple[int, int, list[str]] | None = None
    for i1, i2, _side, lines in sorted(hunks(0, ours) + hunks(1, theirs), key=lambda h: (h[0], h[1], h[2])):
        if prev is not None and (i1, i2, lines) == prev:
            continue                      # both sides made the same change
        if i1 < pos:
            return None                   # overlaps the other side's change
        out.extend(a[pos:i1])
        out.extend(lines)
        pos, prev = i2, (i1, i2, lines)
    out.extend(a[pos:])
    return "".join(out)


def _sync_base(conn: sqlite3.Connection, doc: store.Row) -> str | None:
    """The file's text at the last sync mark (the merge base): stored with the mark, or (a mark
    from before file_text existed) the DB's text as of the mark's entry if it hashes the same."""
    if doc.get("file_sha256") is None:
        return None
    if doc.get("file_text") is not None and store.sha256_text(str(doc["file_text"])) == doc["file_sha256"]:
        return str(doc["file_text"])        # (an older writer moves the sha without the text: not trusted then)
    text = "".join(store.doc_chunks(conn, doc["id"], upto=int(doc["file_entry"] or 0)))
    return text if store.sha256_text(text) == doc["file_sha256"] else None


@action("doc.sync", "doc")
def doc_sync(conn: sqlite3.Connection, ctx: Ctx, project: Any, name: Any, text: Any, force: Any = False) -> Result:
    """The importer for one doc (project_docs.py: the scheduled import, the export's first step):
    make the DB take in the file `text` (hand edits), idempotently, and record the sync mark
    (the file's text and the newest entry then).
      - the file reads like the DB: in sync (the mark is moved to it);
      - the file is unchanged since the last sync but the DB moved on (doc.append/doc.set): the
        DB is ahead, nothing is imported (the export writes it out);
      - the file changed, the DB didn't: its new text is imported (appends; an in-place edit of a
        log is one 'replace' entry keeping the unchanged entries, plus the changed tail);
      - both changed: a 3-way merge against the file's text at the mark (merge3: the runners'
        notes and the hand edits touch different lines, e.g. both appended) is imported, and the
        DB is then ahead of the file ('merged'; the export writes the merged text out);
      - both changed the same lines and the import would drop DB text written since the last
        sync: Conflict, nothing written, unless force (the file wins; the dropped entries stay
        in the history)."""
    p, n = _doc_ref(conn, project, name)
    body = store.doc_text(text, allow_empty=True)
    kind = store.doc_kind(n)
    doc = store.ensure_doc(conn, p["id"], n, ctx.actor)
    chunks = store.doc_chunks(conn, doc["id"])
    last = store.doc_last_entry(conn, doc["id"])
    sha = store.sha256_text(body)
    before = {"chars": len("".join(chunks)), "entries": len(chunks), "last_entry": last}
    target = f"{p['name']}/{n}"
    plan = doc_sync_plan(kind, chunks, body)
    if plan is None:
        store.set_doc_mark(conn, doc["id"], body, last)
        return Result(_doc_result(doc, p, outcome="in_sync", appended=0), target, before, before, changed=False)
    if doc["file_sha256"] == sha:
        return Result(_doc_result(doc, p, outcome="db_ahead", appended=0), target, before, before, changed=False)
    keep, new = plan
    base = _sync_base(conn, doc)
    # the DB has text the file at the mark didn't (a note, a doc.set, or an earlier merge not yet exported)
    db_moved = ("".join(chunks) != base if base is not None else
                last > (doc["file_entry"] or 0) if doc["file_sha256"] is not None else last > 0)
    outcome = "imported"
    if db_moved and keep < len(chunks) and not _bool(force):
        merged = merge3(base, "".join(chunks), body) if base is not None else None
        if merged is None:
            raise Conflict(f"doc {target}: the file and the DB both changed the same part since the last sync "
                           f"(DB entries after #{doc['file_entry'] or 0}); export or merge by hand, or import "
                           "with force (the file wins)")
        outcome = "merged"
        merged_plan = doc_sync_plan(kind, chunks, merged)
        if merged_plan is None:          # the file's change is in the DB already
            store.set_doc_mark(conn, doc["id"], body, last)
            return Result(_doc_result(doc, p, outcome=outcome, appended=0, kept=len(chunks), replaced=False),
                          target, before, before, changed=True)
        keep, new = merged_plan
    first = True
    for chunk in new:
        replace = first and (kind == "body" or keep < len(chunks))     # a body doc changes by replace only
        last = store.add_doc_entry(conn, doc["id"], "replace" if replace else "append", chunk, ctx.actor, ctx.via,
                                   keep=keep if replace else 0)
        first = False
    store.set_doc_mark(conn, doc["id"], body, last)
    review_notice(conn, ctx, p, n)
    after = {"chars": len(store.doc_render(conn, doc["id"])), "entries": keep + len(new), "last_entry": last,
             "kept": keep, "added": len(new), "replaced": keep < len(chunks), "merged": outcome == "merged"}
    return Result(_doc_result(doc, p, outcome=outcome, appended=len(new), kept=keep,
                              replaced=keep < len(chunks)), target, before, after, changed=True)


@action("docs.mirror", "doc", secret=("changed",))
def docs_mirror(conn: sqlite3.Connection, ctx: Ctx, project: Any, changed: Any, removed: Any, unread: Any,
                more: Any) -> Result:
    """Make a project's mirrored files (store.PROJECT_FILES_SCHEMA) read as project_docs.py found the folder:
    `changed` are rows to add or rewrite (body None on a stored file: only its size and time changed),
    `removed` paths that are gone. The audit row names paths, never text; new sizes and times alone leave none."""
    p = store._project_row(conn, project)
    if unread not in ("", "folder", "part"):
        raise ValueError(f"unread must be '', 'folder' or 'part', got {unread!r}")
    added: list[str] = []
    updated: list[str] = []
    for row in changed:
        path, left_out, body = str(row["path"]), row["left_out"], row["body"]
        old = conn.execute("SELECT left_out, sha256, body FROM project_files WHERE project_id=? AND path=?",
                           (p["id"], path)).fetchone()
        if left_out is None and body is None:
            if old is None or old["left_out"] is not None or old["sha256"] != row["sha256"]:
                raise ValueError(f"no stored text for {path} to keep")
            body = old["body"]
        conn.execute("INSERT INTO project_files(project_id, path, left_out, size, mtime_ns, sha256, body) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(project_id, path) DO UPDATE SET "
                     "left_out=excluded.left_out, size=excluded.size, mtime_ns=excluded.mtime_ns, "
                     "sha256=excluded.sha256, body=excluded.body",
                     (p["id"], path, left_out, int(row["size"]), int(row["mtime_ns"]), row["sha256"], body))
        if old is None:
            added.append(path)
        elif (old["left_out"], old["sha256"]) != (left_out, row["sha256"]):
            updated.append(path)
    gone: list[str] = []
    for path in removed:
        if conn.execute("DELETE FROM project_files WHERE project_id=? AND path=?", (p["id"], str(path))).rowcount:
            gone.append(str(path))
    was = store.files_state(conn, p["id"])
    now = (str(unread), int(more))
    store.set_meta(conn, f"{store.FILES_STATE}{p['id']}", json.dumps({"unread": now[0], "more": now[1]}))
    result = {"project": p["name"], "added": len(added), "updated": len(updated), "removed": len(gone)}
    before = {"unread": was[0], "more": was[1]}
    after = {"unread": now[0], "more": now[1], "added": added, "updated": updated, "removed": gone}
    return Result(result, p["name"], before, after, changed=bool(added or updated or gone or was != now))


# ---------------------------------------------------------------- the decision store (D-242, phase 4b)

KEYWORD_MAX = 60


@action("decision.import", "decision")
def decision_import(conn: sqlite3.Connection, ctx: Ctx, path: Any, force: Any = False) -> Result:
    """Mirror DECISIONS.md (`path`, read only) into the decisions table (decisions.py parses it):
    new entries added, changed ones rewritten (the task-manager's keyword changes kept), entries
    no longer in the file removed. Idempotent: an unchanged file changes nothing (no audit row).
    The audit row names the ids and holds a line diff of each changed entry and the full text of
    each removed one (D-158: every change in the audit log). Native entries (origin 'db', written by
    decision.add) are not the file's: never overwritten or removed; a file entry with the id of a native
    one is refused (decisions.IdCollision) before anything is written, D-235. The result's "no_status" names every
    entry with no Status line (decisions.state_of defaults those to "active", or infers a state
    from a title marker like "SUPERSEDED" -- the list still names them all, so the plain ones stay
    visible without editing DECISIONS.md). It is the seeding's first step (phase 4b Q2); once the seeding ran
    the file is retired and the action is refused (decisions.SourceError, Q5: no reader of the file is left but
    the seeding). Refused (decisions.SourceError): a file without entries
    or with a duplicate id, and one that would remove more than half of the stored entries
    (force=True allows that). An entry whose text is byte-for-byte the same as what's stored but
    whose derived fields (e.g. state) now come out different -- the derivation logic changed, not
    DECISIONS.md -- is 'restated': updated, with an audit row naming the fields that changed. A
    truly unchanged entry still writes nothing."""
    import decisions as dec
    src = os.path.abspath(store._text(path, "path", required=True))
    if dec.source_of(conn) == "db":     # after the seeding (Q2) the DB is the only source (D-242): D-235, no quiet no-op
        raise dec.SourceError("the decisions are seeded: the DB is the only source and DECISIONS.md is not read "
                              "any more (record a decision with `python3 tasks.py decision add`)")
    try:
        text, sha = dec.read_source(src)
    except (OSError, UnicodeDecodeError) as err:
        raise dec.SourceError(f"can't read {src}: {err}") from err
    entries = dec.parse(text)
    dec.check_entries(entries, src)
    have = {r["id"]: r for r in store.list_decision_entries(conn) if r["origin"] == "file"}
    ids = {e.id for e in entries}
    clash = sorted(r[0] for r in conn.execute("SELECT id FROM decisions WHERE origin = 'db'") if r[0] in ids)
    if clash:    # D-235: not silently ignored; nothing is written, and the alert is the caller's (cron, hook, CLI)
        top_in_file = max((int(i[2:]) for i in ids if i.startswith("D-")), default=0)
        taken = f"D-{max(top_in_file, int(store.next_decision_id(conn)[2:]) - 1) + 1:03d}"
        raise dec.IdCollision(f"{src}: {', '.join(clash)} is in the file and is also a native entry (written by "
                              f"`decision add` or propose); the import is blocked until the file's entry gets "
                              f"another number (the next free one is {taken}) or the native one is deleted "
                              "(DECISIONS.md is not edited by code)")
    gone = [i for i in have if i not in ids]
    if have and len(gone) * 2 > len(have) and force is not True:
        raise dec.SourceError(f"{src}: the import would remove {len(gone)} of {len(have)} decisions "
                              f"({', '.join(gone[:10])}{' ...' if len(gone) > 10 else ''}); "
                              "check the file, or import with force")
    added: list[str] = []
    changed: dict[str, str] = {}
    restated: dict[str, list[str]] = {}
    moved = 0
    detached: list[str] = []
    for n, e in enumerate(entries):
        row = dict(e.row(), ord=n)
        outcome, old = store.put_decision_entry(conn, row, ctx.actor)
        if outcome == "detached":
            detached.append(e.id)
        elif outcome == "added":
            added.append(e.id)
        elif outcome == "changed" and old is not None:
            changed[e.id] = "\n".join(difflib.unified_diff(old["body"].split("\n"), e.body.split("\n"),
                                                           lineterm="", n=0))
        elif outcome == "restated" and old is not None:
            restated[e.id] = [k for k in store.DECISION_DERIVED_FIELDS if old.get(k) != row.get(k)]
        elif outcome == "moved":
            moved += 1
    removed = {i: store.delete_decision_entry(conn, i)["body"] for i in gone}
    # the DB alone gives out ids (Q2): its floor passes every id the file holds, so a native entry never takes one
    raised = store.raise_decision_id_floor(conn, max((int(e.id[2:]) for e in entries if e.id.startswith("D-")),
                                                     default=0))
    no_status = [e.id for e in entries if not e.has_status]   # visible without editing DECISIONS.md
    result = {"file": src, "sha256": sha, "entries": len(entries), "added": added, "changed": list(changed),
              "restated": restated, "removed": list(removed), "moved": moved, "no_status": no_status,
              "detached": detached, "id_floor_raised": raised,
              "unchanged": len(entries) - len(added) - len(changed) - len(restated) - moved - len(detached)}
    after = {"sha256": sha, "entries": len(entries), "added": added, "changed": changed,
             "restated": restated, "removed": list(removed), "moved": moved}
    if raised:
        after["id_floor_raised"] = True
    return Result(result, os.path.basename(src), {"removed_text": removed}, after,
                  changed=bool(added or changed or restated or removed or moved or raised))


def _keyword(value: Any) -> str:
    k = " ".join(store._text(value, "keyword", required=True).split())
    if len(k) > KEYWORD_MAX or "," in k:
        raise ValueError(f"a keyword is at most {KEYWORD_MAX} characters, without commas: {value!r}")
    return k


@action("decision.keywords", "decision")
def decision_keywords(conn: sqlite3.Connection, ctx: Ctx, decision: Any, op: Any, keywords: Any,
                      version: Any = None) -> Result:
    """Add or remove keywords of one decision (D-242: the task-manager keeps them current, e.g.
    when a lookup missed or a topic was renamed). Stored apart from the source's Keywords line
    (store.decision_keywords), so the imported line is never changed. Removing a keyword the decision doesn't
    have is an error; adding one it has is a no-op."""
    store._enum(op, ("add", "remove"), "op")
    words = [_keyword(k) for k in (keywords if isinstance(keywords, list) else [keywords])]
    if not words:
        raise ValueError("keywords: at least one")
    cur = store.get_decision_entry(conn, decision)
    if cur is None:
        raise store.NotFound(f"no decision {decision}")
    _check_version(cur, version, f"decision {cur['id']}")
    source = {k.lower() for k in cur["keywords"]}
    added = list(cur["keywords_added"])
    removed = list(cur["keywords_removed"])
    for k in words:
        kl = k.lower()
        in_added = [a for a in added if a.lower() == kl]
        if op == "add":
            if kl in removed:
                removed.remove(kl)
            elif kl not in source and not in_added:
                added.append(k)
        elif in_added:
            added = [a for a in added if a.lower() != kl]
        elif kl in source and kl not in removed:
            removed.append(kl)
        else:
            raise ValueError(f"{cur['id']} has no keyword {k!r} (its keywords: {', '.join(cur['effective_keywords'])})")
    before = {"keywords": cur["effective_keywords"]}
    if (added, sorted(removed)) == (cur["keywords_added"], sorted(cur["keywords_removed"])):
        return Result({"id": cur["id"], "keywords": cur["effective_keywords"], "version": cur["version"]},
                      cur["id"], before, before, changed=False)
    after = store.set_decision_keywords(conn, cur["id"], added, removed, ctx.actor)
    return Result({"id": after["id"], "keywords": after["effective_keywords"], "version": after["version"]},
                  after["id"], before, {"keywords": after["effective_keywords"]})


# ---- native decisions (phase 4b Q1; D-104, D-158, D-176, D-284, D-285, D-286)
#
# decision.add writes an entry into the DB itself (origin 'db'). Since the seeding every row is the DB's own
# (origin 'db'; the column goes in a later bundled schema step, phase 4b Q5), so the old refusal of the
# DECISIONS.md mirror rows (origin 'file') on edit / expire / delete / confirm is gone.
# Who may do what: the owner's words recorded by the task-manager are active at once (D-285), through the
# CLI or MCP record (author owner, `words` required; an autonomous session's words must occur in a stored
# owner message of its own session, owner_words.py, Q2); the task-manager's own entries are active at once
# too (author task-manager; MCP propose, D-322) and the task-manager may change or delete them; only one that
# replaces, rewords or merges an owner's entry (`supersedes` names one) is proposed and waits for the owner;
# confirming that is the owner's, or an autonomous
# session's against an owner message that names the id; changing or removing
# an owner's entry is the owner's too (D-104, an autonomous MCP session is refused), except that an
# expired one-off ("active until <date>" in its Status, D-278) may be removed by the task-manager (D-286).
# Deleting, expiring and replacing are audited with the whole old entry (D-158: the change history).

DECISION_TOPIC_NUDGE = ("Topics are free keywords that surface an entry, 'all' if it applies to everything; keep "
                        "the total low: reuse a topic in use (`tasks.py decision topics`) before adding a new one.")
DECISION_TOPICS_SOFT_MAX = 30       # distinct topics in use before a result says so (a nudge, never enforced)
DECISION_EDIT_FIELDS = ("title", "date", "status", "summary", "words", "source", "scope", "interpretation")


def _decision_view(d: Mapping[str, Any]) -> dict[str, Any]:
    """An entry as the audit row and the result carry it (keywords as the effective set)."""
    return {"id": d["id"], "title": d["title"], "state": d["state"], "author": d["author"], "origin": d["origin"],
            "slug": d["slug"], "project_id": d["project_id"], "type": d["type"], "date": d["date"],
            "status": d["status"], "summary": d["summary"], "words": d["words"], "source": d["source"],
            "scope": d["scope"], "interpretation": d["interpretation"], "supersedes": d["supersedes"],
            "keywords": d["effective_keywords"],
            "topics": d["topics"], "links": [store.link_text(x) for x in d["links"]], "body": d["body"],
            "confirmed_at": d.get("confirmed_at"), "confirmed_by": d.get("confirmed_by"),
            "version": d["version"]}


def _decision_row(conn: sqlite3.Connection, decision: Any) -> store.Row:
    cur = store.get_decision_entry(conn, decision)
    if cur is None:
        raise store.NotFound(f"no decision {decision}")
    return cur


def _protected(cur: Mapping[str, Any]) -> bool:
    """An owner's entry, or a task-manager entry the owner confirmed (Q3): changed only through the owner."""
    return bool(cur["author"] == "owner" or cur.get("confirmed_at"))


def _require_speaker(conn: sqlite3.Connection, actors: Sequence[str | None], entries: Sequence[Mapping[str, Any]],
                     what: str) -> None:
    """The words of each of `actors` (None: the owner) must reach every entry: an editor's or manager's only those
    of a project they can write in (owner_words.may_speak, the role as it is now)."""
    for d in entries:
        if not all(a is None or owner_words.may_speak(conn, a, d["project_id"]) for a in actors):
            raise Forbidden(f"Only an owner can {what}: {d['id']} holds for all projects or for another project.")


def _decision_owner_guard(conn: sqlite3.Connection, ctx: Ctx, cur: Mapping[str, Any], what: str) -> None:
    if _protected(cur) and decision_autonomous(conn, ctx):
        whose = "an owner's" if cur["author"] == "owner" else "an owner-confirmed"
        raise Forbidden(f"decision.{what} of {whose} decision {cur['id']} is not allowed for an autonomous AFClaude "
                        "session (only the owner changes one, D-104): propose a replacement instead")


def _decision_edit_guard(conn: sqlite3.Connection, ctx: Ctx, cur: Mapping[str, Any],
                         fields: Mapping[str, Any]) -> None:
    """decision.edit's guard: the owner guard, less the one thing D-661 lets the task-manager do itself: a new title for
    an owner's entry. Which project's task-manager is the matrix's check (an entry for all projects: AFClaude's own);
    an agent's write never gets here (it is a proposal)."""
    if cur["author"] == "owner" and ctx.actor.startswith("task-manager:") and "title" in fields:
        other = sorted(set(fields) - {"title"})
        if other and decision_autonomous(conn, ctx):
            raise Forbidden(f"NOT SAVED: of an owner's decision ({cur['id']}) a task-manager changes the title only "
                            f"(D-661), not {', '.join(other)}: nothing was changed, the title included")
        return
    _decision_owner_guard(conn, ctx, cur, "edit")


# ---- the decision questions (phase 4b Q3, §3.4): every open proposal (a task-manager entry that
# changes an owner's decision, D-322) has one open question for the owner (a task of kind question with decision_id); the decision actions
# below keep it in step in their own transaction, so nothing the owner is asked about is out of date. The
# question's own creation, rewording and closing are in the task's history (task_events) and in the id the
# decision action's result and audit row carry ("question"), not in audit rows of their own.

def _audit_row(conn: sqlite3.Connection, ctx: Ctx, name: str, target_type: str, target: object, before: Any,
               after: Any) -> None:
    """An audit row for a change an action makes besides its own (question.decide's entry changes)."""
    store.add_audit(conn, ctx.actor, ctx.via, name, target_type, target, before, after, session=ctx.actor_session)


def _decision_replaced(conn: sqlite3.Connection, d: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The entries a proposal replaces that still exist."""
    return [e for e in (store.get_decision_entry(conn, i) for i in decisions.supersedes_ids(d["supersedes"]))
            if e is not None]


def _question_project(conn: sqlite3.Connection, d: Mapping[str, Any]) -> str | None:
    """The project a decision's question belongs to: the entry's, else this checkout's if it is one."""
    p = store.get_project(conn, d["project_id"]) if d["project_id"] is not None \
        else store.get_project(conn, host.repo_dir(), nearest=False)
    return p["name"] if p else None


def ask_decision_question(conn: sqlite3.Connection, ctx: Ctx, d: Mapping[str, Any]) -> store.Row:
    """Ask the owner about proposal `d`: a task-manager entry that changes an owner's decision (approve / edit /
    reject). The caller's transaction; ValueError if the entry needs nothing from the owner (an active
    task-manager entry doesn't, D-322), InvalidTransition if it already has an open question. The text is
    rendered from the entry (plain words, in full, D-263, D-279). -> the question (a task row)."""
    if decisions.question_kind(dict(d)) is None:
        raise ValueError(f"{d['id']} needs nothing from the owner (only a proposal does, D-322)")
    title, text = decisions.question_text(dict(d), _decision_replaced(conn, d))
    t = store.ask_question(conn, text, _question_project(conn, d), ctx.session, title,
                           list(decisions.PROPOSAL_CHOICES), d["id"])
    return t


def _reword_decision_question(conn: sqlite3.Connection, d: Mapping[str, Any]) -> int | None:
    """The open question about `d` (if any) is rendered again from the entry (decision.edit). -> its id."""
    q = store.open_decision_question(conn, d["id"])
    if q is None or decisions.question_kind(dict(d)) is None:
        return None
    title, text = decisions.question_text(dict(d), _decision_replaced(conn, d))
    choices = list(decisions.PROPOSAL_CHOICES)
    if (title, text, choices) != (q["title"], q["blocked_question"], list(q.get("options") or [])):
        store.reword_question(conn, q["id"], title, text, choices)
    return int(q["id"])


def _close_decision_question(conn: sqlite3.Connection, did: str, why: str) -> int | None:
    """The entry was confirmed, deleted or expired another way: its open question (if any) is closed
    (cancelled) with the reason. -> its id."""
    q = store.open_decision_question(conn, did)
    if q is None:
        return None
    store.cancel_task(conn, q["id"], f"{did} {why}")
    return int(q["id"])


def pending_decision_questions(conn: sqlite3.Connection) -> list[tuple[store.Row, str]]:
    """Every proposal the owner should be asked about that has no open question: (entry, kind), kind
    "proposal" (decisions.question_kind), in the store's order."""
    return [(d, kind) for d in store.list_decision_entries(conn, ("proposed", "active"))
            if (kind := decisions.question_kind(dict(d))) is not None
            and store.open_decision_question(conn, d["id"]) is None]


def ensure_decision_questions(conn: sqlite3.Connection, ctx: Ctx) -> list[dict[str, Any]]:
    """The invariant's catch-up (phase 4b Q3): every proposed entry without an open question gets its decision
    question, asked the way decision.add asks one (ask_decision_question). Idempotent: an entry with an open question is left alone (the unique partial
    index allows one per decision). The caller's transaction. -> [{decision, kind, question}] of the new ones."""
    out: list[dict[str, Any]] = []
    for d, kind in pending_decision_questions(conn):
        out.append({"decision": d["id"], "kind": kind, "question": ask_decision_question(conn, ctx, d)["id"]})
    return out


def _check_question_closable(conn: sqlite3.Connection, t: Mapping[str, Any]) -> None:
    """A question about a decision entry that still waits for the owner isn't closed by hand: it closes
    with the entry (confirm, delete). One whose entry is gone or no longer needs the owner (active since
    D-322, or an older question about an unconfirmed task-manager entry) may be."""
    if any(c["question_id"] == t["id"] and not c["resolved_at"] for c in store.decision_conflicts(conn)):
        raise Forbidden(f"task #{t['id']} asks the owner which of two contradicting decisions holds: it closes when "
                        "that is settled (the owner's answer, or decision.resolve), not by hand")
    did = t.get("decision_id")
    if did is None:
        return
    cur = store.get_decision_entry(conn, did)
    if cur is not None and decisions.question_kind(cur) is not None:
        raise Forbidden(f"task #{t['id']} asks the owner about {did}, which still waits for the owner: it closes "
                        f"when {did} is confirmed or deleted (decision.confirm / decision.delete), not by hand")


def _topics(value: Any, required: bool) -> list[str]:
    items = value if isinstance(value, list) else ([] if value is None else [value])
    out = list(dict.fromkeys(store.decision_topic(t) for t in items))
    if required and not out:
        raise ValueError("topics: at least one (D-284); `tasks.py decision topics` lists the ones in use")
    return out


def _topic_note(conn: sqlite3.Connection, new: list[str]) -> dict[str, Any]:
    """The nudge of a result: which topics are new, and a reminder when the total is high (not enforced)."""
    counts = store.decision_topic_counts(conn)
    out: dict[str, Any] = {}
    fresh = [t for t in new if counts.get(t, 0) <= 1]
    if fresh:
        out["new_topics"] = fresh
    if len(counts) > DECISION_TOPICS_SOFT_MAX:
        out["topic_note"] = f"{len(counts)} topics in use. " + DECISION_TOPIC_NUDGE
    return out


def _quotes(words: Any) -> list[str]:
    """`words` as a list of quotes: one string, or a list of strings (the CLI's repeated --words)."""
    items = [] if words is None else words if isinstance(words, list) else [words]
    return [q for q in (store._text(w, "words") for w in items) if q]


def _owner_evidence(conn: sqlite3.Connection, ctx: Ctx, what: str, quotes: list[str], session: Any, ref: Any,
                    *, word: bool = False, since: datetime | None = None,
                    option_ok: bool = False, project: int | None = None) -> owner_words.Evidence:
    """The stored owner message an autonomous caller's write rests on (owner_words.find, in the caller's own
    session: the MCP actor's, else the `session` the CLI passes from CLAUDE_CODE_SESSION_ID); a refusal
    says what to do (Forbidden, D-235: no write without the owner's words, D-104, D-285). option_ok (an owner's
    decision.add): `ref` may name the owner's click on an answer button, whose exact text are the words
    (owner_words.option_answer)."""
    try:
        if option_ok:
            ev = owner_words.option_answer(conn, quotes, ctx.session or store._text(session, "session"),
                                           store._text(ref, "from"))
            if ev is not None:
                return ev
        return owner_words.find(conn, quotes, ctx.session or store._text(session, "session"),
                                store._text(ref, "from"), word=word, since=since, project=project)
    except owner_words.OwnerWordsError as err:
        raise Forbidden(f"{what} by an autonomous AFClaude session needs a message of the owner: {err}") from err


def _auto_slug(conn: sqlite3.Connection, title: str, pid: int | None, did: str) -> str:
    """A slug from the title (lower-case words joined by -), made unique per project by a number."""
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:store.DECISION_SLUG_MAX - 4].strip("-") or did.lower()
    sl, n = base, 1
    while conn.execute("SELECT 1 FROM decisions WHERE slug = ? AND COALESCE(project_id, 0) = ?",
                       (sl, pid or 0)).fetchone():
        n += 1
        sl = f"{base}-{n}"
    return sl


def _judgements(judged: Any) -> dict[str, tuple[str, str]]:
    """{id: (verdict, argument)} from {"D-1": "fits"} or ["D-1=replaces:quote"]."""
    if judged is None:
        return {}
    items = judged.items() if isinstance(judged, dict) else [
        str(x).partition("=")[::2] for x in (judged if isinstance(judged, list) else [judged])]
    out: dict[str, tuple[str, str]] = {}
    for i, v in items:
        verdict, _, arg = str(v).partition(":")
        verdict = verdict.strip().lower()
        if verdict not in decisions.VERDICTS:
            raise ValueError(f"judge {i}: {'|'.join(decisions.VERDICTS)}, not {v!r}")
        did = store.decision_id(i)
        if out.get(did, (verdict, ""))[0] != verdict:
            raise ValueError(f"{did} is judged twice, differently")
        out[did] = (verdict, arg.strip())
    return out


def _judge_gate(conn: sqlite3.Connection, ctx: Ctx, new: dict[str, Any], verdicts: dict[str, tuple[str, str]],
                why_none: str | None, shown: list[str], sup: list[str]) -> list[store.Row]:
    """Refuse (decisions.Unjudged, nothing written) a new entry with a close current entry nobody judged. Computed inside the write's transaction, so an
    entry another session added meanwhile is in the list. Only entries the caller may see are ever shown.
    -> the close entries."""
    seen = read_filter(conn, ctx.actor, ctx.actor_session, "decisions",
                       store.list_decision_entries(conn, ("active", "partial", "proposed")),
                       lambda d: d["project_id"], public_global=True)
    known = {d["id"] for d in seen}
    unknown = [i for i in verdicts if i not in known]
    if unknown:
        raise store.NotFound(f"no current decision {', '.join(unknown)}")
    near = [d for d in decision_near.nearest(new, seen) if d["id"] not in sup]
    ids = [d["id"] for d in near]
    covered = set(verdicts)
    problems: list[str] = []
    if why_none is not None:
        if len(why_none.split()) < 3:
            raise ValueError("none_touch: say in a few words why none of them touches this (it is kept)")
        covered |= set(shown)
    missing = [d for d in near if d["id"] not in covered]
    if why_none is not None and missing:
        problems.append("--none-touch covers only what --shown names; not named (new since the list, or left out): "
                        f"{', '.join(d['id'] for d in missing)}.")
    if problems or missing:
        raise decisions.Unjudged(decisions.unjudged_text(missing, ids, problems), [d["id"] for d in missing], ids)
    return near


def _plan_verdicts(conn: sqlite3.Connection, ctx: Ctx, verdicts: dict[str, tuple[str, str]], author: str,
                   words: str | None, sup: list[str],
                   speakers: Sequence[str | None] = ()) -> tuple[list[store.Row], list[store.Row]]:
    """Check the verdicts before anything is written -> (entries to remove as replaced, entries in conflict).
    A task-manager entry that replaces an owner's one joins `sup` instead: a proposal (D-322)."""
    replaced: list[store.Row] = []
    conflicting: list[store.Row] = []
    for i, (verdict, arg) in verdicts.items():
        old = _decision_row(conn, i)
        if verdict == "conflicts":
            conflicting.append(old)
        if verdict != "replaces" or i in sup:
            continue
        if author == "task-manager" and _protected(old):
            sup.append(i)
            continue
        if _protected(old):
            _require_speaker(conn, speakers, [old], "replace it (judge it conflicts instead)")
        if _protected(old):
            quote = owner_words.normalise(arg).lower()
            if len(quote) < 3 or quote not in owner_words.normalise(words or "").lower():
                raise ValueError(f"judge {i}=replaces:QUOTE needs the part of the new words that shows the owner "
                                 f"knowingly changes it. Without one it is a conflict: {i}=conflicts")
        if permissions.check(conn, "decision.delete", {"decision": i}, ctx.actor,
                             ctx.actor_session).outcome != "allowed":
            raise Forbidden(f"you may not remove {i}: judge it conflicts instead")
        replaced.append(old)
    return replaced, conflicting


def _drop_decision(conn: sqlite3.Connection, ctx: Ctx, old: Mapping[str, Any], reason: str,
                   answered: int | None = None) -> None:
    """Remove an entry that lost (to the history: the audit row holds it, D-158), with its questions; its
    other open conflicts are settled by that. `answered`: the question being answered right now."""
    store.delete_decision_entry(conn, old["id"])
    store.add_audit(conn, ctx.actor, ctx.via, "decision.delete", "decision", old["id"], _decision_view(old),
                    {"deleted": True, "reason": reason}, session=ctx.actor_session)
    _close_decision_question(conn, old["id"], reason)
    _drop_conflicts(conn, ctx, old["id"], reason, answered)


def _drop_conflicts(conn: sqlite3.Connection, ctx: Ctx, did: str, why: str, answered: int | None = None) -> None:
    for c in store.decision_conflicts(conn, [did]):
        if c["resolved_at"]:
            continue
        store.resolve_decision_conflict(conn, c["newer"], c["older"], f"{did} is gone: {why}")
        if c["question_id"] != answered:
            _cancel_if_open(conn, c["question_id"], f"{did} is gone: {why}")
        _activate_if_free(conn, ctx, c["newer"] if c["older"] == did else c["older"])


def _cancel_if_open(conn: sqlite3.Connection, qid: int | None, why: str) -> None:
    t = None if qid is None else store.get_task(conn, qid)
    if t is not None and t["status"] not in ("done", "cancelled"):
        store.cancel_task(conn, t["id"], why)


def _activate_if_free(conn: sqlite3.Connection, ctx: Ctx, did: str) -> None:
    """Once its last conflict is settled, an entry held back by it is in force; one that also supersedes an
    owner's entry stays proposed and the owner is asked about that now (D-322)."""
    d = store.get_decision_entry(conn, did)
    if d is None or d["state"] != "proposed" or store.decision_open_conflicts(d):
        return
    if d["supersedes"]:
        ask_decision_question(conn, ctx, d)
        return
    body = decisions.render_body(did, d["title"], type=d["type"], date=d["date"], status="active",
                                 summary=d["summary"], words=d["words"], source=d["source"], scope=d["scope"],
                                 interpretation=d["interpretation"])
    store.set_decision_state(conn, did, "active", "active", body, ctx.actor)


def _apply_verdicts(conn: sqlite3.Connection, ctx: Ctx, new: Mapping[str, Any],
                    verdicts: dict[str, tuple[str, str]], replaced: list[store.Row],
                    conflicting: list[store.Row]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for i, (verdict, _) in verdicts.items():
        if verdict == "refines":
            store.set_decision_link(conn, new["id"], i, "refines", True, ctx.actor)
    for old in replaced:
        arg = verdicts[old["id"]][1]
        whose = f", on the words of the {new['type']}" if decisions.of_another(new["type"]) else ""
        _drop_decision(conn, ctx, old, f"replaced by {new['id']}{whose}" + (f" (knowingly: {arg!r})" if arg else ""))
    if replaced:
        out["replaced"] = [o["id"] for o in replaced]
    for old in conflicting:
        title, text, choices = decisions.conflict_text(dict(new), dict(old))
        # in the project of either entry, so one project's words don't move to the question of everybody
        q = store.ask_question(conn, text, _question_project(conn, new if new["project_id"] is not None else old),
                               ctx.session, title, choices)
        store.add_decision_conflict(conn, new["id"], old["id"], int(q["id"]), ctx.actor)
        store.set_decision_link(conn, new["id"], old["id"], "conflicts", True, ctx.actor)
        out.setdefault("conflict_questions", {})[old["id"]] = int(q["id"])
    return out


def _settle(conn: sqlite3.Connection, ctx: Ctx, c: Mapping[str, Any], keep: str, text: str | None,
            answered: int | None, by: str = "the owner") -> dict[str, Any]:
    """Settle one open conflict: keep newer | older (the other is removed) | both (`text`: how they go
    together)."""
    newer, older = c["newer"], c["older"]
    res = (f"both hold, {by}'s words: \"{text}\"" if keep == "both"
           else f"{by} chose " + (newer if keep == "newer" else older))
    store.resolve_decision_conflict(conn, newer, older, res)
    if c["question_id"] != answered:
        _cancel_if_open(conn, c["question_id"], res)
    if keep != "both":
        d = store.get_decision_entry(conn, older if keep == "newer" else newer)
        if d is not None:
            _drop_decision(conn, ctx, d, res, answered)
    for did in (newer, older):
        _activate_if_free(conn, ctx, did)
    return {"newer": newer, "older": older, "kept": keep, "resolution": res}


def _open_conflict(conn: sqlite3.Connection, decision: Any, other: Any) -> store.Row:
    a, b = store.decision_id(decision), store.decision_id(other)
    c = next((x for x in store.decision_conflicts(conn, [a])
              if {x["newer"], x["older"]} == {a, b} and not x["resolved_at"]), None)
    if c is None:
        raise store.NotFound(f"no open conflict between {a} and {b}")
    return c


def _answer_evidence(conn: sqlite3.Connection, ctx: Ctx, c: Mapping[str, Any], text: str, session: Any,
                     ref: str | None, project: int | None = None) -> owner_words.Evidence | None:
    """The owner's typed answer to the conflict's question, quoted whole: evidence however short it is
    ("older"). Only in the session it was delivered to. None: the usual lookup decides."""
    sid = ctx.session or store._text(session, "session")
    if not sid:
        return None
    for s in store.session_family(conn, sid):
        for m in owner_words.inbox_messages(conn, s, project):
            row = conn.execute("SELECT question_id FROM inbox_messages WHERE id = ?",
                               (int(m.ref.split(":")[1]),)).fetchone()
            if (row[0] == c["question_id"] and (ref is None or ref == m.ref)
                    and owner_words.normalise(text) == owner_words.normalise(m.text)):
                return m
    return None


@action("decision.ask", "decision")
def decision_ask(conn: sqlite3.Connection, ctx: Ctx, decision: Any, other: Any, note: Any = None) -> Result:
    """Ask the owner again about an open conflict whose question was answered without settling it (D-588):
    the same two entries, what they answered, and `note` (what was unclear)."""
    c = _open_conflict(conn, decision, other)
    q = None if c["question_id"] is None else store.get_task(conn, c["question_id"])
    if q is not None and q["status"] not in ("done", "cancelled"):
        raise store.InvalidTransition(f"question #{q['id']} about these two is still open")
    newer, older = _decision_row(conn, c["newer"]), _decision_row(conn, c["older"])
    title, text, choices = decisions.conflict_text(dict(newer), dict(older))
    more = [f'You answered before: "{q["answer"]}"'] if q is not None and q["answer"] else []
    why = store._text(note, "note")
    if why:
        more.append(why)
    if more:
        text = "\n".join([*more, "", text])
    asked = store.ask_question(conn, text, _question_project(conn, newer if newer["project_id"] is not None
                                                           else older), ctx.session, title, choices)
    store.set_decision_conflict_question(conn, c["newer"], c["older"], int(asked["id"]))
    out = {"newer": c["newer"], "older": c["older"], "question_id": int(asked["id"])}
    return Result(out, c["newer"], {"question_id": c["question_id"]}, out)


@action("decision.resolve", "decision")
def decision_resolve(conn: sqlite3.Connection, ctx: Ctx, decision: Any, other: Any, keep: Any, words: Any = None,
                     ref: Any = None, session: Any = None) -> Result:
    """Settle an open conflict when the owner answers outside the question (in chat): keep = the id that holds,
    or "both" with `words` saying how they go together. An autonomous session only with the owner's own words
    (D-104, D-588)."""
    a, b = store.decision_id(decision), store.decision_id(other)
    c = _open_conflict(conn, a, b)
    pair = [_decision_row(conn, a), _decision_row(conn, b)]
    # an editor's or manager's words settle it only when both are of the one project they are for
    home = pair[0]["project_id"] if pair[0]["project_id"] == pair[1]["project_id"] else None
    text = store._text(words, "words")
    both = str(keep).strip().lower() == "both"
    kept = None if both else store.decision_id(keep)
    if kept is not None and kept not in (a, b):
        raise ValueError(f"keep: {a}, {b} or both")
    if both and not text:
        raise ValueError("keep both needs the owner's words on how they go together")
    ev: owner_words.Evidence | None = None
    if decision_autonomous(conn, ctx):
        if not text:
            raise Forbidden("decision.resolve by an autonomous AFClaude session needs the owner's words")
        ev = (_answer_evidence(conn, ctx, c, text, session, store._text(ref, "from"), home)
              or _owner_evidence(conn, ctx, "decision.resolve", [text], session, ref,
                                 since=store.parse_iso(c["opened_at"]), project=home))
    _require_speaker(conn, [ctx.actor, None if ev is None else ev.actor], pair, "settle this")
    by = (f"the {ev.who}" if ev is not None and ev.who
          else owner_words.writer(conn, ctx.actor, [] if home is None else [home]).short)
    out = _settle(conn, ctx, c, "both" if both else "newer" if kept == c["newer"] else "older", text, None, by)
    if ev is not None:
        out["evidence"] = ev.ref
    return Result(out, c["newer"], {"conflict": "open"}, out)


def open_parts(conn: sqlite3.Connection, m: owner_words.Evidence, quotes: list[str],
               marked: set[tuple[str, str]]) -> list[dict[str, str]]:
    """[{part, text}] of the message: quoted by no entry and not marked."""
    return [{"part": i, "text": t} for t in decision_coverage.uncovered(m.text, quotes)
            if (m.ref, i := decision_coverage.part_id(t)) not in marked]


def decision_uncovered(conn: sqlite3.Connection, since: datetime, until: datetime | None = None,
                       sessions: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Every owner message of the span with parts that are neither quoted nor marked (reads only)."""
    quotes, marked = store.decision_quotes(conn), store.decision_coverage_marks(conn)
    out = []
    for m in owner_words.all_messages(conn, since, until, sessions):
        parts = open_parts(conn, m, quotes, marked)
        if parts:
            out.append({"ref": m.ref, "at": m.at.astimezone(decisions.BERLIN).strftime("%d.%m. %H:%M"),
                        "parts": parts})
    return out


@action("decision.covered", "decision")
def decision_covered(conn: sqlite3.Connection, ctx: Ctx, ref: Any, decision: Any = None, nothing: Any = None,
                     parts: Any = None, project: Any = None) -> Result:
    """Mark open parts of an owner's message (all, or `parts`): stored in `decision`, or nothing to store, with
    `nothing` saying why (a question, a one-off order, chatter). `project` only places the right to do it."""
    why = store._text(nothing, "nothing")
    if (decision is None) == (why is None):
        raise ValueError("give the decision that holds it or why there is nothing to store, not both and not neither")
    did = None if decision is None else _decision_row(conn, decision)["id"]
    m = owner_words.message(conn, store._text(ref, "ref", required=True) or "")
    todo = open_parts(conn, m, store.decision_quotes(conn), store.decision_coverage_marks(conn))
    want = None if parts is None else [str(p) for p in parts]
    unknown = [p for p in want or [] if p not in {x["part"] for x in todo}]
    if unknown:
        raise store.NotFound(f"{m.ref} has no open part {', '.join(unknown)}")
    done = [x for x in todo if want is None or x["part"] in want]
    if not done:
        raise ValueError(f"{m.ref} has no open part")
    for x in done:
        store.mark_decision_coverage(conn, m.ref, x["part"], x["text"], did, why, ctx.actor)
    out = {"ref": m.ref, "marked": [x["part"] for x in done], "decision": did, "nothing": why}
    return Result(out, m.ref, None, out)


# ---- tidying the store (D-706, D-707, D-709, D-710; the rules: decision_compaction.py). Agents add proposals;
# approving and rejecting is the owner's own click on the dashboard, never anything else.

def _owner_click(ctx: Ctx, what: str) -> None:
    if ctx.via != "dashboard" or ctx.actor != "owner" and not ctx.actor.startswith("user:"):
        raise Forbidden(f"{what} is the owner's own click on the dashboard (D-707): agents only propose")


def _proposal(conn: sqlite3.Connection, number: Any) -> store.Row:
    p = next((x for x in store.decision_proposals(conn) if x["id"] == number), None)
    if p is None:
        raise store.NotFound(f"no tidy-up proposal #{number}")
    return p


def _recheck_proposals(conn: sqlite3.Connection, ctx: Ctx) -> list[int]:
    """Every open proposal an earlier write made wrong is marked stale. -> their numbers."""
    out = []
    named = decision_compaction.referenced(conn)
    for p in store.decision_proposals(conn, ("open",)):
        why = decision_compaction.stale_why(conn, p, named)
        if why:
            store.set_decision_proposal(conn, p["id"], "stale", ctx.actor, why)
            out.append(p["id"])
    return out


@action("decision.compact_add", "decision")
def decision_compact_add(conn: sqlite3.Connection, ctx: Ctx, proposals_list: Any) -> Result:
    """Add tidy-up proposals (all or none) to the open run, opening one if there is none."""
    if not isinstance(proposals_list, list) or not proposals_list:
        raise ValueError("give a list of proposals")
    _remove_duplicates(conn, ctx)                                   # D-713: the code does them first
    gone = {i: str(p["after"]["by"]) for p in store.decision_proposals(conn, ("approved",))
            if p["decided_by"] == decision_compaction.DUPLICATE_BY and p["kind"] == "remove"
            for i in decision_compaction.changed_ids(p)}
    run = store.open_compaction(conn, ctx.actor)
    added, skipped = [], []
    for i, raw in enumerate(proposals_list):
        try:
            if not isinstance(raw, dict):
                raise ValueError("not an object")
            ids = raw.get("ids")
            named = [store.decision_id(x) for x in ids] if isinstance(ids, list) else []
            if raw.get("by") and raw.get("kind") != "shorten":
                named.append(store.decision_id(raw["by"]))
            dupes = [x for x in named if x in gone]
            if dupes and raw.get("kind") in ("remove", "merge") and set(named) - set(dupes) <= {gone[x] for x in dupes}:
                skipped += dupes                          # what it asks for is done already
                continue
            if dupes:
                raise ValueError(f"{dupes[0]} is gone: {gone[dupes[0]]} contains it and it was removed without "
                                 "asking (D-713, D-715): leave it out")
            p = decision_compaction.validate(conn, raw)
        except ValueError as e:
            raise ValueError(f"proposal {i + 1} of {len(proposals_list)}: {e} (nothing was added)") from None
        added.append(store.add_decision_proposal(conn, run, p, ctx.actor))
    approved, _held = _approve_lossless(conn, ctx)                  # D-728
    out = {"run": run, "added": added, "skipped": skipped, "approved": approved}
    return Result(out, run, None, out)


@action("decision.compact_sentences", "decision")
def decision_compact_sentences(conn: sqlite3.Connection, ctx: Ctx, sentences: Any) -> Result:
    """Replace the reasons of open tidy-up proposals ({number: sentence}), all or none. Only the text the owner
    reads changes (D-722, D-723), never what an approval would do."""
    if not isinstance(sentences, dict) or not sentences:
        raise ValueError('give an object {"number": "sentence"}')
    waiting = {str(p["id"]): p for p in store.decision_proposals(conn, ("open",))}
    old: dict[str, str] = {}
    new: dict[str, str] = {}
    for number, text in sentences.items():
        p = waiting.get(str(number))
        if p is None:
            raise Conflict(f"no open tidy-up proposal #{number} (nothing was changed)")
        try:
            new[str(number)] = decision_compaction.check_sentence(text)
        except ValueError as e:
            raise ValueError(f"#{number}: {e} (nothing was changed)") from None
        old[str(number)] = p["reason"]
        store.set_decision_proposal_change(conn, p["id"], p["after"], new[str(number)])
    out = {"changed": [int(n) for n in new]}
    return Result(out, None, {"reasons": old}, {"reasons": new})


@action("decision.compact_by", "decision")
def decision_compact_by(conn: sqlite3.Connection, ctx: Ctx, by: Any) -> Result:
    """Name what replaces the words open shortenings cut ({number: [D-nnn]}), all or none. Only what the card
    shows changes (D-726), never what an approval would do."""
    if not isinstance(by, dict) or not by:
        raise ValueError('give an object {"number": ["D-nnn"]}')
    waiting = {str(p["id"]): p for p in store.decision_proposals(conn, ("open",))}
    old: dict[str, list[str]] = {}
    new: dict[str, list[str]] = {}
    for number, ids in by.items():
        p = waiting.get(str(number))
        if p is None or p["kind"] != "shorten":
            raise Conflict(f"no open shortening #{number} (nothing was changed)")
        try:
            new[str(number)] = decision_compaction.check_by(conn, ids, decision_compaction.changed_ids(p)[0])
        except ValueError as e:
            raise ValueError(f"#{number}: {e} (nothing was changed)") from None
        old[str(number)] = p["after"].get("replaced_by", [])
        store.set_decision_proposal_change(conn, p["id"], {**p["after"], "replaced_by": new[str(number)]},
                                           p["reason"])
    out = {"changed": [int(n) for n in new]}
    return Result(out, None, {"replaced_by": old}, {"replaced_by": new})


@action("decision.compact_close", "decision")
def decision_compact_close(conn: sqlite3.Connection, ctx: Ctx, run: Any) -> Result:
    """Close a run with its summary (counts, characters saved or to be saved)."""
    out = decision_compaction.summary(conn, run)
    store.close_compaction(conn, run, out)
    return Result(dict(out, run=run), run, None, out)


def _move_conflicts(conn: sqlite3.Connection, ctx: Ctx, old: str, new: str | None, going: set[str],
                    number: int) -> None:
    """The open conflicts of an entry that goes away move to the one that takes its place; one that would
    then be an entry against itself (or has no successor) is settled by the tidy-up."""
    why = f"settled by tidy-up #{number}"
    for c in store.decision_conflicts(conn, [old]):
        if c["resolved_at"]:
            continue
        a, b = (new if x == old or x in going else x for x in (c["newer"], c["older"]))
        store.resolve_decision_conflict(conn, c["newer"], c["older"], why if a is None or b is None or a == b
                                        else f"{old} moved into {new} by tidy-up #{number}")
        if a is None or b is None or a == b:
            _cancel_if_open(conn, c["question_id"], why)
        elif not any({x["newer"], x["older"]} == {a, b} for x in store.decision_conflicts(conn, [a])):
            store.add_decision_conflict(conn, a, b, c["question_id"], ctx.actor)
            q = None if c["question_id"] is None else store.get_task(conn, c["question_id"])
            if q is not None and q["status"] not in ("done", "cancelled"):
                title, text, choices = decisions.conflict_text(dict(_decision_row(conn, a)),
                                                               dict(_decision_row(conn, b)))
                store.reword_question(conn, q["id"], title, text, choices)
        else:
            _cancel_if_open(conn, c["question_id"], why)


@action("decision.compact_approve", "decision")
def decision_compact_approve(conn: sqlite3.Connection, ctx: Ctx, proposal: Any) -> Result:
    """The owner approves one proposal: it is in effect at once. The audit row holds everything as it was
    (decision.compact_undo reads it); every open proposal this makes wrong is marked stale."""
    _owner_click(ctx, "approving a tidy-up")
    p = _proposal(conn, proposal)
    if p["status"] != "open":
        raise Conflict(f"proposal #{proposal} is {p['status']}, not open")
    why = decision_compaction.stale_why(conn, p)
    if why:
        raise Conflict(f"proposal #{proposal} is out of date: {why}. Reject it")
    snap, now = _apply_proposal(conn, ctx, p)
    store.set_decision_proposal(conn, p["id"], "approved", ctx.actor)
    stale = _recheck_proposals(conn, ctx)
    return Result({"proposal": p["id"], "status": "approved", "stale": stale}, p["id"],
                  {"snapshot": snap}, {"applied": now, "kind": p["kind"]})


def _apply_proposal(conn: sqlite3.Connection, ctx: Ctx, p: Mapping[str, Any]) -> tuple[store.Row, dict[str, Any]]:
    """What an approval writes -> (the snapshot from before, {id: what each changed entry is now})."""
    after, ids = p["after"], decision_compaction.changed_ids(p)
    into = after.get("into")
    going = [i for i in ids if i != into] if p["kind"] in ("remove", "merge") else []
    target = into or after.get("by")
    linked = {link["id"] for i in ids for link in _decision_row(conn, i)["links"]}
    snap = store.snapshot_decisions(conn, list(dict.fromkeys([*ids, *([target] if target else []), *linked])))
    day = datetime.now(decisions.BERLIN).strftime("%Y-%m-%d")
    if p["kind"] in ("shorten", "categories", "merge"):
        did = into or ids[0]
        cur = _decision_row(conn, did)
        changes = {k: v for k, v in after.items() if k not in ("into", "replaced_by")}
        if p["kind"] == "merge":
            members = [_decision_row(conn, i) for i in ids]
            for field, have in (("topics", "topics"), ("keywords", "effective_keywords")):
                changes.setdefault(field, list(dict.fromkeys(x for m in members for x in m[have])))
        if p["kind"] == "merge" or changes.get("words", cur["words"]) != cur["words"]:
            changes["source"] = decision_compaction.shortened_source(cur["source"], p["id"], day, going)
        decision_compaction.rewrite(conn, did, changes, ctx.actor)
    for old in going:
        decision_compaction.move_links(conn, old, target, set(going), ctx.actor)
        _move_conflicts(conn, ctx, old, target, set(going), p["id"])
        store.delete_decision_entry(conn, old)
        store.set_decision_replaced(conn, old, target, p["id"])
        if old.startswith("D-"):
            store.raise_decision_id_floor(conn, int(old[2:]))      # the number is never used again
    now = {i: None if (d := store.get_decision_entry(conn, i)) is None else d["body_sha256"] + "|" +
           ",".join(d["topics"] + d["effective_keywords"]) for i in ids + ([into] if into else [])}
    return snap, now


def _link_set(conn: sqlite3.Connection, did: str) -> set[tuple[str, str, str]]:
    return {(did, x["id"], x["kind"]) if x["direction"] == "out" else (x["id"], did, x["kind"])
            for x in _decision_row(conn, did)["links"]}


def _remove_by_itself(conn: sqlite3.Connection, ctx: Ctx, p: Mapping[str, Any], audit: str,
                      more_audit: Mapping[str, Any]) -> None:
    """Remove the one entry of a stored `remove` proposal without the owner's approval (D-713, D-715), through the
    same code as an approval. The one that stays gets its topics, search words, links and (if wider) its scope.
    Audited as AFClaude's, on the owner's decision, never as the owner's click."""
    by = decision_compaction.DUPLICATE_BY
    old, = decision_compaction.changed_ids(p)
    keep = p["after"]["by"]
    gone, kept = _decision_row(conn, old), _decision_row(conn, keep)
    # only the removed entry's own rows: undoing one of several removals into an entry must not take back what
    # else happened to the one that stays
    snap = store.snapshot_decisions(conn, [old])
    links = _link_set(conn, keep)
    added: dict[str, Any] = {k: [x for x in gone[k] if x.lower() not in {y.lower() for y in kept[k]}]
                             for k in ("topics", "effective_keywords")}
    own = copy.copy(ctx)
    own.actor = by
    _apply_proposal(conn, own, p)
    more = {k: list(kept[k]) + added[k] for k in ("topics", "effective_keywords") if added[k]}
    if more:
        decision_compaction.rewrite(conn, keep, {"keywords" if k == "effective_keywords" else k: v
                                                 for k, v in more.items()}, by)
    if gone["project_id"] is None and kept["project_id"] is not None:        # nothing gets narrower
        if conn.execute("SELECT 1 FROM decisions WHERE slug = ? AND project_id IS NULL",
                        (kept["slug"],)).fetchone():
            raise Conflict(f"{keep} can't become global: its slug {kept['slug']!r} is taken there")
        added["project_id"] = kept["project_id"]
        store.set_decision_project(conn, keep, None, by)
    added["links"] = sorted(_link_set(conn, keep) - links)
    store.set_decision_proposal(conn, p["id"], "approved", by)
    store.add_audit(conn, by, ctx.via, audit, "decision", p["id"], {"snapshot": snap, "added": added},
                    {"applied": {old: None}, "kind": "remove", "removed": old, "kept": keep, **more_audit})


def _wrong_already(conn: sqlite3.Connection, held: set[str]) -> set[int]:
    return {p["id"] for p in store.decision_proposals(conn, ("open",))
            if decision_compaction.stale_why(conn, p, held)}


def _withdraw(conn: sqlite3.Connection, went: set[str], held: set[str], wrong: set[int]) -> None:
    """Waiting proposals that name an entry that went, or that this made wrong, are withdrawn: the owner is not
    asked about them."""
    by = decision_compaction.DUPLICATE_BY
    for p in store.decision_proposals(conn, ("open", "stale")):
        named = sorted(went & set(p["before"]))
        why = (f"{', '.join(named)} went, another entry contains it" if named
               else decision_compaction.stale_why(conn, p, held))
        if why and (named or p["status"] == "open" and p["id"] not in wrong):
            store.set_decision_proposal(conn, p["id"], "rejected", by, f"withdrawn: {why}")


def _remove_duplicates(conn: sqlite3.Connection, ctx: Ctx) -> list[dict[str, Any]]:
    """Every entry the code proves another contains goes (D-713, D-715). -> [{"id", "by", "proposal"}]."""
    found = decision_compaction.duplicates(conn)
    if not found:
        return []
    by = decision_compaction.DUPLICATE_BY
    ours = conn.execute("SELECT 1 FROM decision_compactions WHERE closed_at IS NULL").fetchone() is None
    run = store.open_compaction(conn, by)
    held = decision_compaction.referenced(conn)       # waiting changes: a removal here adds or ends none
    wrong = _wrong_already(conn, held)
    out = []
    for first, then in found:
        gone, kept = _decision_row(conn, first["id"]), _decision_row(conn, then["id"])
        same = decision_compaction.same_message(gone, kept)
        p: dict[str, Any] = {
            "kind": "remove", "entries": {gone["id"]: gone["version"], kept["id"]: kept["version"]},
            "before": {d["id"]: decision_compaction.view(d) for d in (gone, kept)},
            "after": {"by": kept["id"], "duplicate" if same else "contained": True},
            "reason": f"Every word of it is in {kept['id']}" + (", from the same message of yours." if same else ".")}
        p["id"] = store.add_decision_proposal(conn, run, p, by)
        _remove_by_itself(conn, ctx, p, "decision.compact_duplicate", {"decision": "D-713" if same else "D-715"})
        out.append({"id": gone["id"], "by": kept["id"], "proposal": int(p["id"])})
    _withdraw(conn, {x["id"] for x in out}, held, wrong)
    if ours:
        store.close_compaction(conn, run, decision_compaction.summary(conn, run))
    return out


def _approve_lossless(conn: sqlite3.Connection, ctx: Ctx) -> tuple[list[int], dict[int, str]]:
    """Approve every open proposal that drops none of the owner's words (D-728), one by one, each checked against
    what the entries say by then. -> (the numbers approved, {number: why the owner is still asked})."""
    by = decision_compaction.DUPLICATE_BY
    own = copy.copy(ctx)
    own.actor = by
    approved: list[int] = []
    held: dict[int, str] = {}
    for number in [p["id"] for p in store.decision_proposals(conn, ("open",))]:
        p = _proposal(conn, number)
        if p["status"] != "open" or decision_compaction.waiting_confirmation(p) \
                or decision_compaction.stale_why(conn, p):
            continue
        try:
            why = decision_compaction.ask_why(conn, p)
        except Exception as e:                  # D-728: what can't be computed is asked, and said
            logging.getLogger(__name__).exception("tidy-up #%s: can't tell whether words are dropped", number)
            why = f"it can't be computed: {e!r}"
        if why:
            held[number] = why
            continue
        snap, now = _apply_proposal(conn, own, p)
        store.set_decision_proposal(conn, number, "approved", by)
        store.add_audit(conn, by, ctx.via, "decision.compact_lossless", "decision", number, {"snapshot": snap},
                        {"applied": now, "kind": p["kind"], "decision": "D-728"})
        approved.append(number)
    if approved:
        _recheck_proposals(conn, own)
    return approved, held


@action("decision.compact_duplicates", "decision")
def decision_compact_duplicates(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """Remove every entry the code proves contained (D-713, D-715) and approve every proposal that drops none of
    the owner's words (D-728), without asking; the code decides what is one, never the caller."""
    removed = _remove_duplicates(conn, ctx)
    approved, held = _approve_lossless(conn, ctx)
    out = {"removed": removed, "approved": approved, "held": held}
    return Result(out, None, None, out)


def _waiting_proof(conn: sqlite3.Connection, proposal: Any, why: Any) -> store.Row:
    p = _proposal(conn, proposal)
    if p["status"] != "open" or not decision_compaction.waiting_confirmation(p):
        raise Conflict(f"proposal #{proposal} has no contained proof that waits for a confirmation")
    if not isinstance(why, str) or not why.strip():
        raise ValueError("say why, after reading both entries")
    return p


@action("decision.compact_confirm", "decision")
def decision_compact_confirm(conn: sqlite3.Connection, ctx: Ctx, proposal: Any, why: Any) -> Result:
    """The second reading of a contained proof (D-715), by the project's task-manager and never the call that
    proposed it: the proof is checked again, then the entry goes without asking the owner."""
    p = _waiting_proof(conn, proposal, why)
    old, = decision_compaction.changed_ids(p)
    stale = decision_compaction.stale_why(conn, p)
    if stale:
        raise Conflict(f"proposal #{proposal} is out of date: {stale}")
    decision_compaction.check_proof(conn, _decision_row(conn, old), _decision_row(conn, p["after"]["by"]),
                                    p["after"]["contained"])
    held = decision_compaction.referenced(conn)
    wrong = _wrong_already(conn, held)
    _remove_by_itself(conn, ctx, p, "decision.compact_contained",
                      {"decision": "D-715", "confirmed_by": ctx.actor, "why": why.strip()})
    _withdraw(conn, {old}, held, wrong)
    out = {"proposal": p["id"], "status": "approved", "removed": old, "kept": p["after"]["by"]}
    return Result(out, p["id"], None, out)


@action("decision.compact_decline", "decision")
def decision_compact_decline(conn: sqlite3.Connection, ctx: Ctx, proposal: Any, why: Any) -> Result:
    """The second reading says no (or isn't sure): the owner is asked as for any suggestion, the one that
    already waited if there is one."""
    p = _waiting_proof(conn, proposal, why)
    old = p["after"].get("replaces")
    waits = any(x["id"] == old for x in store.decision_proposals(conn, ("open",)))
    if waits:
        store.set_decision_proposal(conn, p["id"], "rejected", decision_compaction.DUPLICATE_BY,
                                    f"withdrawn: not confirmed, #{old} stays")
    else:
        after = {k: v for k, v in p["after"].items() if k not in ("contained", "replaces")}
        store.set_decision_proposal_change(conn, p["id"], after,
                                           f"{p['reason']} Not removed by itself: {why.strip()}")
    out = {"proposal": p["id"], "asked": old if waits else p["id"]}
    return Result(out, p["id"], {"after": p["after"]}, {**out, "why": why.strip()})


@action("decision.compact_reject", "decision")
def decision_compact_reject(conn: sqlite3.Connection, ctx: Ctx, proposal: Any) -> Result:
    """The owner rejects one proposal (an out-of-date one too): everything stays as it is."""
    _owner_click(ctx, "rejecting a tidy-up")
    p = _proposal(conn, proposal)
    if p["status"] not in ("open", "stale"):
        raise Conflict(f"proposal #{proposal} is {p['status']}")
    store.set_decision_proposal(conn, p["id"], "rejected", ctx.actor)
    return Result({"proposal": p["id"], "status": "rejected"}, p["id"], {"status": p["status"]},
                  {"status": "rejected"})


def _take_back(conn: sqlite3.Connection, ctx: Ctx, keep: str, added: Mapping[str, Any]) -> None:
    """Undo of a duplicate's removal: what the one that stayed got from it."""
    kept = store.get_decision_entry(conn, keep)
    if kept is None:
        return
    for a, b, kind in added["links"]:
        store.set_decision_link(conn, a, b, kind, False, ctx.actor)
    less = {new: [x for x in kept[k] if x not in added[k]]
            for k, new in (("topics", "topics"), ("effective_keywords", "keywords")) if added[k]}
    if less:
        decision_compaction.rewrite(conn, keep, less, ctx.actor)
    if "project_id" in added:
        store.set_decision_project(conn, keep, added["project_id"], ctx.actor)


@action("decision.compact_undo", "decision")
def decision_compact_undo(conn: sqlite3.Connection, ctx: Ctx, proposal: Any) -> Result:
    """Take an approval back from its audit row, unless an entry it touched was changed since. The proposal
    waits for the owner again."""
    _owner_click(ctx, "undoing a tidy-up")
    p = _proposal(conn, proposal)
    if p["status"] != "approved":
        raise Conflict(f"proposal #{proposal} is {p['status']}, not approved")
    row = next((a for a in store.audit_log(conn, 20, "decision", p["id"])
                if a["action"] in ("decision.compact_approve", "decision.compact_duplicate",
                                   "decision.compact_contained", "decision.compact_lossless")), None)
    if row is None:
        raise store.NotFound(f"no audit record of the approval of #{proposal}")
    for did, was in row["after"]["applied"].items():
        d = store.get_decision_entry(conn, did)
        now = None if d is None else d["body_sha256"] + "|" + ",".join(d["topics"] + d["effective_keywords"])
        if now != was:
            raise Conflict(f"{did} was changed after the approval: undo would lose that change")
    itself = p["decided_by"] == decision_compaction.DUPLICATE_BY
    if itself and p["kind"] == "remove":   # first: the one that stayed may have to give its scope and slug back
        _take_back(conn, ctx, p["after"]["by"], row["before"]["added"])
    store.restore_decisions(conn, row["before"]["snapshot"], ctx.actor)
    conn.execute("DELETE FROM decision_replaced WHERE proposal_id = ?", (p["id"],))
    if itself:                                        # the owner keeps both: never asked, never removed again
        store.set_decision_proposal(conn, p["id"], "rejected", ctx.actor)
        return Result({"proposal": p["id"], "status": "rejected", "stale": _recheck_proposals(conn, ctx)}, p["id"],
                      {"status": "approved"}, {"status": "rejected"})
    store.set_decision_proposal(conn, p["id"], "open", ctx.actor)
    taken = {i for x in store.decision_proposals(conn, ("open",)) if x["id"] != p["id"]
             for i in decision_compaction.changed_ids(x)}
    status = "open"
    if taken & set(decision_compaction.changed_ids(p)):
        status = "stale"
        store.set_decision_proposal(conn, p["id"], status, ctx.actor, "another proposal covers these entries now")
    return Result({"proposal": p["id"], "status": status, "stale": _recheck_proposals(conn, ctx)}, p["id"],
                  {"status": "approved"}, {"status": status})


@action("decision.judge", "decision")
def decision_judge(conn: sqlite3.Connection, ctx: Ctx, decision: Any, other: Any, verdict: Any) -> Result:
    """Judge two saved entries: `decision` (the newer one) against `other`, by the rules of decision.add:
    fits | refines (linked) | replaces:QUOTE (QUOTE from the newer entry's words, not older than `other`,
    which goes to the history) | conflicts (both marked, the owner is asked). Neither entry's state changes:
    an open conflict already keeps both from being followed. A pair with a conflict on record is settled by the
    owner alone (D-588)."""
    new, old = _decision_row(conn, decision), _decision_row(conn, other)
    if new["id"] == old["id"]:
        raise ValueError("judge needs two different entries")
    seen = read_filter(conn, ctx.actor, ctx.actor_session, "decisions",
                       store.list_decision_entries(conn, ("active", "partial", "proposed")),
                       lambda d: d["project_id"], public_global=True)
    hidden = [d["id"] for d in (new, old) if d["id"] not in {x["id"] for x in seen}]
    if hidden:
        raise store.NotFound(f"no current decision {', '.join(hidden)}")
    past = next((c for c in store.decision_conflicts(conn, [new["id"]])
                 if {c["newer"], c["older"]} == {new["id"], old["id"]}), None)
    if past is not None:
        raise store.InvalidTransition(
            f"{new['id']} and {old['id']} " + (f"were settled: {past['resolution']}" if past["resolved_at"] else
                                               "are in an open conflict: only the owner settles it (decision "
                                               "resolve / ask)"))
    verdicts = _judgements({old["id"]: verdict})
    said = verdicts[old["id"]][0]
    if said == "replaces" and (old["date"] or _protected(old)) and _older(new["date"], old["date"]):
        raise ValueError(f"{new['id']} ({new['date']}) is older than {old['id']} ({old['date']}): it can't "
                         "replace it (the newer entry goes first)")
    sup: list[str] = []
    speakers: list[str | None] = [ctx.actor]
    if decisions.of_another(new["type"]):       # an editor's words: their writer's reach, as their role is now
        source = re.match(r"inbox #(\d+) ", str(new["source"] or ""))
        row = None if source is None else store.get_inbox(conn, int(source.group(1)))
        if _protected(old) and said == "replaces" and old["project_id"] != new["project_id"]:
            raise Forbidden(f"Only an owner can replace it: {old['id']} holds for all projects or for another project.")
        if row is not None:
            speakers.append(str(row["created_by"]))
    replaced, conflicting = _plan_verdicts(conn, ctx, verdicts, new["author"], new["words"], sup, speakers)
    if sup:
        raise ValueError(f"{old['id']} is the owner's (or confirmed by them): a task-manager entry can't replace "
                         f"it. Judge conflicts, or add an entry that supersedes it")
    out: dict[str, Any] = {"id": new["id"], "other": old["id"], "verdict": said,
                           **_apply_verdicts(conn, ctx, new, verdicts, replaced, conflicting)}
    return Result(out, new["id"], None, out)


def _older(a: Any, b: Any) -> bool:
    """Whether date `a` is before date `b`: by day, by time too when both carry one. A missing date counts
    as before (nothing shows that entry is the newer one)."""
    x, y = (re.match(r"(\d{4}-\d\d-\d\d)(?:[ T](\d\d:\d\d))?", str(d or "")) for d in (a, b))
    if x is None or y is None:
        return True
    if x[2] and y[2]:
        return (x[1], x[2]) < (y[1], y[2])
    return x[1] < y[1]


def _refuse_duplicate(conn: sqlite3.Connection, ctx: Ctx, words: str | None, source: str | None, summary: str | None,
                      going: set[str]) -> None:
    """D-713: the same words of the same message are not recorded twice. A summary of its own says that it is
    another point of the same answer."""
    said = decision_compaction.message_of(source)
    if said is None:
        return
    found: list[tuple[store.Row, str]] = []
    for d in store.decision_said(conn, decisions.CURRENT):
        theirs = decision_compaction.message_of(d["source"])
        # either source may go on after the message ("chat S 25.12. 04:04; the second line")
        if d["id"] in going or theirs is None or not (
                theirs == said or theirs.startswith(said + "; ") or said.startswith(theirs + "; ")):
            continue
        if summary and summary.strip() != str(d["summary"] or "").strip():
            continue
        if decision_compaction.words_within(words, d["words"]):
            found.append((d, "these words stand completely in it"))
        elif decision_compaction.words_within(d["words"], words):
            found.append((d, "the new words hold all of its words: extend that one instead of adding a second "
                             "(an owner's quote itself is not edited)"))
    if not found:
        return
    seen = read_filter(conn, ctx.actor, ctx.actor_session, "decisions", [d for d, _ in found],
                       lambda d: d["project_id"], public_global=True)
    for d, why in found:
        if d in seen:
            raise ValueError(
                f"NOT SAVED: {d['id']} \"{d['title']}\" is from the same message: {why}. Add what is missing to "
                f"{d['id']} (search words: tasks.py decision keywords {d['id']} add ...; an interpretation: "
                f"decision edit {d['id']} --interpretation ..., which on an owner's entry only the owner may). If this "
                "really is another point of the same answer, repeat with a summary that says which.")


@action("decision.add", "decision")
def decision_add(conn: sqlite3.Connection, ctx: Ctx, title: Any, topics: Any, author: Any,
                 words: Any = None, summary: Any = None, scope: Any = None, source: Any = None,
                 interpretation: Any = None, date: Any = None, status: Any = None, keywords: Any = None,
                 project: Any = None, slug: Any = None, supersedes: Any = None, ref: Any = None,
                 session: Any = None, judged: Any = None, none_touch: Any = None, shown: Any = None) -> Result:
    """A new decision. author owner: what the owner said, recorded active at once with their exact `words`
    (required, a string or a list of quotes) and the date (D-285). From an autonomous AFClaude session (MCP
    or the CLI inside a launched session) every quote must occur in one stored owner message of its own
    session (owner_words.find: an inbox message or a transcript prompt; `ref` = inbox:N | chat:S:UUID
    picks one when several match): the entry's date is that message's time and its source names it (D-104,
    D-285, D-198). `ref` may also name the owner's click on an answer button (inbox N, origin option): then the
    words are that option's exact text and the source says which option of which question. author task-manager: its own entry, active at once with no question (D-322), unless
    `supersedes` (ids of native entries) names an owner's or an owner-confirmed one: then it is proposed until
    the owner confirms it (decision.confirm), asks the owner a question about it (Q3), and the entries it
    supersedes are deleted when it is confirmed. `author` is
    always given (no default). At least one topic (D-284). The id is the next D-NNN from the DB alone (no
    id parameter, never the file's numbers); the slug (default: from the title) is unique per project;
    project None: the project of the entries it supersedes; without one, or if they differ, refused ("none"
    says install-wide; permissions.decision_home). The result's "where" names the place."""
    store._enum(author, store.DECISION_AUTHORS, "author")
    quotes = _quotes(words)
    autonomous = author == "owner" and decision_autonomous(conn, ctx)
    ev: owner_words.Evidence | None = None
    if ref is not None and not autonomous:
        raise ValueError("from (ref) names the owner's message an autonomous session records against: it is "
                         "not used for the owner's own entry or a proposal")
    if autonomous:
        if date is not None:
            raise ValueError("an owner's decision recorded by an autonomous session takes its date from the "
                             "owner's message: don't pass a date")
        pid = permissions.decision_home(conn, project, _ids(supersedes))
        ev = _owner_evidence(conn, ctx, "decision.add of an owner's decision", quotes, session, ref, option_ok=True,
                             project=pid)
        quotes = [owner_words.normalise(q) for q in quotes]
    f = {k: store._text(v, k) for k, v in (("summary", summary), ("scope", scope), ("source", source),
                                           ("interpretation", interpretation), ("date", date),
                                           ("status", status))}
    t = store._text(title, "title", required=True)
    decisions.check_title(t or "")
    if author == "owner" and not quotes:
        raise ValueError("an owner's decision needs the owner's exact words (words)")
    f["words"] = '" ... "'.join(quotes) if quotes else None     # rendered inside one pair of quotes
    tops = _topics(topics, True)
    kws = [_keyword(k) for k in (keywords if isinstance(keywords, list) else [] if keywords is None else [keywords])]
    sup = [_decision_row(conn, i)["id"] for i in _ids(supersedes)]
    verdicts = _judgements(judged)
    why_none = store._text(none_touch, "none_touch")
    if sup and author != "task-manager":
        raise ValueError("supersedes belongs to a task-manager proposal (confirming it replaces the originals); "
                         "an owner's entry that replaces another is the owner's to delete it")
    if sup and not any(_protected(_decision_row(conn, i)) for i in sup):
        raise ValueError(f"supersedes names only task-manager entries nobody confirmed ({', '.join(sup)}): those "
                         "are yours to change (decision.edit) or delete; supersedes is for an entry that "
                         "replaces an owner's one, which waits for the owner (D-322)")
    pid = permissions.decision_home(conn, project, sup)
    # whose statement an `owner` entry holds: an editor's or manager's (D-192) is a person's, not the owner's
    said_by: str | None = ev.who if ev is not None else None
    speakers: list[str | None] = [] if author != "owner" else [ctx.actor, None if ev is None else ev.actor]
    if author == "owner" and ev is None:
        w = owner_words.writer(conn, ctx.actor, [] if pid is None else [pid])
        said_by = None if w.owner else f'{w.role or "person"} "{w.name}"'
    kind = said_by or author
    if author == "owner":
        _refuse_duplicate(conn, ctx, f["words"], ev.label if ev is not None else f["source"], f["summary"],
                          set(sup) | {i for i, (v, _) in verdicts.items() if v == "replaces"})
    near = _judge_gate(conn, ctx, {"title": t, "words": f["words"], "summary": f["summary"], "keywords": kws,
                                   "scope": f["scope"], "topics": tops}, verdicts, why_none, _ids(shown), sup)
    replaced, conflicting = _plan_verdicts(conn, ctx, verdicts, author, f["words"], sup, speakers)
    if ev is not None:                                # "replaces" is by the owner's *newer* words only
        said = ev.at.astimezone(decisions.BERLIN).strftime("%Y-%m-%d")
        for o in replaced:
            if _protected(o) and said < str(o["date"])[:10]:
                raise ValueError(f"judge {o['id']}=replaces: the message is from {said}, older than that entry "
                                 f"({o['date']}): it can't replace it. {o['id']}=conflicts")
    # D-322: a task-manager's idea against a person's entry waits for a person; so does an editor's word against one
    # it does not reach (for all projects, another project)
    held = any(_protected(o) and (author == "task-manager" or any(
        a is not None and not owner_words.may_speak(conn, a, o["project_id"]) for a in speakers)) for o in conflicting)
    did = store.next_decision_id(conn)
    state = "proposed" if sup or held else "active"   # D-322: only a change to an owner's entry waits
    stat = f["status"] or ("active" if state == "active" else decisions.PROPOSED_STATUS)
    sl = store.check_decision_slug(conn, slug, pid) if slug is not None else _auto_slug(conn, t, pid, did)
    day, src = f["date"] or decisions.now_text(), f["source"]
    if ev is not None:
        day = ev.at.astimezone(decisions.BERLIN).strftime("%Y-%m-%d %H:%M")
        src = ev.label + (f"; {src}" if src else "")
    sup_text = ", ".join(sup) or None
    body = decisions.render_body(did, t, type=kind, date=day, status=stat, summary=f["summary"], words=f["words"],
                                 source=src, scope=f["scope"], interpretation=f["interpretation"],
                                 supersedes=sup_text)
    row = store.add_decision_entry(conn, {
        "id": did, "title": t, "type": kind, "date": day, "status": stat, "state": state, "author": author,
        "summary": f["summary"], "words": f["words"], "source": src, "scope": f["scope"],
        "interpretation": f["interpretation"], "body": body, "slug": sl, "project_id": pid, "keywords": kws,
        "topics": tops, "supersedes": sup_text}, ctx.actor)
    extra = _apply_verdicts(conn, ctx, row, verdicts, replaced, conflicting)
    if near:
        extra["judged"] = {d["id"]: (verdicts.get(d["id"]) or ("fits", ""))[0] for d in near}
        if why_none:
            extra["none_touch"] = why_none
    row = _decision_row(conn, did)
    view = dict(_decision_view(row), **extra)
    view["where"] = _project_name(conn, pid) or "for all projects"
    if state == "proposed" and not conflicting:       # the owner is asked, in this transaction (Q3)
        view["question"] = ask_decision_question(conn, ctx, row)["id"]
    if ev is not None:
        left = {} if ev.source else {"uncovered": open_parts(conn, ev, store.decision_quotes(conn),
                                                              store.decision_coverage_marks(conn))}
        return Result(dict(view, **_topic_note(conn, tops), evidence=ev.ref, **left), did, None,
                      dict(view, evidence=ev.ref))
    return Result(dict(view, **_topic_note(conn, tops)), did, None, view)


def _project_name(conn: sqlite3.Connection, pid: int | None) -> str | None:
    """A project's name, None for "for all projects"."""
    return None if pid is None else str(store._project_row(conn, pid)["name"])


def plan_decision_move(conn: sqlite3.Connection, ids: Any, project: Any) -> dict[str, Any]:
    """What decision.move would do, every id and slug checked, nothing written (also the dry run):
    {"project": the target's name or None, "project_id", "move": [the entries], "already": [ids there]}."""
    pid: int | None = None
    if project is not None:
        p = store.get_project(conn, project, nearest=False)
        if p is None:
            raise store.NotFound(f"no project {project!r}")
        pid = p["id"]
    if not isinstance(ids, list) or not ids:
        raise ValueError("decision.move: ids must be a list of at least one decision id")
    rows = [_decision_row(conn, i) for i in _ids(ids)]
    move = [d for d in rows if d["project_id"] != pid]
    name = _project_name(conn, pid)
    where = f"project {name}" if name else "the decisions for all projects"
    slugs = {d["slug"]: d["id"] for d in store.list_decision_entries(conn) if d["project_id"] == pid and d["slug"]}
    clashes = []
    for d in move:
        if d["slug"] and slugs.setdefault(d["slug"], d["id"]) != d["id"]:
            clashes.append(f"{d['id']} and {slugs[d['slug']]} both have the slug {d['slug']!r}")
    if clashes:
        raise ValueError(f"nothing moved, a slug must be unique in {where}: {'; '.join(clashes)} "
                         "(rename one with `tasks.py decision edit ID --slug NEW`)")
    return {"project": name, "project_id": pid, "move": move, "already": [d["id"] for d in rows if d not in move]}


@action("decision.move", "decision")
def decision_move(conn: sqlite3.Connection, ctx: Ctx, ids: Any, project: Any, reason: Any = None) -> Result:
    """Move decisions to a project (None: for all projects), all or nothing (D-235). Text, words and body stay.
    One audit row per moved decision with the project before and after, so moving back undoes it."""
    why = store._text(reason, "reason")
    plan = plan_decision_move(conn, ids, project)
    for d in plan["move"]:
        store.set_decision_project(conn, d["id"], plan["project_id"], ctx.actor)
        after = {"project_id": plan["project_id"], "project": plan["project"]}
        if why:
            after["reason"] = why
        store.add_audit(conn, ctx.actor, ctx.via, "decision.move", "decision", d["id"],
                        {"project_id": d["project_id"], "project": _project_name(conn, d["project_id"])}, after,
                        ctx.key, session=ctx.actor_session)
    res = {"project": plan["project"], "moved": [d["id"] for d in plan["move"]], "already": plan["already"]}
    return Result(res, changed=False)                   # audited above, one row per decision


def _ids(value: Any) -> list[str]:
    """A list of decision ids (or one, or none), each checked for shape, once each."""
    items = [] if value is None else value if isinstance(value, list) else [value]
    return list(dict.fromkeys(store.decision_id(i) for i in items))


def _decision_rerender(cur: Mapping[str, Any], **changes: Any) -> dict[str, Any]:
    """The editable fields of `cur` with `changes` applied, and the body rendered from them."""
    f = {k: cur[k] for k in DECISION_EDIT_FIELDS}
    f.update(changes)
    f["body"] = decisions.render_body(cur["id"], f["title"], type=cur["type"], date=f["date"], status=f["status"],
                           summary=f["summary"], words=f["words"], source=f["source"], scope=f["scope"],
                           interpretation=f["interpretation"], supersedes=cur["supersedes"])
    return f


def _message_about(conn: sqlite3.Connection, ref: Any) -> str | None:
    """The decision the inbox message `ref` (inbox:N) was written about, None for any other ref."""
    found = re.fullmatch(r"inbox:([1-9][0-9]{0,17})", str(ref or ""))
    m = None if found is None else store.get_inbox(conn, int(found.group(1)))
    return None if m is None else m.get("decision_id")


CHAT_FIELDS = ("title", "summary", "words")        # what a change asked for in the chat may write (+ keywords)


def _chat_edit(conn: sqlite3.Connection, ctx: Ctx, cur: Mapping[str, Any], fields: Mapping[str, Any], ref: Any,
               session: Any, keywords: Any, verdicts: dict[str, tuple[str, str]], why_none: str | None,
               shown: list[str]) -> Result:
    """decision.edit with `ref`: a change a person asked for under the entry on the Decisions page (X3, D-545). It
    counts at once (D-578): the entry then holds the pieces of `words` in their order, each quoted from that
    message or from the entry's present words (D-104: what still holds is kept as it was said), under the names
    of everyone whose words they are, and decision.undo brings the old wording back. A clash with another
    decision is not saved here (D-588): it goes in as its own entry (decision.add), which puts the question to a
    person."""
    what = f"decision.edit of {cur['id']}"
    if not decision_autonomous(conn, ctx):
        raise ValueError("from (ref) names the message an autonomous session changes a decision on")
    if _message_about(conn, ref) != cur["id"]:
        raise Forbidden(f"NOT SAVED: {ref} was not written about {cur['id']}: a change asked for under one decision "
                        "changes that one only")
    other = sorted(set(fields) - set(CHAT_FIELDS))
    if other:
        raise ValueError(f"{what} from a message writes words, summary, title and keywords, not {', '.join(other)}")
    if cur["state"] == "proposed":
        raise store.InvalidTransition(f"{cur['id']} still waits to be confirmed: propose it again instead")
    pieces = [owner_words.normalise(q) for q in _quotes(fields.get("words"))]
    if not pieces:
        raise ValueError(f"{what} from a message needs the words it asks for, quoted from it (--words)")
    message = store.get_inbox(conn, int(str(ref).split(":")[1]))
    assert message is not None          # _message_about found it
    said = owner_words.normalise(str(message["text"]))
    old = [owner_words.normalise(p) for p in decision_compaction.PIECE_RE.split(str(cur["words"] or "").strip('"'))]
    new_pieces = [q for q in pieces if owner_words._has(said, q)]
    kept = [q for q in pieces if any(owner_words._has(p, q) for p in old)]
    for q in pieces:
        if q not in new_pieces and q not in kept:
            raise Forbidden(f"NOT SAVED: {q!r} is neither in that message nor in the present words of {cur['id']}: "
                            "quote each piece exactly, whole words")
    if not new_pieces:
        raise Forbidden(f"NOT SAVED: no piece is quoted from {ref}: at least one has to be")
    ev = _owner_evidence(conn, ctx, what, new_pieces, session, ref, project=cur["project_id"])
    words = '" ... "'.join(pieces)      # rendered inside one pair of quotes, as decision.add joins several
    title = store._text(fields.get("title"), "title") or cur["title"]
    if title != cur["title"]:
        decisions.check_title(title)
    summary = store._text(fields.get("summary"), "summary")
    kws = None if keywords is None else [_keyword(k) for k in
                                         (keywords if isinstance(keywords, list) else [keywords])]
    near = _judge_gate(conn, ctx, {"title": title, "words": words, "summary": summary,
                                   "keywords": cur["effective_keywords"] if kws is None else kws,
                                   "scope": cur["scope"], "topics": cur["topics"]},
                       verdicts, why_none, shown, [cur["id"]])
    clash = sorted(i for i, (v, _) in verdicts.items() if v in ("conflicts", "replaces"))
    if clash:
        raise Forbidden(f"NOT SAVED: the new wording clashes with or replaces {', '.join(clash)}: record it as its "
                        "own entry (decision add, judging them), which asks a person where one has to choose (D-588)")
    kind = decisions.type_of([ev.who or "the owner"] + (decisions.speakers(cur["type"]) if kept else []))
    source = ev.label if not kept or not cur["source"] else f"{ev.label}; earlier: {cur['source']}"
    new: dict[str, Any] = {k: cur[k] for k in DECISION_EDIT_FIELDS}
    new.update(title=title, type=kind, author="owner", words=words, summary=summary, source=source,
               date=ev.at.astimezone(decisions.BERLIN).strftime("%Y-%m-%d %H:%M"), interpretation=None)
    new["body"] = decisions.render_body(cur["id"], title, type=kind, date=new["date"], status=new["status"],
                                        summary=summary, words=words, source=new["source"], scope=new["scope"],
                                        interpretation=None, supersedes=cur["supersedes"])
    after = store.update_decision_entry(conn, cur["id"], new, ctx.actor)
    if kws is not None:
        after = _set_keywords(conn, after, kws, ctx.actor)
    linked = [i for i, (v, _) in verdicts.items() if v == "refines"
              and not any(x["id"] == i and x["kind"] == "refines" and x["direction"] == "out" for x in cur["links"])]
    for i in linked:
        store.set_decision_link(conn, cur["id"], i, "refines", True, ctx.actor)
    extra: dict[str, Any] = {"evidence": ev.ref}
    dropped = _left_out(old, kept)
    if dropped:
        extra["dropped"] = dropped
    if linked:
        extra["linked"] = linked
    if near and why_none:
        extra["none_touch"] = why_none
    view = dict(_decision_view(_decision_row(conn, cur["id"])), **extra)
    # the audit row keeps what differs only; `left` keeps how the entry stood after it, for decision.undo
    return Result(view, cur["id"], _decision_view(cur), dict(view, left={k: view[k] for k in UNDO_SAME}))


def _left_out(old: Sequence[str], kept: Sequence[str]) -> list[str]:
    """What of the pieces `old` no piece of `kept` quotes: the parts a change drops."""
    rest = [p for p in old if p]
    for q in kept:
        pattern = r"(?<![A-Za-z0-9-])" + re.escape(q) + r"(?![A-Za-z0-9])"
        for i, p in enumerate(rest):
            found = re.search(pattern, p)
            if found:
                rest[i:i + 1] = [p[:found.start()], p[found.end():]]
                break
    return [s.strip() for s in rest if re.search(r"\w", s)]


def _set_keywords(conn: sqlite3.Connection, cur: Mapping[str, Any], wanted: Sequence[str], by: str) -> store.Row:
    """Make `wanted` the effective keywords of `cur` (the source's own stay stored beside the changes)."""
    low = {k.lower() for k in wanted}
    own = {str(k).lower() for k in cur.get("keywords") or []}
    return store.set_decision_keywords(conn, cur["id"], [k for k in wanted if k.lower() not in own],
                                       sorted(own - low), by)


# what decision.undo puts back, and what has to be as the change left it
UNDO_FIELDS = ("title", "type", "author", "date", "status", "summary", "words", "source", "scope",
               "interpretation", "body")
UNDO_SAME = UNDO_FIELDS + ("keywords", "state", "supersedes", "project_id")


def chat_change(conn: sqlite3.Connection, cur: Mapping[str, Any]) -> tuple[int, dict[str, Any], list[str]]:
    """The change decision.undo would take back: (its audit row's id, the fields it changed as they were before it,
    the links it added). Only the last change of `cur`, made through its chat, while the entry still is as it left
    it; else Conflict with the sentence a person reads."""
    row = conn.execute("SELECT id, action, before, after FROM audit_log WHERE target_type = 'decision' AND "
                       "target_id = ? AND action IN ('decision.edit', 'decision.undo') ORDER BY id DESC LIMIT 1",
                       (cur["id"],)).fetchone()
    after = json.loads(row["after"]) if row is not None and row["after"] else {}
    if row is None or row["action"] != "decision.edit" or _message_about(conn, after.get("evidence")) != cur["id"]:
        raise Conflict("There is no change from this chat left to take back.")
    now, left = _decision_view(cur), after["left"]
    if now["project_id"] != left["project_id"]:
        raise Conflict("This decision was moved to another project since: the change can't be taken back.")
    if any(now[k] != left[k] for k in UNDO_SAME):
        raise Conflict("This decision was changed again since: the change can't be taken back.")
    return int(row["id"]), json.loads(row["before"]), after.get("linked", [])


@action("decision.undo", "decision")
def decision_undo(conn: sqlite3.Connection, ctx: Ctx, decision: Any, version: Any = None) -> Result:
    """Take back the last change made through a decision's chat (D-578): wording, title and keywords as they were
    before it. Who may change the decision may (D-735). An audited change of its own."""
    cur = _decision_row(conn, decision)
    _require_decider(conn, ctx, cur["project_id"])
    _check_version(cur, version, f"decision {cur['id']}")
    undid, old, linked = chat_change(conn, cur)
    back = store.update_decision_entry(conn, cur["id"], {k: old[k] for k in UNDO_FIELDS if k in old}, ctx.actor)
    if "keywords" in old:
        back = _set_keywords(conn, back, old["keywords"], ctx.actor)
    for i in linked:
        if store.get_decision_entry(conn, i) is not None:
            store.set_decision_link(conn, cur["id"], i, "refines", False, ctx.actor)
    view = dict(_decision_view(_decision_row(conn, cur["id"])), undid=undid)
    return Result(view, cur["id"], _decision_view(cur), view)


@action("decision.edit", "decision", extra=DECISION_EDIT_FIELDS + ("slug",))
def decision_edit(conn: sqlite3.Connection, ctx: Ctx, decision: Any, version: Any = None, ref: Any = None,
                  session: Any = None, keywords: Any = None, judged: Any = None, none_touch: Any = None,
                  shown: Any = None, **fields: Any) -> Result:
    """Overwrite fields of a native decision (D-158: the old text is in the audit row): title, date, status,
    summary, words, source, scope, interpretation, slug (None clears an optional field; title can't be
    empty). An owner's decision can't be edited by an autonomous session (D-104), except that the
    task-manager changes its title, and only that (D-661; the matrix holds it to its own project). Nobody edits its
    words or summary (a rewording is a proposal, D-285); the state changes through decision.confirm /
    expire / delete. `ref` (inbox:N): a change asked for in the entry's chat (_chat_edit); keywords, judged,
    none_touch and shown go with it only."""
    cur = _decision_row(conn, decision)
    _check_version(cur, version, f"decision {cur['id']}")
    if ref is not None:
        return _chat_edit(conn, ctx, cur, fields, ref, session, keywords, _judgements(judged),
                          store._text(none_touch, "none_touch"), _ids(shown))
    if any(x is not None for x in (keywords, judged, none_touch, shown)):
        raise ValueError("keywords, judge, none_touch and shown go with --from (a change asked for in the chat)")
    _decision_edit_guard(conn, ctx, cur, fields)
    if not fields:
        raise ValueError("decision.edit: nothing to change")
    changes: dict[str, Any] = {}
    for k, v in fields.items():
        if k == "slug":
            changes[k] = store.check_decision_slug(conn, v, cur["project_id"], cur["id"]) if v is not None else None
        else:
            changes[k] = store._text(v, k, required=k == "title")
    if changes.get("title") not in (None, cur["title"]):
        decisions.check_title(changes["title"])
    if _protected(cur) and ("words" in changes or "summary" in changes):
        raise ValueError(f"{cur['id']} is the owner's or confirmed by the owner: its words and summary are not "
                         "edited, by anyone (D-104, D-285). A rewording is the task-manager's proposal: add it as "
                         "its own entry (author task-manager) and link it; the owner's own correction is a "
                         "delete + add")
    new = _decision_rerender(cur, **{k: v for k, v in changes.items() if k in DECISION_EDIT_FIELDS})
    new.update({k: v for k, v in changes.items() if k == "slug"})
    if all(cur.get(k) == new[k] for k in changes):
        return Result(_decision_view(cur), cur["id"], None, None, changed=False)
    after = store.update_decision_entry(conn, cur["id"], new, ctx.actor)
    qid = _reword_decision_question(conn, after)
    extra = {"question": qid} if qid is not None else {}
    return Result(dict(_decision_view(after), **extra), cur["id"], _decision_view(cur),
                  dict(_decision_view(after), **extra))


def _decision_remove(conn: sqlite3.Connection, ctx: Ctx, cur: Mapping[str, Any], version: Any,
                     reason: str) -> Result:
    """Delete `cur` with its topics and links; the audit row holds the whole old entry and the reason."""
    _check_version(cur, version, f"decision {cur['id']}")
    store.delete_decision_entry(conn, cur["id"])
    qid = _close_decision_question(conn, cur["id"], "was deleted" + (f" ({reason})" if reason else ""))
    _drop_conflicts(conn, ctx, cur["id"], reason or "deleted")
    extra = {"question": qid} if qid is not None else {}
    return Result({"id": cur["id"], "deleted": True, "reason": reason, **extra}, cur["id"],
                  _decision_view(cur), {"deleted": True, "reason": reason, **extra})


@action("decision.delete", "decision")
def decision_delete(conn: sqlite3.Connection, ctx: Ctx, decision: Any, reason: Any, version: Any = None) -> Result:
    """Delete a native decision that no longer applies (replaced, withdrawn) with its topics and links; the
    whole old entry and the reason stay in the audit row (D-158: the change history). An owner's decision:
    not for an autonomous session (D-104)."""
    cur = _decision_row(conn, decision)
    _decision_owner_guard(conn, ctx, cur, "delete")
    return _decision_remove(conn, ctx, cur, version, store._text(reason, "reason", required=True))


@action("decision.expire", "decision")
def decision_expire(conn: sqlite3.Connection, ctx: Ctx, decision: Any, reason: Any = None,
                    version: Any = None, words: Any = None, ref: Any = None, session: Any = None) -> Result:
    """An expired one-off or a finished entry leaves the list for the change history (D-286): deleted with the reason
    "expired" (plus `reason`) in the audit row. An autonomous session may do this to an owner's (or confirmed) entry
    only when its Status says "active until <date>" with that date past (D-278), or as a task-manager on the owner's
    yes (D-104): `words` from the owner's message `ref` (inbox:N, their answer click included), checked like every
    owner quote; words, source and the answered question go into the reason."""
    cur = _decision_row(conn, decision)
    quote, src = store._text(words, "words"), store._text(ref, "from")
    extra = store._text(reason, "reason")
    if (quote is None) != (src is None):
        raise ValueError("the owner's yes is words and from together (--words \"...\" --from inbox:N)")
    autonomous = _protected(cur) and decision_autonomous(conn, ctx)
    if src is not None and _message_about(conn, src) not in (None, cur["id"]):
        raise Forbidden(f"decision.expire of {cur['id']}: {src} was written about another decision")
    if quote is not None:
        if not autonomous:
            raise ValueError("words and from are an autonomous session's proof for an owner's entry: not used here")
        if not ctx.actor.startswith("task-manager:"):
            raise Forbidden(f"decision.expire of {cur['id']} on the owner's words is the task-manager's alone")
        ev = _owner_evidence(conn, ctx, f"decision.expire of {cur['id']}", [quote], session, src, option_ok=True,
                             project=cur["project_id"])
        said = f'{ev.who or "owner"}: "{owner_words.normalise(quote)}" ({ev.label}'
        row = conn.execute("SELECT question_id FROM inbox_messages WHERE id = ?",
                           (int(ev.ref.split(":")[1]),)).fetchone() if ev.ref.startswith("inbox:") else None
        if row is not None and row[0] is not None:
            said += f", answers question #{row[0]}"
        extra = "; ".join(x for x in (extra, said + ")") if x)
    elif autonomous:
        until = decisions.until_of(cur["status"] or "")
        if until is None or datetime.now(decisions.BERLIN) < until:
            raise Forbidden(f"decision.expire of {cur['id']} is not allowed for an autonomous AFClaude session: "
                            "its Status is not an 'active until <date>' that has passed (D-278, D-286). With the "
                            "owner's yes: the task-manager gives it as words and from (--words, --from inbox:N)")
    return _decision_remove(conn, ctx, cur, version, "expired" + (f": {extra}" if extra else ""))


@action("decision.confirm", "decision")
def decision_confirm(conn: sqlite3.Connection, ctx: Ctx, decision: Any, version: Any = None, ref: Any = None,
                     session: Any = None) -> Result:
    """The owner confirms a proposal: it becomes active (D-285), stored as confirmed (confirmed_at /
    confirmed_by): from then on it is protected like an owner's entry (D-104), and its open question is
    closed. An active entry needs no confirmation (D-322): confirming one is a no-op. An autonomous AFClaude
    session (the task-manager the owner chats with) confirms only against an owner message of its own session
    that names the id (owner_words.find; `ref` picks one when several do; D-104, D-198). The entries a
    proposal `supersedes` are deleted in the same transaction, each audited "replaced by D-NNN"; the confirm
    is refused (nothing written) if one of them no longer exists."""
    cur = _decision_row(conn, decision)
    autonomous = decision_autonomous(conn, ctx)
    if ref is not None and not autonomous:
        raise ValueError("from (ref) names the owner's message an autonomous session confirms against; "
                         "the owner confirms without it")
    _check_version(cur, version, f"decision {cur['id']}")
    if store.decision_open_conflicts(cur):
        raise store.InvalidTransition(f"{cur['id']} is in an open conflict with "
                                      f"{', '.join(store.decision_open_conflicts(cur))}: settle that first")
    if decisions.question_kind(cur) is None:
        if cur["state"] == "active":
            return Result(_decision_view(cur), cur["id"], None, None, changed=False)
        raise store.InvalidTransition(f"{cur['id']} is {cur['state']}, not proposed")
    ev: owner_words.Evidence | None = None
    if autonomous:
        ev = _owner_evidence(conn, ctx, f"decision.confirm of {cur['id']}", [cur["id"]], session, ref, word=True,
                             since=max(filter(None, (store.parse_iso(cur["imported_at"]),
                                                    store.parse_iso(cur["updated_at"])))),
                             project=cur["project_id"])
    return _apply_confirm(conn, ctx, cur, ev)


def _apply_confirm(conn: sqlite3.Connection, ctx: Ctx, cur: Mapping[str, Any],
                   ev: owner_words.Evidence | None) -> Result:
    """decision.confirm's write (also question.decide's approve / edit): `cur` is a proposal. The caller has
    checked who may."""
    olds = []
    for i in decisions.supersedes_ids(cur["supersedes"]):
        old = store.get_decision_entry(conn, i)
        if old is None:
            raise store.NotFound(f"{cur['id']} replaces {i}, which no longer exists: nothing was confirmed; edit "
                                 f"the proposal's replaced list or propose it again (decision.delete {cur['id']})")
        olds.append(_decision_row(conn, i))
    _require_speaker(conn, [ctx.actor, None if ev is None else ev.actor], [cur, *olds], "confirm this")
    status = "active" if (cur["status"] or "").startswith(decisions.PROPOSED_PREFIX) else cur["status"]
    body = decisions.render_body(cur["id"], cur["title"], type=cur["type"], date=cur["date"], status=status,
                                 summary=cur["summary"], words=cur["words"], source=cur["source"],
                                 scope=cur["scope"], interpretation=cur["interpretation"],
                                 supersedes=cur["supersedes"])
    after = store.set_decision_state(conn, cur["id"], "active", status, body, ctx.actor)
    for old in olds:
        store.delete_decision_entry(conn, old["id"])
        store.add_audit(conn, ctx.actor, ctx.via, "decision.delete", "decision", old["id"], _decision_view(old),
                        {"deleted": True, "reason": f"replaced by {cur['id']}"}, session=ctx.actor_session)
        _close_decision_question(conn, old["id"], f"was replaced by {cur['id']}")
        _drop_conflicts(conn, ctx, old["id"], f"replaced by {cur['id']}")
    extra: dict[str, Any] = {}
    qid = _close_decision_question(conn, cur["id"], "was confirmed")
    if qid is not None:
        extra["question"] = qid
    if olds:
        extra["replaced"] = [o["id"] for o in olds]
    if ev is not None:
        extra["evidence"] = ev.ref
    return Result(dict(_decision_view(after), **extra), cur["id"], _decision_view(cur),
                  dict(_decision_view(after), **extra))


@action("decision.activate_own", "decision")
def decision_activate_own(conn: sqlite3.Connection, ctx: Ctx, dry_run: Any = False,
                          owner_entries: Any = None) -> Result:
    """The one-off migration to D-322 (CLI only: decisions.py activate-own): the task-manager's entries that
    waited for the owner but change no owner's decision become active at once, and their decision questions
    are closed (cancelled, reason "D-322"); an entry whose `supersedes` names other entries (a replacement,
    rewording or merge of an owner's one) stays proposed with its question. `owner_entries`: ids of
    task-manager entries that record the owner's own answer (its words, no replacement list): active and
    confirmed, as the owner's. An entry whose question is open but that is active already only loses the
    question. Idempotent: a second run finds nothing. dry_run: the lists, nothing written."""
    if ctx.via != SEED_ACTOR_VIA:
        raise Forbidden(f"decision.activate_own is for the CLI only (decisions.py activate-own), not {ctx.via}")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be true or false")
    owners = _ids(owner_entries)
    for i in owners:
        d = _decision_row(conn, i)
        if d["author"] != "task-manager" or not d["words"] or decisions.replaced_ids(d["supersedes"]):
            raise ValueError(f"{i} is not a task-manager entry that records the owner's words and replaces nothing")
    activate: list[str] = []
    as_owner: list[str] = []
    stay: dict[str, list[str]] = {}
    close: list[int] = []
    for d in store.list_decision_entries(conn, ("proposed", "active")):
        if d["author"] != "task-manager":
            continue
        q = store.open_decision_question(conn, d["id"])
        if d["state"] == "active" and q is None:
            continue
        if d["id"] in owners:
            (as_owner if d["state"] == "proposed" else activate).append(d["id"])
        elif decisions.replaced_ids(d["supersedes"]):
            stay[d["id"]] = decisions.replaced_ids(d["supersedes"])
            continue
        else:
            activate.append(d["id"])
        if q is not None:
            close.append(int(q["id"]))
    report: dict[str, Any] = {"active": activate, "active_as_owners": as_owner, "questions_closed": close,
                              "stay_proposed": stay, "dry_run": dry_run}
    if dry_run or not (activate or as_owner):
        return Result(report, "activate_own", changed=False)
    for did in activate + as_owner:
        cur = _decision_row(conn, did)
        status = "active" if (cur["status"] or "").startswith(decisions.PROPOSED_PREFIX) else cur["status"]
        body = decisions.render_body(did, cur["title"], type=cur["type"], date=cur["date"], status=status,
                                     summary=cur["summary"], words=cur["words"], source=cur["source"],
                                     scope=cur["scope"], interpretation=cur["interpretation"],
                                     supersedes=cur["supersedes"])
        if did in as_owner:
            after = store.set_decision_state(conn, did, "active", status, body, ctx.actor)
        elif cur["state"] == "proposed":
            after = store.set_decision_active(conn, did, status, body, ctx.actor)
        else:
            after = cur
        q = store.open_decision_question(conn, did)
        if q is not None:
            store.cancel_task(conn, q["id"], "D-322")
        _audit_row(conn, ctx, "decision.activate", "decision", did, _decision_view(cur), _decision_view(after))
    return Result(report, "activate_own", None, report)


@action("decision.topics", "decision")
def decision_topics(conn: sqlite3.Connection, ctx: Ctx, decision: Any, op: Any, topics: Any,
                    version: Any = None) -> Result:
    """Add or remove topics of one decision (any origin; D-284: free keywords, 'all' allowed, few in
    total: reuse before adding). Adding one it has is a no-op; removing one it lacks, or its last one,
    is an error (an entry keeps at least one)."""
    store._enum(op, ("add", "remove"), "op")
    cur = _decision_row(conn, decision)
    _check_version(cur, version, f"decision {cur['id']}")
    words = _topics(topics, True)
    have = cur["topics"]
    if op == "add":
        new = [t for t in words if t not in have]
        gone: list[str] = []
    else:
        missing = [t for t in words if t not in have]
        if missing:
            raise ValueError(f"{cur['id']} has no topic {', '.join(missing)} (its topics: {', '.join(have)})")
        new, gone = [], words
        if not [t for t in have if t not in words]:
            raise ValueError(f"{cur['id']} must keep at least one topic (D-284): add the new one first")
    if not new and not gone:
        return Result({"id": cur["id"], "topics": have, "version": cur["version"]}, cur["id"], None, None,
                      changed=False)
    after = store.set_decision_topics(conn, cur["id"], new, gone, ctx.actor)
    return Result(dict({"id": after["id"], "topics": after["topics"], "version": after["version"]},
                       **_topic_note(conn, new)),
                  cur["id"], {"topics": have}, {"topics": after["topics"]})


@action("decision.link", "decision")
def decision_link(conn: sqlite3.Connection, ctx: Ctx, decision: Any, to: Any, kind: Any, op: Any = "add") -> Result:
    """Relate two decisions (any origin): `decision` refines | requires | conflicts `to`; shown with every
    hit. op remove deletes the link (an error when there is none); adding an existing one is a no-op."""
    store._enum(op, ("add", "remove"), "op")
    store._enum(kind, store.DECISION_LINK_KINDS, "kind")
    a, b = _decision_row(conn, decision), _decision_row(conn, to)
    before = [store.link_text(x) for x in a["links"]]
    if not store.set_decision_link(conn, a["id"], b["id"], kind, op == "add", ctx.actor):
        if op == "remove":
            raise ValueError(f"{a['id']} has no link {kind} {b['id']}")
        return Result({"id": a["id"], "links": before}, a["id"], None, None, changed=False)
    after = _decision_row(conn, a["id"])
    links = [store.link_text(x) for x in after["links"]]
    return Result({"id": a["id"], "links": links}, a["id"], {"links": before}, {"links": links})


# ---- questions (phase 4b Q3, §3.4): the owner answers a decision question with one of its choices

DECISION_NOTE_REASON = "a decision answer: the change is already applied, so no triage"


def _owner_answer_only(ctx: Ctx, conn: sqlite3.Connection, name: str) -> None:
    if ctx.via not in ("dashboard", "cli") or decision_autonomous(conn, ctx):
        raise Forbidden(f"{name} is the owner's: not for MCP or an autonomous AFClaude session (D-104)")


def _answer_message(conn: sqlite3.Connection, ctx: Ctx, t: Mapping[str, Any], text: str, origin: str = "typed",
                    noted: str | None = None) -> store.Row:
    """What the owner answered on question `t` becomes an inbox message from the owner (verbatim, with
    question_id) for the question's task-manager: the one way an answer reaches it (§0). `origin`: typed, or
    option / edit when the text is the task-manager's wording (never counted as the owner's words, D-285).
    `noted`: a verdict note given at once (a decision answer). Audited as inbox.post."""
    sid = _inbox_session(conn, t["project_id"])
    if store.new_project_id(sid) is not None:
        noted = noted or NEW_PROJECT_REASON
    m = store.add_inbox(conn, text, sid, ctx.actor, question_id=t["id"], noted=noted, origin=origin)
    _audit_row(conn, ctx, "inbox.post", "inbox", m["id"], None, _inbox_audit(m))
    return m


@action("question.answer", "task")
def question_answer(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, answer: Any = None, option: Any = None) -> Result:
    """The owner answers a plain question (no decision behind it; the dashboard's answer box or an option
    button, D-300): the answer is stored on the question (it is done) and as an inbox message from the owner
    with question_id, in the same transaction, so it is triaged and delivered like any other (the delivery
    names the question) and nothing is stored without its delivery path. `answer`: what the owner typed
    (origin typed). `option`: the 0-based index of one of the question's options: the server stores that
    option's text, as an `option` row that owner_words never counts as the owner's words (it is the
    task-manager's wording, D-285). One of the two. The same answer again right after it was given is a no-op
    success (a double submit). A decision question is refused: question.decide. Owner-only: the dashboard
    and the owner's own CLI, never MCP."""
    _owner_answer_only(ctx, conn, "question.answer")
    t = _task(conn, task_id)
    if t["kind"] != store.QUESTION_KIND:
        raise ValueError(f"task #{task_id} isn't a question (task.answer answers a blocked task)")
    if t.get("decision_id"):
        raise ValueError(f"question #{task_id} asks about decision {t['decision_id']}: decide it with "
                         "question.decide (approve / edit / reject, or confirm / drop)")
    if (answer is None) == (option is None):
        raise ValueError("give the answer (typed text) or the option (its index), not both and not neither")
    origin = "typed"
    if option is not None:
        opts = list(t.get("options") or [])
        if isinstance(option, bool) or not isinstance(option, int) or not 0 <= option < len(opts):
            raise ValueError(f"option must be the index (0..{len(opts) - 1}) of one of the question's options"
                             if opts else f"question #{task_id} has no options")
        answer, origin = opts[option], "option"
    if (t["status"] != "blocked" and t["answer"] is not None and isinstance(answer, str)
            and answer.strip() == t["answer"] and store.task_events(conn, task_id)[-1]["event"] == "answered"):
        return Result(t, task_id, t, t, changed=False)
    if t["status"] != "blocked":
        raise store.InvalidTransition(f"question #{task_id} is {t['status']}: it was answered or closed already")
    for c in store.decision_conflicts(conn):
        if c["question_id"] == t["id"] and not c["resolved_at"]:
            _require_speaker(conn, [ctx.actor], [_decision_row(conn, c["newer"]), _decision_row(conn, c["older"])],
                             "answer this")
    after = store.answer_task(conn, task_id, answer)
    m = _answer_message(conn, ctx, t, answer, origin)
    for c in store.decision_conflicts(conn):
        if c["question_id"] == t["id"] and not c["resolved_at"]:
            if option is not None:      # only a click settles it at once (D-588); typed words are read by the
                w = owner_words.writer(conn, ctx.actor, [] if t["project_id"] is None else [t["project_id"]])
                _settle(conn, ctx, c, ("newer", "older")[option], None, t["id"], w.short)  # task-manager first
    return Result({**after, "inbox": m["id"]}, task_id, t, after)


@action("question.decide", "task")
def question_decide(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, choice: Any, decision_version: Any,
                    text: Any = None, note: Any = None, title: Any = None) -> Result:
    """The owner decides a decision question (one that asks about a proposal, a task-manager entry that changes
    an owner's decision): approve (confirm; the entries it replaces are deleted), edit (`text` replaces its
    summary, `title` its title, then confirm) or reject (deleted; the originals stay). `note` is the owner's
    reason. `decision_version`: the entry's version
    the owner saw (a stale one is refused, nothing written). The question is closed with the choice as its
    answer; the entry's change (decision.edit, decision.confirm | decision.delete, on the entry) and the
    question.decide row (on the question) are audited, in this transaction.
    Owner-only: the dashboard and the owner's own CLI, never MCP or an autonomous session (D-104)."""
    _owner_answer_only(ctx, conn, "question.decide")
    t = _task(conn, task_id)
    did = t.get("decision_id")
    if t["kind"] != store.QUESTION_KIND or not did:
        raise ValueError(f"task #{task_id} isn't a decision question: answer it with task.answer")
    if t["status"] != "blocked":
        raise store.InvalidTransition(f"question #{task_id} is {t['status']}: it was answered or closed already")
    cur = store.get_decision_entry(conn, did)
    if cur is None:
        raise store.NotFound(f"{did} no longer exists: close question #{task_id} (question.close)")
    if decisions.question_kind(cur) is None:
        raise store.InvalidTransition(f"{did} is {cur['state']}" + (", confirmed" if cur.get("confirmed_at") else "")
                                      + f": it needs no decision any more, close question #{task_id} "
                                      "(question.close)")
    state_before = cur["state"]
    store._enum(choice, decisions.PROPOSAL_CHOICES, "choice")
    if isinstance(decision_version, bool) or not isinstance(decision_version, int):
        raise ValueError("decision_version: the version of the entry the owner saw (an integer)")
    _check_version(cur, decision_version, f"decision {did}")
    body = store._text(text, "text")
    new_title = store._text(title, "title")
    reason_note = store._text(note, "note")
    if choice == "edit" and not body:
        raise ValueError("edit needs the new summary (text)")
    if choice == "edit" and " ".join((body or "").split()) == " ".join((cur["summary"] or "").split()):
        raise ValueError(f"the edit text equals the current summary of {did}: approve it instead")
    if choice != "edit" and (body or new_title):
        raise ValueError("text and title belong to an edit")
    store.answer_task(conn, task_id, choice)          # first: the entry's own actions then find no open question
    if choice == "edit":
        new = _decision_rerender(cur, summary=body, **({"title": new_title} if new_title else {}))
        edited = store.update_decision_entry(conn, did, new, ctx.actor)
        _audit_row(conn, ctx, "decision.edit", "decision", did, _decision_view(cur), _decision_view(edited))
        cur = edited
    if choice == "reject":
        by = owner_words.writer(conn, ctx.actor, [] if cur["project_id"] is None else [cur["project_id"]]).short
        res = _decision_remove(conn, ctx, cur, None, f"rejected by {by}" + (f": {reason_note}" if reason_note else ""))
        _audit_row(conn, ctx, "decision.delete", "decision", did, res.before, res.after)
    else:
        res = _apply_confirm(conn, ctx, cur, None)
        _audit_row(conn, ctx, "decision.confirm", "decision", did, *res.audit_pair())
    after_state = "deleted" if choice == "reject" else "active"
    out: dict[str, Any] = {"question": task_id, "decision_id": did, "choice": choice, "decision": res.result}
    # what the owner wrote reaches the task-manager, each part as its own row: the edit text is the owner's
    # rewrite of the task-manager's summary (origin edit: not counted as the owner's words), the note is typed
    rows = [(x, o) for x, o in ((body, "edit"), (reason_note, "typed")) if x]
    ids = [_answer_message(conn, ctx, t, x, o, noted=DECISION_NOTE_REASON)["id"] for x, o in rows]
    if ids:
        out["inbox"], out["inbox_ids"] = ids[0], ids
    return Result(out, task_id,
                  {"status": "blocked", "decision_state": state_before},
                  {"status": "done", "answer": choice, "decision_state": after_state, "note": reason_note})


@action("question.close", "task")
def question_close(conn: sqlite3.Connection, ctx: Ctx, task_id: Any, reason: Any, version: Any = None) -> Result:
    """The task-manager closes a question that no longer needs the owner (D-102, D-105): cancelled with the
    reason, audited. Only open questions. One about a decision entry that still waits for the owner is
    refused (it closes when the entry is confirmed or deleted)."""
    t = _task(conn, task_id)
    if t["kind"] != store.QUESTION_KIND:
        raise ValueError(f"task #{task_id} isn't a question (task.cancel closes a task)")
    if t["status"] != "blocked":
        raise store.InvalidTransition(f"question #{task_id} is {t['status']}: only an open one is closed")
    _check_question_closable(conn, t)
    r = store._text(reason, "reason", required=True)
    return _task_change(conn, task_id, version, lambda: store.cancel_task(conn, task_id, r))


# ---- the question import (phase 4b Q3 W3, docs/phase4_plan.md): the DB becomes the only question list;
# questions.py parses and checks (plan_import), this applies it in the one transaction perform() gives it

@action("question.import", "task")
def question_import(conn: sqlite3.Connection, ctx: Ctx, path: Any = None, project: Any = None,
                    dry_run: Any = False, backup: Any = None) -> Result:
    """The one-time cut-over (CLI only: refused for MCP and the dashboard). Each item of OPEN_QUESTIONS.md
    becomes a question for the project (title = the heading without its Q-...: label, D-263; text = the
    item verbatim, D-279), asked the way task.ask asks one; then every proposal
    without an open question gets its decision question (ensure_decision_questions).
    Meta questions_source=db, questions_file_sha and questions_imported (every question id the import made, a
    record). dry_run: the checks and the counts, nothing written. There is no undo (phase 4b Q5 retired the
    file; the preqimport backup is the way back). The preconditions are in questions.plan_import; any failure
    writes nothing."""
    if ctx.via != questions.IMPORT_VIA:
        raise Forbidden(f"question.import is for the CLI only (questions.py import), not {ctx.via}")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be true or false")
    plan = questions.plan_import(conn, os.path.abspath(store._text(path, "path", required=True)),
                                 store._text(project, "project"))
    pending = pending_decision_questions(conn)
    report: dict[str, Any] = {
        "file": plan.file, "sha256": plan.sha, "project": plan.project,
        "items": [{"title": it.title, "chars": it.chars, "style": it.style} for it in plan.items],
        "counts": {"items": len(plan.items), "proposals": len(pending),
                   "questions": len(plan.items) + len(pending)}}
    if dry_run:
        return Result(dict(report, dry_run=True), "import", changed=False)
    ids = [int(store.ask_question(conn, it.text, plan.project, ctx.session, it.title)["id"]) for it in plan.items]
    asked = ensure_decision_questions(conn, ctx)
    if len(asked) != len(pending) or len(ids) != len(plan.items):
        raise RuntimeError(f"question.import: the counts do not add up ({len(ids)} of {len(plan.items)} items, "
                           f"{len(asked)} of {len(pending)} decision questions): nothing was written")
    every = ids + [int(a["question"]) for a in asked]
    store.set_meta(conn, questions.SOURCE_META, "db")
    store.set_meta(conn, questions.FILE_SHA_META, plan.sha)
    store.set_meta(conn, questions.IMPORTED_META, json.dumps(
        {"at": store.now_iso(), "backup": backup, "sha256": plan.sha, "items": ids,
         "decisions": {a["decision"]: a["question"] for a in asked}}, ensure_ascii=False))
    out = dict(report, dry_run=False, backup=backup, question_ids=every)
    return Result(out, "import", {"source": "file"},
                  {"source": "db", "sha256": plan.sha, "counts": report["counts"], "backup": backup,
                   "questions": every})


# ---- the seeding (phase 4b Q2, §3.3): the DB becomes the only decision source; decisions.py checks and
# counts (seed_plan), this applies it in the one transaction perform() gives it

SEED_ACTOR_VIA = "cli"


@action("decision.seed", "decision")
def decision_seed(conn: sqlite3.Connection, ctx: Ctx, path: Any = None, topics: Any = None, merges: Any = None,
                  keep: Any = None, dry_run: Any = False, backup: Any = None) -> Result:
    """The one-time cut-over (CLI only: refused for MCP and the dashboard). The rows the DECISIONS.md import
    holds (origin file) become the DB's own (origin db): active and partly superseded entries unchanged, with
    their topics (1-3 each, D-284); superseded, done and expired ones are deleted with the full text in the audit
    log (D-158, D-286); the file's DR-NN entries and non-entry sections get one audit row each, so its whole
    content is in the DB; each merge becomes a proposed task-manager entry carrying the originals' owner
    words with their dates and listing them under `supersedes` (the originals stay in force until the owner
    confirms it, D-104, D-285). Meta decisions_source=db, decisions_seed_sha, decision_id_floor (the file's
    highest id) and decisions_seeded (ids and versions, a record). dry_run: the checks and the counts, nothing
    written. There is no undo (phase 4b Q5 retired the file; the preseed backup is the way back). Preconditions
    are in decisions.seed_plan; any failure writes nothing."""
    if ctx.via != SEED_ACTOR_VIA:
        raise Forbidden(f"decision.seed is for the CLI only (decisions.py seed), not {ctx.via}")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be true or false")
    if decisions.source_of(conn) == "db":
        raise decisions.SeedRefused("the decisions are seeded already (meta decisions_source = db)")
    plan = decisions.seed_plan(conn, os.path.abspath(store._text(path, "path", required=True)), topics,
                               merges if merges is not None else [], keep if keep is not None else [])
    report: dict[str, Any] = {"file": plan.file, "sha256": plan.sha, "counts": plan.counts(),
                              "delete": {i: plan.classes[i] for i in plan.delete}, "keep": plan.keep,
                              "proposals": [{"title": m.title, "supersedes": m.supersedes, "topics": m.topics}
                                            for m in plan.merges]}
    if dry_run:
        return Result(dict(report, dry_run=True), "seed", changed=False)
    native = conn.execute("SELECT COUNT(*) FROM decisions WHERE origin = 'db'").fetchone()[0]
    store.raise_decision_id_floor(conn, plan.floor)
    for did in plan.delete:
        row = store.delete_decision_entry(conn, did)
        store.add_audit(conn, ctx.actor, ctx.via, "decision.delete", "decision", did, _decision_view(row),
                        {"deleted": True, "reason": f"seeding: {plan.classes[did]}"}, session=ctx.actor_session)
    rows: dict[str, int] = {}
    for did in plan.survive:
        for t in plan.topics[did]:
            conn.execute("INSERT OR IGNORE INTO decision_topics(decision_id, topic) VALUES (?, ?)", (did, t))
        conn.execute("UPDATE decisions SET origin = 'db' WHERE id = ?", (did,))
        rows[did] = store._decision_refresh(conn, did)["version"]
    props: dict[str, int] = {}
    for m in plan.merges:
        did = store.next_decision_id(conn)
        stat = decisions.PROPOSED_STATUS
        day = decisions.now_text()
        sup = ", ".join(m.supersedes)
        src = f"seeding of the decision store (replaces {sup})"
        body = decisions.render_body(did, m.title, type="task-manager", date=day, status=stat, summary=m.summary,
                                     words=m.words, source=src, scope=m.scope, interpretation=m.interpretation,
                                     supersedes=sup)
        row = store.add_decision_entry(conn, {
            "id": did, "title": m.title, "type": "task-manager", "date": day, "status": stat, "state": "proposed",
            "author": "task-manager", "summary": m.summary, "words": m.words, "source": src, "scope": m.scope,
            "interpretation": m.interpretation, "body": body, "slug": _auto_slug(conn, m.title, None, did),
            "keywords": [], "topics": m.topics, "supersedes": sup}, ctx.actor)
        props[did] = row["version"]
        store.add_audit(conn, ctx.actor, ctx.via, "decision.add", "decision", did, None, _decision_view(row), session=ctx.actor_session)
    for b in plan.blocks:
        if not b.empty:
            store.add_audit(conn, ctx.actor, ctx.via, "decision.archive", "decision",
                            b.id if b.kind == "drift" else f"section: {b.id}"[:80],
                            {"kind": b.kind, "text": b.text},
                            {"archived": True, "reason": "seeding: not a decision entry; its text is kept here"}, session=ctx.actor_session)
    after_native = conn.execute("SELECT COUNT(*) FROM decisions WHERE origin = 'db'").fetchone()[0]
    left = conn.execute("SELECT COUNT(*) FROM decisions WHERE origin = 'file'").fetchone()[0]
    if left or after_native != native + len(plan.survive) + len(props) or len(plan.survive) + len(plan.delete) != len(plan.entries):
        raise RuntimeError(f"decision.seed: the counts do not add up ({left} file rows left, {after_native} native, "
                           f"{len(plan.survive)} kept + {len(plan.delete)} deleted of {len(plan.entries)}): "
                           "nothing was written")
    store.set_meta(conn, decisions.SOURCE_META, "db")
    store.set_meta(conn, decisions.SEED_SHA_META, plan.sha)
    store.set_meta(conn, decisions.SEEDED_META, json.dumps(
        {"at": store.now_iso(), "backup": backup, "sha256": plan.sha, "rows": rows, "proposals": props,
         "deleted": {i: plan.classes[i] for i in plan.delete}}, ensure_ascii=False))
    out = dict(report, dry_run=False, backup=backup, decision_id_floor=int(store.get_meta(conn, "decision_id_floor", 0)),
               proposal_ids=list(props))
    return Result(out, "seed", {"source": "file"}, {"source": "db", "sha256": plan.sha, "counts": report["counts"],
                                                    "backup": backup, "rows": len(rows), "proposals": list(props)})


# ---------------------------------------------------------------- dashboard browser sessions (phase 6a W5)
#
# docs/phase6a_plan.md §3.5, design §9.5 (D-162, D-179). dashboard/sessions.py holds the cookie and
# makes the ids; this is where a logged-in session row is written. Login, rotation (step-up, factor
# change), logout and revocation are audited actions (auth.session_*; the audit row names row ids,
# never a hash). The last_seen touch is the row's own record, with no audit row (as telemetry, §7.3;
# an interpretation gate 8a checks), at most once a minute per session (auth_session_touch). A login
# also ends the user's sessions past a lifetime ('idle' / 'expired'), at auth_max_sessions_per_user the
# oldest ones ('evicted'), and opportunistically prunes sessions past their end plus a short retention
# (finding 2 of the W5 review; SESSION_PRUNE_RETENTION, as IDEMPOTENCY_TTL is pruned on a write rather
# than from a periodic job). A pre-session (an anonymous browser before login) never reaches this
# table: finding 1 of the same review found that a row per cookieless GET /me let a flood hold write
# locks (D-235), so it is now a stateless, server-key-signed, expiring token (dashboard.sessions).

# the login factors dashboard.auth.factors knows (test_dashboard_sessions keeps the two equal; actions.py
# doesn't import the dashboard package, which the live processes never load)
AUTH_FACTORS = ("password", "totp", "recovery_code", "passkey_hw", "passkey_synced", "oidc")
SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
USER_AGENT_MAX = 200
TOUCH_EVERY = timedelta(minutes=1)
SESSION_PRUNE_RETENTION = timedelta(days=7)
KNOWN_ADDRESS_KEEP = timedelta(days=30)   # how long a full sign-in's address keeps its own failure counter


class AuthLifetimes:
    """The session settings in force (auth_*), read together. A saved value that fails its check is
    an error here, never the code default in its place (D-235): the session would otherwise live
    longer or shorter than the owner set."""
    def __init__(self, conn: sqlite3.Connection) -> None:
        def get(key: str) -> int:
            value, source = effective_setting(conn, key)
            if source.startswith("invalid"):
                raise ValueError(f"setting {key} is {source}: fix or reset it")
            return int(value)
        self.idle = timedelta(minutes=get("auth_idle_timeout_min"))
        self.absolute = timedelta(hours=get("auth_absolute_lifetime_h"))
        self.max_sessions = get("auth_max_sessions_per_user")
        self.reauth = timedelta(minutes=get("auth_reauth_window_min"))
        self.remember_device = timedelta(days=get("auth_remember_device_days"))


def auth_session_state(row: Mapping[str, Any], lifetimes: AuthLifetimes, now: datetime | None = None) -> str:
    """'live', 'ended' (ended_at set), 'idle' (no request within auth_idle_timeout_min; last_seen is
    written once a minute, so up to a minute early) or 'expired' (older than auth_absolute_lifetime_h,
    counted from the login)."""
    if row["ended_at"] is not None:
        return "ended"
    t = now or store._utcnow()
    if t - _when(row["created_at"]) > lifetimes.absolute:
        return "expired"
    if t - _when(row["last_seen_at"]) > lifetimes.idle:
        return "idle"
    return "live"


def _when(ts: str) -> datetime:
    dt = store.parse_iso(ts)
    if dt is None:
        raise ValueError("a session row without a time")
    return dt


def _sha256_hex(v: Any, what: str) -> str:
    if not isinstance(v, str) or not SHA256_RE.match(v):
        raise ValueError(f"{what} must be a sha256 hex digest")
    return v


def _user_id(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError(f"user_id must be a positive integer, got {v!r}")
    return v


def _factor_list(v: Any) -> list[str]:
    if not isinstance(v, list) or not v or len(set(v)) != len(v) or any(f not in AUTH_FACTORS for f in v):
        raise ValueError(f"factors must be a non-empty list of distinct names from {', '.join(AUTH_FACTORS)}")
    return list(v)


def _user_agent(v: Any) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError("user_agent must be a string")
    return v[:USER_AGENT_MAX]


def _acting_user(ctx: Ctx, user_id: int) -> None:
    """A session write about the actor's own session: the actor is that user."""
    if ctx.actor != f"user:{user_id}":
        raise Forbidden(f"only user:{user_id} acts on this session (actor {ctx.actor})")


def _same_password(conn: sqlite3.Connection, user_id: int, password_id: Any, version: Any) -> None:
    """A login step resting on a checked password refuses once that password changed, so a half-done login
    doesn't outlive it (phase 6a S6). Both None: the step rests on no password."""
    if password_id is None and version is None:
        return
    row = store.get_credential(conn, user_id, "password")
    if row is None or (row["id"], row["version"]) != (password_id, version):
        raise Conflict(f"the password of user {user_id} changed since it was checked")


def _same_passkey(conn: sqlite3.Connection, user_id: int, passkey_id: Any) -> None:
    """A login step resting on a checked synced passkey refuses once that passkey is gone or disabled, so a
    half-done login doesn't outlive it (as _same_password). None: the step rests on no passkey."""
    if passkey_id is None:
        return
    row = store.get_passkey(conn, store._position(passkey_id, "passkey id"))
    if row is None or row["user_id"] != user_id or row["disabled_at"] is not None or row["pending_until"] is not None:
        raise Conflict(f"the passkey of user {user_id} was removed or disabled since it was checked")


def _open_session(conn: sqlite3.Connection, id_sha256: Any) -> store.Row:
    row = store.get_auth_session(conn, _sha256_hex(id_sha256, "id_sha256"))
    if row is None:
        raise store.NotFound("no such session")
    if row["ended_at"] is not None:
        raise store.InvalidTransition(f"session {row['id']} has ended ({row['end_reason']})")
    return row


@action("auth.session_login", "auth_session",
        secret=("id_sha256", "csrf_sha256", "replaces", "address_key", "oidc_sid"))
def auth_session_login(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, id_sha256: Any, csrf_sha256: Any,
                       factors: Any, replaces: Any = None, user_agent: Any = None, password_id: Any = None,
                       password_version: Any = None, address_key: Any = None, passkey_id: Any = None,
                       oidc_sid: Any = None, oidc_fresh: Any = False) -> Result:
    """A completed login (the factor rule is the caller's, dashboard.auth.factors) of an active person: a new
    full session with a fresh id. `replaces`: the id hash of the session this browser had (its pre-session),
    ended 'rotated'. password_id / password_version: the password the login was checked against, refused
    (Conflict) when it changed since; passkey_id: likewise the synced passkey a second factor was asked for,
    refused once it is gone or disabled. The re-auth window (authenticated_at) starts only when `factors` are a
    complete login by themselves: one that a remembered device stood in for never counts as a step-up (D-179).
    address_key: dashboard.credentials.address_key of where it came from; a complete login makes it known for
    KNOWN_ADDRESS_KEEP. oidc_sid: the provider's session id of an OIDC login (for back-channel logout).
    oidc_fresh: the person proved themselves to the provider during this very sign-in; without it an OIDC login
    leaves the re-auth window closed (a provider that is still signed in answers without asking anyone).
    -> {session_id, ended: {row id: reason}}."""
    from dashboard.auth import factors as rule
    uid = _user_id(user_id)
    _acting_user(ctx, uid)
    _person(conn, uid)
    _same_password(conn, uid, password_id, password_version)
    _same_passkey(conn, uid, passkey_id)
    new_hash, csrf = _sha256_hex(id_sha256, "id_sha256"), _sha256_hex(csrf_sha256, "csrf_sha256")
    done, agent = _factor_list(factors), _user_agent(user_agent)
    if "oidc" not in done and sso_only(conn):         # in this transaction: a switch in between can't be missed
        raise SsoOnly("only single sign-on signs in here")
    place = None if address_key is None else _sha256_hex(address_key, "address_key")
    lifetimes = AuthLifetimes(conn)
    now = store._utcnow()
    store.prune_ended_sessions(conn, store.iso_ms(now - SESSION_PRUNE_RETENTION),
                               store.iso_ms(now - lifetimes.absolute - SESSION_PRUNE_RETENTION))
    ended: dict[str, str] = {}
    if replaces is not None:
        old = store.get_auth_session(conn, _sha256_hex(replaces, "replaces"))
        if old is not None and store.end_auth_session(conn, old["id"], "rotated"):
            ended[str(old["id"])] = "rotated"
    still_open = []
    for row in store.open_auth_sessions(conn, uid):
        state = auth_session_state(row, lifetimes)
        if state in ("idle", "expired"):
            store.end_auth_session(conn, row["id"], state)
            ended[str(row["id"])] = state
        else:
            still_open.append(row)
    for row in still_open[:max(0, len(still_open) + 1 - lifetimes.max_sessions)]:
        store.end_auth_session(conn, row["id"], "evicted")
        ended[str(row["id"])] = "evicted"
    if oidc_sid is not None and ("oidc" not in done or not isinstance(oidc_sid, str) or not 1 <= len(oidc_sid) <= 255):
        raise ValueError("oidc_sid is the provider session id of an oidc login")
    if not isinstance(oidc_fresh, bool):
        raise ValueError("oidc_fresh is true or false")
    complete = rule.is_complete(done)
    fresh = complete and ("oidc" not in done or oidc_fresh)
    sid = store.add_auth_session(conn, new_hash, uid, csrf, factors=done, user_agent=agent,
                                 authenticated_at=store.now_iso() if fresh else None, oidc_sid=oidc_sid)
    store.prune_known_addresses(conn, store.iso_ms(now - KNOWN_ADDRESS_KEEP))
    if complete and place is not None:
        store.put_known_address(conn, uid, place)
    return Result({"session_id": sid, "ended": ended}, sid, None,
                  {"user_id": uid, "factors": done, "ended": ended})


@action("auth.session_rotate", "auth_session",
        secret=("id_sha256", "new_id_sha256", "new_csrf_sha256", "oidc_sid"))
def auth_session_rotate(conn: sqlite3.Connection, ctx: Ctx, id_sha256: Any, new_id_sha256: Any,
                        new_csrf_sha256: Any, factors: Any = None, authenticated: Any = False,
                        oidc_sid: Any = None) -> Result:
    """A new id for a live full session (a step-up or a factor change, §3.5): the old row ends
    'rotated', the new one keeps the login time (the absolute lifetime goes on counting).
    `factors`: the session's factors from now on (default: unchanged); `authenticated`: this was a
    full authentication (a step-up), which restarts the re-auth window. The provider's sid stays, and so
    does the factor "oidc" of a session that began through the provider: proving it's them again with a
    password or passkey doesn't take the session out of the provider's logout (D-447).
    `oidc_sid`: the provider session a step-up there ended up in. It replaces that of a session begun through the
    provider (a later logout names the new one) and is ignored for one begun here, which stays the person's own.
    -> {session_id, factors}."""
    row = _open_session(conn, id_sha256)
    if row["kind"] != "full":
        raise store.InvalidTransition("a pre-session has no login to rotate")
    _acting_user(ctx, row["user_id"])
    if auth_session_state(row, AuthLifetimes(conn)) != "live":
        raise store.InvalidTransition(f"session {row['id']} is past its lifetime")
    if not isinstance(authenticated, bool):
        raise ValueError("authenticated must be true or false")
    done = row["factors"] if factors is None else _factor_list(factors)
    if "oidc" in row["factors"] and "oidc" not in done:
        done = [*done, "oidc"]
    if oidc_sid is not None and (not isinstance(oidc_sid, str) or not 1 <= len(oidc_sid) <= 255):
        raise ValueError("oidc_sid is the provider's session id")
    provider_sid = oidc_sid if oidc_sid is not None and "oidc" in row["factors"] else row["oidc_sid"]
    store.end_auth_session(conn, row["id"], "rotated")
    sid = store.add_auth_session(conn, _sha256_hex(new_id_sha256, "new_id_sha256"), row["user_id"],
                                 _sha256_hex(new_csrf_sha256, "new_csrf_sha256"), factors=done,
                                 user_agent=row["user_agent"], created_at=row["created_at"],
                                 authenticated_at=store.now_iso() if authenticated else row["authenticated_at"],
                                 oidc_sid=provider_sid)
    return Result({"session_id": sid, "factors": done}, sid, {"session_id": row["id"], "factors": row["factors"]},
                  {"session_id": sid, "factors": done, "step_up": authenticated})


@action("auth.session_logout", "auth_session", secret=("id_sha256",))
def auth_session_logout(conn: sqlite3.Connection, ctx: Ctx, id_sha256: Any) -> Result:
    """The user signs out of this session. -> {session_id}."""
    row = _open_session(conn, id_sha256)
    if row["kind"] != "full":
        raise store.InvalidTransition("a pre-session has no login to sign out of")
    _acting_user(ctx, row["user_id"])
    store.end_auth_session(conn, row["id"], "logout")
    return Result({"session_id": row["id"]}, row["id"], {"ended": None}, {"ended": "logout"})


@action("auth.session_revoke", "auth_session", secret=("keep",))
def auth_session_revoke(conn: sqlite3.Connection, ctx: Ctx, session_id: Any = None, user_id: Any = None,
                        keep: Any = None) -> Result:
    """End one session (F11) or every open session of a user (reset-auth, a removed user, the account page's
    "sign out everywhere else": `keep`, the sha256 of the caller's session id, is spared). Who may is
    5a's permission matrix (an owner, or the user for their own). -> {ended: [row ids]}."""
    _refuse_autonomous(conn, ctx, "auth.session_revoke")
    if (session_id is None) == (user_id is None):
        raise ValueError("give exactly one of session_id and user_id")
    if session_id is not None:
        if isinstance(session_id, bool) or not isinstance(session_id, int):
            raise ValueError("session_id must be an integer")
        if keep is not None:
            raise ValueError("keep goes with user_id, not session_id")
        row = store.get_auth_session_by_id(conn, session_id)
        if row is None or row["kind"] != "full":
            raise store.NotFound(f"no session {session_id}")
        rows = [row] if row["ended_at"] is None else []
        target: object = session_id
    else:
        uid = _user_id(user_id)
        spared = None if keep is None else _kept_session(conn, uid, keep)
        rows = [r for r in store.open_auth_sessions(conn, uid) if r["id"] != spared]
        target = f"user:{user_id}"
    ended = [r["id"] for r in rows if store.end_auth_session(conn, r["id"], "revoked")]
    return Result({"ended": ended}, target, {"open": ended}, {"open": []}, changed=bool(ended))


def auth_session_touch(conn: sqlite3.Connection, session_id: int) -> bool:
    """last_seen_at = now when it is a minute old or more (no audit row). -> whether it wrote."""
    if isinstance(session_id, bool) or not isinstance(session_id, int):
        raise ValueError("session_id must be an integer")

    def run() -> bool:
        with store.transaction(conn):
            return store.touch_auth_session(conn, session_id, store.iso_ms(store._utcnow() - TOUCH_EVERY))
    return store.retrying(run, conn)


# ---------------------------------------------------------------- the dashboard's local login (phase 6a S4)
#
# docs/phase6a_plan.md §3.2 (D-150, D-179). The tables are store.CREDENTIAL_SCHEMA; dashboard/auth/credentials.py
# hashes and seals, so what reaches these actions is already a PHC string, a sealed value or a hash. Those params
# are `secret` (redacted from the DB-error record) and are never in an audit row, a result or an error message.
# Changing or clearing a factor ends the user's other sessions (`keep`: the caller's own, by its id's sha256;
# none = all of them) and forgets every remembered device, in the same transaction. A machine user has no login
# and touches no factor; a machine owner may still create a person, end sessions and forget devices (D-198).
# "login" is the dashboard's login endpoint, before there is a user.

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")   # ASCII: the column's NOCASE folds only that
SEALED_RE = re.compile(r"^v1:[0-9a-f]{12}:[A-Za-z0-9_=-]{1,512}:[A-Za-z0-9_=-]{1,512}\Z")   # masterkey.seal
PHC_RE = re.compile(r"\$argon2id\$v=19\$(m=[0-9]{1,8},t=[0-9]{1,3},p=[0-9]{1,3})\$([A-Za-z0-9+/]{11,128})"
                    r"\$([A-Za-z0-9+/]{22,128})")
FAILURE_KEYS_MAX = 4
FAILURE_KEEP = timedelta(hours=24)        # dashboard.auth.ratelimit's longest window (a test keeps them equal)


class CodeUsed(store.InvalidTransition):
    """A one-time code (TOTP step, recovery code) already used, or its secret replaced since it was checked."""


def _refuse_machine(ctx: Ctx, what: str) -> None:
    if roles.parse_actor(ctx.actor).kind == "machine":
        raise Forbidden(f"{what}: not with a machine token; run it in a plain terminal on the AFClaude host")


def _person(conn: sqlite3.Connection, user_id: Any, active: bool = True) -> store.Row:
    return _user(conn, _user_id(user_id), kind="person", active=active)


def _phc(v: Any) -> tuple[str, tuple[str, int, int]]:
    """An Argon2id PHC string (dashboard.auth.passwords writes and checks it; this only keeps a plaintext
    password out of the table, without needing cryptography here). -> (it, its parameters and sizes)."""
    m = PHC_RE.fullmatch(v) if isinstance(v, str) else None
    if m is None:
        raise ValueError("phc must be an Argon2id PHC string")
    return str(v), (m[1], len(m[2]), len(m[3]))


def _sealed(v: Any, what: str) -> str:
    """A value masterkey.seal made: a plaintext secret is never stored."""
    if not isinstance(v, str) or not SEALED_RE.match(v):
        raise ValueError(f"{what} must be a sealed value")
    return v


def _step(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ValueError("step must be a TOTP time step")
    return v


def _kept_session(conn: sqlite3.Connection, user_id: int, keep: Any) -> int:
    """The row id of the session `keep` names, which must be an open one of this user."""
    row = store.get_auth_session(conn, _sha256_hex(keep, "keep"))
    if row is None or row["user_id"] != user_id or row["kind"] != "full" or row["ended_at"] is not None:
        raise store.InvalidTransition("keep is not an open session of this user")
    return int(row["id"])


def _end_logins(conn: sqlite3.Connection, user_id: int, keep: Any) -> tuple[list[int], list[int]]:
    """End the user's sessions but `keep`, forget their devices. -> (session ids ended, device ids forgotten)."""
    spared = None if keep is None else _kept_session(conn, user_id, keep)
    ended = [r["id"] for r in store.open_auth_sessions(conn, user_id)
             if r["id"] != spared and store.end_auth_session(conn, r["id"], "revoked")]
    return ended, store.revoke_remembered_devices(conn, user_id)


def _end_all_logins(conn: sqlite3.Connection) -> dict[str, int]:
    """A restore: end everybody's sessions and remembered devices, and close every open one-time code (setup,
    reset, machine registration), since the copy may hold as open one that was used after it was made.
    -> how many of each."""
    now = (store.now_iso(),)
    store.delete_oidc_flows(conn)

    def close(sql: str) -> int:
        return conn.execute(sql, now).rowcount
    return {"ended_sessions": close("UPDATE auth_sessions SET ended_at=?, end_reason='revoked' WHERE ended_at IS NULL"),
            "forgotten_devices": close("UPDATE remembered_devices SET revoked_at=? WHERE revoked_at IS NULL"),
            "closed_setup_codes": close("UPDATE setup_codes SET used_at=? WHERE used_at IS NULL"),
            "closed_registrations": close("UPDATE machine_registrations SET used_at=? WHERE used_at IS NULL"),
            "closed_challenges": close("UPDATE auth_challenges SET used_at=? WHERE used_at IS NULL")}


def _set_factor(conn: sqlite3.Connection, user_id: int, kind: str, secret: str, keep: Any, version: Any,
                last_step: int | None = None) -> Result:
    """Replace one secret. version: the one the caller checked against (0 = none yet), refused when changed."""
    row = store.get_credential(conn, user_id, kind)
    have = int(row["version"]) if row else 0
    # not _check_version(row, ...): its Conflict would carry the row, secret and all
    _check_version({"version": have}, version, f"the {kind.replace('_', ' ')} of user {user_id}")
    new = store.put_credential(conn, user_id, kind, secret, last_step)
    ended, forgotten = _end_logins(conn, user_id, keep)
    out = {"user_id": user_id, "version": new, "ended_sessions": ended, "forgotten_devices": forgotten}
    return Result(out, user_id, {"factor": kind, "version": have},
                  {"factor": kind, "version": new, "ended_sessions": ended, "forgotten_devices": forgotten},
                  changed=True)                        # "version" is noise to the audit diff: a new secret is a change


@action("user.create_person", "user", secret=("webauthn_handle",))
def user_create_person(conn: sqlite3.Connection, ctx: Ctx, label: Any, username: Any,
                       display_tz: Any = None, webauthn_handle: Any = None) -> Result:
    """A person user with their login name. No factor and no grant yet: they can't log in and have no access
    until auth.set_password / set_totp / passkey.register and grant.set. webauthn_handle (hex, the setup page
    only): the one its passkey registration was begun with. -> {user_id, username}."""
    _refuse_autonomous(conn, ctx, "user.create_person")
    name = _label(label)
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        raise ValueError("a username is 1-64 ASCII letters, digits, dots, dashes or underscores, "
                         "starting with a letter or digit")
    tz = None if display_tz is None else _tz(display_tz)
    handle = None
    if webauthn_handle is not None:
        if ctx.actor != "setup":
            raise Forbidden("only the setup page names a new user's WebAuthn handle")
        handle = _hex_bytes(webauthn_handle, "webauthn_handle", store.WEBAUTHN_HANDLE_BYTES,
                            store.WEBAUTHN_HANDLE_BYTES)
    if store.find_person_login(conn, username) is not None:
        raise Conflict("that username is taken")
    user = store.add_user(conn, "person", name, ctx.actor, handle)
    store.add_person_login(conn, user["id"], username, tz)
    return Result({"user_id": user["id"], "username": username}, user["id"], None,
                  {"label": name, "username": username, "display_tz": tz})


@action("user.set_display_tz", "user")
def user_set_display_tz(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, tz: Any) -> Result:
    _refuse_autonomous(conn, ctx, "user.set_display_tz")
    user = _person(conn, user_id)
    login = store.get_person_login(conn, user["id"])
    if login is None:
        raise store.NotFound(f"user {user['id']} has no login")
    zone = _tz(tz)
    store.set_display_tz(conn, user["id"], zone)
    return Result({"user_id": user["id"], "display_tz": zone}, user["id"], {"display_tz": login["display_tz"]},
                  {"display_tz": zone})


@action("auth.set_password", "user", secret=("phc", "keep"))
def auth_set_password(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, phc: Any, keep: Any = None,
                      version: Any = None) -> Result:
    """-> {user_id, version, ended_sessions, forgotten_devices}."""
    _refuse_autonomous(conn, ctx, "auth.set_password")
    return _set_factor(conn, _person(conn, user_id)["id"], "password", _phc(phc)[0], keep, version)


@action("auth.rehash_password", "user", secret=("phc",))
def auth_rehash_password(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, phc: Any, credential_id: Any,
                         version: Any) -> Result:
    """The same password under today's Argon2id parameters (at login, after it was checked): no session ends.
    Only a hash with other parameters than the stored one replaces it. -> {user_id, version}."""
    _refuse_autonomous(conn, ctx, "auth.rehash_password")
    uid = _person(conn, user_id)["id"]
    new_phc, shape = _phc(phc)
    row = store.get_credential(conn, uid, "password")
    if row is None or (row["id"], row["version"]) != (credential_id, version):
        raise Conflict(f"the password of user {uid} changed since it was checked")
    if _phc(row["secret"])[1] == shape:
        raise store.InvalidTransition("a rehash only replaces outdated parameters")
    new = store.put_credential(conn, uid, "password", new_phc)
    return Result({"user_id": uid, "version": new}, uid, {"factor": "password"}, {"factor": "password"},
                  changed=True)


@action("auth.set_totp", "user", secret=("sealed", "keep"))
def auth_set_totp(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, sealed: Any, step: Any,
                  keep: Any = None, version: Any = None) -> Result:
    """A new TOTP seed (sealed). step: the time step of the code that confirmed it, which so counts as used.
    -> {user_id, version, ended_sessions, forgotten_devices}."""
    _refuse_autonomous(conn, ctx, "auth.set_totp")
    return _set_factor(conn, _person(conn, user_id)["id"], "totp", _sealed(sealed, "sealed"), keep, version,
                       _step(step))


@action("auth.use_totp_step", "user")
def auth_use_totp_step(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, step: Any, credential_id: Any,
                       version: Any) -> Result:
    """Take a verified code's time step as used (compare and set: a code works once). CodeUsed when it, or a
    later one, was taken first, or the seed was replaced. -> {user_id}."""
    _refuse_autonomous(conn, ctx, "auth.use_totp_step")
    uid, s = _person(conn, user_id)["id"], _step(step)
    row = store.get_credential(conn, uid, "totp")
    if row is None:
        raise store.NotFound(f"user {uid} has no authenticator")
    if not store.advance_totp_step(conn, uid, credential_id, version, s):
        raise CodeUsed("that code was used already")
    return Result({"user_id": uid}, uid, {"totp_step": row["last_step"]}, {"totp_step": s})


@action("auth.set_recovery_codes", "user", secret=("sealed_pepper", "hashes", "keep"))
def auth_set_recovery_codes(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, sealed_pepper: Any, hashes: Any,
                            keep: Any = None, version: Any = None) -> Result:
    """A new set of recovery codes (their hashes under the sealed pepper); every old code stops working.
    -> {user_id, version, codes, ended_sessions, forgotten_devices}."""
    from dashboard.auth import recovery
    _refuse_autonomous(conn, ctx, "auth.set_recovery_codes")
    uid = _person(conn, user_id)["id"]
    if not isinstance(hashes, (list, tuple)) or len(hashes) != recovery.COUNT:
        raise ValueError(f"hashes must be a list of {recovery.COUNT} recovery code hashes")
    checked = [_sha256_hex(h, "a recovery code hash") for h in hashes]
    if len(set(checked)) != len(checked):
        raise ValueError("the recovery code hashes must differ")
    res = _set_factor(conn, uid, "recovery_pepper", _sealed(sealed_pepper, "sealed_pepper"), keep, version)
    store.put_recovery_codes(conn, uid, checked)
    res.result["codes"] = len(checked)
    return res


@action("auth.use_recovery_code", "user")
def auth_use_recovery_code(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, code_id: Any) -> Result:
    """Spend the code in row `code_id` (compare and set: it works once). -> {user_id, remaining}."""
    _refuse_autonomous(conn, ctx, "auth.use_recovery_code")
    uid = _person(conn, user_id)["id"]
    if isinstance(code_id, bool) or not isinstance(code_id, int):
        raise ValueError("code_id must be an integer")
    if not store.spend_recovery_code(conn, uid, code_id):
        raise CodeUsed("that code was used already")
    left = store.unused_recovery_codes(conn, uid)
    return Result({"user_id": uid, "remaining": left}, uid, {"unused_codes": left + 1}, {"unused_codes": left})


@action("auth.remember_device", "user", secret=("token_sha256",))
def auth_remember_device(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, token_sha256: Any,
                         user_agent: Any = None, password_id: Any = None, password_version: Any = None,
                         passkey_id: Any = None) -> Result:
    """This browser skips the second factor for auth_remember_device_days (D-179), never a step-up.
    password_id / password_version / passkey_id as for auth.session_login.
    -> {user_id, device_id, expires_at}."""
    _refuse_autonomous(conn, ctx, "auth.remember_device")
    uid = _person(conn, user_id)["id"]
    _same_password(conn, uid, password_id, password_version)
    _same_passkey(conn, uid, passkey_id)
    token = _sha256_hex(token_sha256, "token_sha256")
    if user_agent is not None and not isinstance(user_agent, str):
        raise ValueError("user_agent must be text")
    agent = None if user_agent is None else user_agent[:USER_AGENT_MAX]
    expires = store.iso_ms(store._utcnow() + AuthLifetimes(conn).remember_device)
    store.prune_remembered_devices(conn, store.iso_ms(store._utcnow() - SESSION_PRUNE_RETENTION))
    did = store.add_remembered_device(conn, uid, token, expires, agent)
    out = {"user_id": uid, "device_id": did, "expires_at": expires}
    return Result(out, uid, None, {"device_id": did, "expires_at": expires})


@action("auth.forget_devices", "user")
def auth_forget_devices(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, device_id: Any = None) -> Result:
    """Forget one remembered device of a user, or all. -> {user_id, forgotten: [ids]}."""
    _refuse_autonomous(conn, ctx, "auth.forget_devices")
    uid = _person(conn, user_id, active=False)["id"]
    if device_id is not None and (isinstance(device_id, bool) or not isinstance(device_id, int)):
        raise ValueError("device_id must be an integer")
    ids = store.revoke_remembered_devices(conn, uid, device_id)
    return Result({"user_id": uid, "forgotten": ids}, uid, {"remembered": ids}, {"remembered": []},
                  changed=bool(ids))


@action("auth.clear_factors", "user")
def auth_clear_factors(conn: sqlite3.Connection, ctx: Ctx, user_id: Any) -> Result:
    """Remove a person's password, authenticator, recovery codes and provider links, end all their sessions, forget
    their devices and known addresses, close their open reset links, and delete their passkeys and open challenges
    (`admin reset-auth`, on the host). A revoked person keeps the provider links: without them the same account at the provider would come back
    as a new person, with its groups' roles.
    -> {user_id, factors, passkeys, ended_sessions, forgotten_devices}."""
    _refuse_autonomous(conn, ctx, "auth.clear_factors")
    return _clear_factors(conn, _person(conn, user_id, active=False)["id"])


@action("auth.reset_user", "user")
def auth_reset_user(conn: sqlite3.Connection, ctx: Ctx, user_id: Any) -> Result:
    """An owner takes away another person's sign-in (phase 6b §3.9): what auth.clear_factors removes; their grants
    stay. Only an owner signed in on the dashboard: never a Claude chat, a machine user or a command (D-439; on
    the host there is `admin reset-auth`), and not for the owner's own account.
    -> {user_id, factors, passkeys, ended_sessions, forgotten_devices, alerts}."""
    caller = roles.parse_actor(ctx.actor)
    if ctx.via != "dashboard" or caller.kind != "user" or caller.user_id is None:
        raise Forbidden("auth.reset_user: only an owner signed in on the dashboard; on the server itself it is "
                        "`afclaude admin reset-auth`")
    _refuse_autonomous(conn, ctx, "auth.reset_user")
    uid = _person(conn, user_id, active=False)["id"]
    if uid == caller.user_id:
        raise Forbidden("auth.reset_user: not for your own account")
    before_sso = _sso_owners(conn)
    result = _clear_factors(conn, uid)
    _guard_sso_owner(conn, before_sso)
    alerts = []
    if result.changed:
        login = store.get_person_login(conn, uid)
        name = login["username"] if login else _user(conn, uid)["label"]
        body = (f"The sign-in of the account {name} on the dashboard was reset by {_user(conn, caller.user_id)['label']}: "
                "its password, passkeys and other sign-in methods are gone and it is signed out. If you didn't expect "
                "that, someone else may be using an owner's account.")
        if sso_only(conn):
            body += " Its link to the sign-in provider stays while only single sign-on signs in."
        alerts = [{"subject": "A sign-in to the dashboard was reset", "body": body}]
    result.result = {**result.result, "alerts": alerts}
    return result


def _clear_factors(conn: sqlite3.Connection, uid: int) -> Result:
    """auth.clear_factors' and auth.reset_user's removal."""
    user = _person(conn, uid, active=False)
    kinds = store.delete_credentials(conn, uid)
    passkeys = store.delete_user_passkeys(conn, uid)
    challenges = store.delete_user_challenges(conn, uid)
    links = store.supersede_open_setup_codes(conn, "reset", uid)      # an earlier one would still open the account
    # while only the provider signs in, the link is the account's one way back: it stays
    keep = str(get_setting(conn, "auth_oidc_issuer")) if sso_only(conn) else None
    if user["revoked_at"] is None and store.delete_identities(conn, uid, keep_issuer=keep):
        kinds = sorted(kinds + ["oidc"])
    ended, forgotten = _end_logins(conn, uid, None)
    places = store.delete_known_addresses(conn, uid)
    out = {"user_id": uid, "factors": kinds, "passkeys": passkeys, "ended_sessions": ended,
           "forgotten_devices": forgotten}
    return Result(out, uid, {"factors": kinds, "passkeys": passkeys},
                  {"factors": [], "passkeys": 0, "ended_sessions": ended, "forgotten_devices": forgotten},
                  changed=bool(kinds or passkeys or challenges or links or ended or forgotten or places))


# ---------------------------------------------------------------- passkeys (phase 6b P2)
#
# docs/phase6b_plan.md §3.2, §3.3, §3.5; D-159, D-293. The ceremonies and checks are dashboard.auth.passkeys
# and dashboard.auth.mds (pure); dashboard/passkey_store.py calls these actions for them. A person changes only
# their own passkeys (or the setup page while it spends a link); machine users and agents reach none of it.

CHALLENGE_TTL = timedelta(minutes=5)
CHALLENGE_KEEP = timedelta(days=1)             # past its expiry, a challenge row is deleted
CHALLENGE_MAX = 20000                          # rows kept at most, the newest: a begin needs no sign-in
CHALLENGE_PURPOSES = ("register", "login", "factor", "stepup", "setup")
USER_VERIFICATION = ("required", "preferred", "discouraged")
PASSKEY_PENDING = timedelta(minutes=10)        # a synced passkey waits this long for the confirmation
PASSKEY_KINDS = ("hardware", "synced")
PASSKEYS_MAX = 20                       # per person, the disabled and the waiting ones counted too


class PasskeyLimit(Conflict):
    """The person has PASSKEYS_MAX passkeys already."""


class LastWayIn(Conflict):
    """The removal would leave the person without any way to sign in."""


def ways_in(conn: sqlite3.Connection, user_id: int) -> list[str]:
    """How this person can complete a sign-in now (dashboard.auth.factors' rule, from what the login page can
    start with; with auth_sign_in_ways "sso" only "oidc" counts): "passkey_hw"; "oidc", while the provider they are linked to is on; "password", with an
    authenticator or a passkey as the second step; "passkey_synced", with an authenticator. Recovery codes are a
    one-time backup, not a way in."""
    usable = store.list_passkeys(conn, user_id, usable=True)
    totp = store.get_credential(conn, user_id, "totp") is not None
    ways = []
    if any(r["kind"] == "hardware" for r in usable):
        ways.append("passkey_hw")
    if (get_setting(conn, "auth_oidc_enabled")
            and store.has_identity(conn, user_id, get_setting(conn, "auth_oidc_issuer"))):
        ways.append("oidc")
    if store.get_credential(conn, user_id, "password") is not None and (totp or usable):
        ways.append("password")
    if totp and any(r["kind"] == "synced" for r in usable):
        ways.append("passkey_synced")
    return [w for w in ways if w == "oidc"] if sso_only(conn) else ways


# ---- single sign-on only (D-622): who may switch it on, and what must stay true while it is on ----

SIGN_IN_WAYS_KEY = "auth_sign_in_ways"
# What a sign-in through the provider proves, beside the client secret: while only single sign-on signs in, a change
# of one of these would be untried, so it allows every way again (auth.oidc_configure), and the lock wants a session
# begun after their last change (_require_sso_proof).
OIDC_PROOF_KEYS = ("auth_oidc_enabled", "auth_oidc_issuer", "auth_oidc_client_id", "auth_oidc_scopes",
                   "auth_oidc_groups_claim")


class SsoOnly(Conflict):
    """A sign-in that did not go through the provider, while only that is allowed."""


class SsoNotProven(ValueError):
    """"Single sign-on only" can't be switched on by this request (nothing was saved)."""


def sso_only(conn: sqlite3.Connection) -> bool:
    """Whether only the provider signs people in. A saved value that isn't one of the two counts as only the
    provider: when in doubt it refuses (the server's command still switches it off)."""
    value, source = effective_setting(conn, SIGN_IN_WAYS_KEY)
    return bool(source.startswith("invalid") or value != "all")


def _sso_owners(conn: sqlite3.Connection) -> frozenset[int]:
    """While only the provider signs in: the manual person owners (D-183) linked to it. Else empty."""
    if not sso_only(conn):
        return frozenset()
    issuer = get_setting(conn, "auth_oidc_issuer")
    return frozenset(u for u in _owner_state(conn) if store.has_identity(conn, u, issuer))


def _guard_sso_owner(conn: sqlite3.Connection, before: frozenset[int]) -> None:
    """Call after the change, inside the transaction (before: _sso_owners ahead of it)."""
    if before and not _sso_owners(conn):
        raise LastWayIn("only single sign-on signs in, and this would leave no owner of your own (not from a "
                        "provider group) who can: switch single sign-on only off first")


def _require_sso_proof(conn: sqlite3.Connection, user_id: int, session_sha256: Any) -> None:
    """The lock of "single sign-on only": `user_id` is an owner whose session of this request began at the provider
    as it is set up now, and an owner of their own (D-183) is linked to it. SsoNotProven else."""
    if not get_setting(conn, "auth_oidc_enabled"):
        raise SsoNotProven("switch the sign-in provider on first")
    issuer = get_setting(conn, "auth_oidc_issuer")
    if not any(g["scope"] == "owner" for g in store.list_grants(conn, user_id)):
        raise SsoNotProven("only an owner can do this")
    row = None if session_sha256 is None else store.get_auth_session(
        conn, _sha256_hex(session_sha256, "session_sha256"))
    if (row is None or row["user_id"] != user_id or "oidc" not in row["factors"]
            or auth_session_state(row, AuthLifetimes(conn)) != "live" or not store.has_identity(conn, user_id, issuer)):
        raise SsoNotProven("sign out and sign in through the sign-in provider first: that shows it works")
    changed = [r["updated_at"] for k in (*OIDC_PROOF_KEYS, "auth_oidc_group_map")
               if (r := store.get_setting_row(conn, k)) is not None]
    secret_at = store.oidc_client_secret_saved_at(conn)
    if any(row["created_at"] < at for at in [*changed, *([secret_at] if secret_at else [])]):
        raise SsoNotProven("the provider's settings changed since you signed in: sign out and sign in through it again")
    if not any(store.has_identity(conn, u, issuer) for u in _owner_state(conn)):
        raise SsoNotProven("first give the owner role on the People page to an account that signs in through the "
                           "provider: a role from a provider group can end with the group")


def sso_only_status(conn: sqlite3.Connection, user_id: int, session_sha256: str) -> tuple[str | None, int]:
    """For the settings page. -> (why this session can't switch "single sign-on only" on, or None;
    how many accounts have a way in now but none through the provider)."""
    blocked = None
    try:
        _require_sso_proof(conn, user_id, session_sha256)
    except SsoNotProven as e:
        blocked = str(e)
    issuer = get_setting(conn, "auth_oidc_issuer")
    lost = sum(1 for u in store.list_users(conn, "person") if u["revoked_at"] is None and ways_in(conn, u["id"])
               and not store.has_identity(conn, u["id"], issuer))
    return blocked, lost


def _keeps_a_way_in(conn: sqlite3.Connection, user_id: int, before: list[str]) -> None:
    """After a removal a person makes of their own factor (a passkey; the provider link once there is an unlink),
    inside its transaction, so two removals at once can't both pass. before: ways_in() ahead of it."""
    if before and not ways_in(conn, user_id):
        raise LastWayIn("this is the last way to sign in to the account: add another one first")


def _people_with_a_way_in(conn: sqlite3.Connection) -> tuple[dict[int, str], bool]:
    """The people who can sign in now, and whether an owner is among them. -> ({user id: label}, that)."""
    people = {int(u["id"]): str(u["label"]) for u in store.list_users(conn, "person")
              if u["revoked_at"] is None and ways_in(conn, u["id"])}
    return people, any(g["scope"] == "owner" and g["user_id"] in people for g in store.list_grants(conn))


CREDENTIAL_ID_MIN = 16                          # bytes (WebAuthn §13.2): it can't be guessed


def _hex_bytes(v: Any, what: str, lo: int, hi: int) -> bytes:
    if not isinstance(v, str) or not lo * 2 <= len(v) <= hi * 2 or not re.fullmatch(r"(?:[0-9a-f]{2})+", v):
        raise ValueError(f"{what} must be {lo}-{hi} bytes in lower-case hex")
    return bytes.fromhex(v)


def _count(v: Any, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < 2 ** 63:
        raise ValueError(f"{what} must be a non-negative integer")
    return v


def _bool_of(v: Any, what: str) -> bool:
    if not isinstance(v, bool):
        raise ValueError(f"{what} must be true or false")
    return v


def _printable(v: Any, what: str, limit: int = 200) -> str:
    if not isinstance(v, str) or not v or len(v) > limit or any(ord(c) < 32 for c in v):
        raise ValueError(f"{what} must be 1-{limit} printable characters")
    return v


def _instant(v: Any, what: str) -> str:
    """An ISO time as the passkey tables keep it (iso_ms, so strings compare in time order)."""
    at = store.parse_iso(_printable(v, what, 40))
    if at is None or at.tzinfo is None:
        raise ValueError(f"{what} must be an ISO time with its offset")
    return store.iso_ms(at)


@action("auth.mds_store", "mds_list", secret=("payload",))
def auth_mds_store(conn: sqlite3.Connection, ctx: Ctx, serial: Any, fetched_at: Any, next_update: Any = None,
                   sha256: Any = None, payload: Any = None, entry_count: Any = None) -> Result:
    """Keep a fetched and verified FIDO metadata list (dashboard.auth.mds.refresh's result): a newer serial with
    its payload replaces the stored one; the stored serial again (no payload) only moves checked_at; a lower one
    is a rollback and refused. A forged list would let a software key pass as hardware, so no autonomous
    session writes it. A stored list ends a held fetch (auth.mds_retry). -> {outcome, serial}."""
    _refuse_autonomous(conn, ctx, "auth.mds_store")
    serial = _count(serial, "serial")
    at = _instant(fetched_at, "fetched_at")
    stored = store.mds_state(conn)
    before = None if stored is None else {"serial": stored["serial"], "checked_at": stored["checked_at"]}
    if stored is not None and serial < stored["serial"]:
        raise Conflict(f"the metadata list is older (serial {serial}) than the stored one ({stored['serial']})")
    if payload is None:
        if stored is None or serial != stored["serial"]:
            raise Conflict(f"serial {serial} is not stored, so its payload is needed")
        store.touch_mds_list(conn, serial, at)
        outcome = "unchanged"
    else:
        if stored is not None and serial == stored["serial"]:
            raise Conflict(f"serial {serial} is stored already")
        try:
            blob = base64.b64decode(payload, validate=True)
            day = date.fromisoformat(next_update)
        except (TypeError, ValueError) as e:
            raise ValueError(f"payload must be base64 and next_update a date: {e}") from e
        if not blob:
            raise ValueError("payload is empty")
        store.put_mds_list(conn, serial, day.isoformat(), at, _sha256_hex(sha256, "sha256"), blob,
                           _count(entry_count, "entry_count"))
        outcome = "new"
    if store.mds_retry(conn) is not None:
        store.set_mds_retry(conn, None)
    return Result({"outcome": outcome, "serial": serial}, serial, before, {"serial": serial, "checked_at": at})


@action("auth.mds_retry", "mds_list")
def auth_mds_retry(conn: sqlite3.Connection, ctx: Ctx, failures: Any, since: Any = None, next_try: Any = None,
                   error: Any = None) -> Result:
    """Keep the metadata list's held fetch (D-367): `failures` transient ones in a row since `since`, the next
    try at `next_try`. failures 0 ends it (the cap's alert, or a failure that alerted at once). No autonomous
    session: a next_try far ahead would stop the checks. -> {failures}."""
    _refuse_autonomous(conn, ctx, "auth.mds_retry")
    failures = _count(failures, "failures")
    retry = None if failures == 0 else {"failures": failures, "since": _instant(since, "since"),
                                        "next_try": _instant(next_try, "next_try"),
                                        "error": _printable(error, "error", 300)}
    before = store.mds_retry(conn)
    store.set_mds_retry(conn, retry)
    return Result({"failures": failures}, "mds_list", before, retry)


def _challenge_actor(ctx: Ctx, purpose: Any, user_id: Any) -> tuple[str, int | None]:
    """Who may begin or finish a ceremony of this purpose: a passkey login is the login page's, before any user
    is known; the setup page's carries the user of a reset link, or none; the others are the signed-in (or
    half signed-in) person's own."""
    purpose = store._enum(purpose, CHALLENGE_PURPOSES, "purpose")
    uid = None if user_id is None else _user_id(user_id)
    if purpose in ("login", "setup"):
        if ctx.actor != purpose:
            raise Forbidden(f"a {purpose} challenge is the {purpose} page's (actor {ctx.actor})")
        if purpose == "login" and uid is not None:
            raise ValueError("a login challenge names no user")
        return purpose, uid
    if uid is None:
        raise ValueError(f"a {purpose} challenge needs its user_id")
    _acting_user(ctx, uid)
    return purpose, uid


def _page_audit_due(conn: sqlite3.Connection, ctx: Ctx, key: str) -> bool | None:
    """The public pages' challenge rows: one audit row per REFUSAL_AUDIT_EVERY, as auth.record_failure's (the
    audit log is never pruned, and anyone can start a ceremony). None for a person's own: every one."""
    if ctx.actor not in ("login", "setup"):
        return None
    since = store.iso_ms(store._utcnow() - REFUSAL_AUDIT_EVERY)
    return not store.refusal_audited_since(conn, key, since, actor=ctx.actor)


@action("auth.challenge_begin", "auth_challenge", secret=("session_sha256", "challenge"))
def auth_challenge_begin(conn: sqlite3.Connection, ctx: Ctx, session_sha256: Any, purpose: Any, challenge: Any,
                         uv: Any, user_id: Any = None) -> Result:
    """Keep a ceremony's challenge for one (pre-)session and purpose, replacing the open one, for CHALLENGE_TTL.
    -> {id, expires_at}."""
    _refuse_autonomous(conn, ctx, "auth.challenge_begin")
    purpose, uid = _challenge_actor(ctx, purpose, user_id)
    if uid is not None:
        _person(conn, uid)
    session = _sha256_hex(session_sha256, "session_sha256")
    raw = _hex_bytes(challenge, "challenge", 16, 64)
    uv = store._enum(uv, USER_VERIFICATION, "uv")
    now = store._utcnow()
    store.prune_challenges(conn, store.iso_ms(now - CHALLENGE_KEEP), CHALLENGE_MAX - 1)
    key = "auth-challenge-begin"
    due = _page_audit_due(conn, ctx, key)
    expires = store.iso_ms(now + CHALLENGE_TTL)
    cid = store.put_challenge(conn, session, purpose, uid, raw, uv, store.iso_ms(now), expires)
    return Result({"id": cid, "expires_at": expires}, cid, None, {"key": key, "purpose": purpose, "user_id": uid},
                  changed=due)


@action("auth.challenge_claim", "auth_challenge", secret=("session_sha256",))
def auth_challenge_claim(conn: sqlite3.Connection, ctx: Ctx, session_sha256: Any, purpose: Any,
                         user_id: Any = None) -> Result:
    """Use up the open challenge of this session, purpose and user, before the answer to it is checked: a
    replay, a second tab, another session or purpose and an expired one are refused.
    -> {challenge (hex), uv, user_id}."""
    _refuse_autonomous(conn, ctx, "auth.challenge_claim")
    purpose, uid = _challenge_actor(ctx, purpose, user_id)
    key = "auth-challenge-claim"
    due = _page_audit_due(conn, ctx, key)
    row = store.claim_challenge(conn, _sha256_hex(session_sha256, "session_sha256"), purpose, uid,
                                store.iso_ms(store._utcnow()))
    if row is None:
        raise Conflict("no open challenge for this session: it was used, replaced or has expired")
    out = {"challenge": bytes(row["challenge"]).hex(), "uv": row["uv"], "user_id": row["user_id"]}
    return Result(out, row["id"], None, {"key": key, "purpose": purpose, "user_id": uid}, changed=due)


def _passkey_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """A passkey for results and the audit log (no key material)."""
    return {k: row[k] for k in ("id", "user_id", "kind", "label", "aaguid", "reason", "pending_until",
                                "disabled_at", "disabled_why")}


def _own_passkey(conn: sqlite3.Connection, ctx: Ctx, what: str, user_id: Any, passkey_id: Any,
                 pages: tuple[str, ...] = ()) -> tuple[int, store.Row]:
    """The person's passkey, asked for by themselves (or one of `pages`). -> (user id, row)."""
    _refuse_autonomous(conn, ctx, what)
    uid = _person(conn, user_id)["id"]
    if ctx.actor not in pages:
        _acting_user(ctx, uid)
    store.prune_pending_passkeys(conn)
    row = store.get_passkey(conn, store._position(passkey_id, "passkey id"))
    if row is None or row["user_id"] != uid:
        raise store.NotFound(f"user {uid} has no passkey {passkey_id}")
    return uid, row


def _passkey_result(conn: sqlite3.Connection, uid: int, pid: int, what: str, before: Mapping[str, Any] | None, *,
                    keep: Any = None, factor: bool = True) -> Result:
    """After a passkey was added, confirmed, removed or disabled: end the person's sessions but `keep` as any
    factor change does (factor False: a pending passkey, which signs nobody in, came or went), forget their
    remembered devices and alert the owner (deliver_alerts)."""
    if factor:
        ended, forgotten = _end_logins(conn, uid, keep)
        effect = "the account was signed out everywhere" + ("" if keep is None else " else")
    else:
        ended, forgotten = [], store.revoke_remembered_devices(conn, uid)
        effect = "the account's remembered browsers were forgotten"
    login = store.get_person_login(conn, uid)
    name = login["username"] if login else _user(conn, uid)["label"]
    body = (f"{what} of the account {name} on the dashboard, and {effect}. If its owner didn't do that, someone "
            "else is in the account: reset its sign-in from a terminal on the server.")
    row = store.get_passkey(conn, pid)
    view = None if row is None else _passkey_view(row)
    logins = {"ended_sessions": ended, "forgotten_devices": forgotten}
    return Result({"passkey": view, **logins,
                   "alerts": [{"subject": "The sign-in to the dashboard was changed", "body": body}]}, pid, before,
                  {**(view or {"removed": pid}), **logins}, changed=True)


def _free_passkey_name(conn: sqlite3.Connection, uid: int, base: str) -> str:
    """The name of a passkey nobody named: numbered from the second on, so that two of a kind can be told apart."""
    taken = {row["label"] for row in store.list_passkeys(conn, uid)}
    name, number = base[:LABEL_MAX], 1
    while name in taken:
        number += 1
        name = f"{base[:LABEL_MAX - 1 - len(str(number))]} {number}"
    return name


@action("passkey.register", "passkey", secret=("credential_id", "public_key", "keep"))
def passkey_register(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, credential_id: Any, public_key: Any,
                     sign_count: Any, aaguid: Any, kind: Any, reason: Any, backup_eligible: Any, backed_up: Any,
                     attestation_format: Any, mds_serial: Any = None, mds_description: Any = None,
                     mds_key_id: Any = None, transports: Any = None, label: Any = None,
                     keep: Any = None) -> Result:
    """Save a checked registration (dashboard.auth.passkeys.classify): a hardware passkey is usable at once; a
    synced one is pending until passkey.confirm, for PASSKEY_PENDING at most. A credential id that is
    registered already, to anyone, is refused, and so is one more than PASSKEYS_MAX. keep: the session (id hash)
    a usable one doesn't end.
    -> {passkey, ended_sessions, forgotten_devices, alerts}."""
    _refuse_autonomous(conn, ctx, "passkey.register")
    uid = _person(conn, user_id)["id"]
    if ctx.actor != "setup":
        _acting_user(ctx, uid)
    kind = store._enum(kind, PASSKEY_KINDS, "kind")
    eligible, state = _bool_of(backup_eligible, "backup_eligible"), _bool_of(backed_up, "backed_up")
    if kind == "hardware" and (eligible or state):
        raise ValueError("a backup-eligible passkey is not a hardware one")
    cred = _hex_bytes(credential_id, "credential_id", CREDENTIAL_ID_MIN, 1023)
    key = _hex_bytes(public_key, "public_key", 32, 4096)
    if transports is None:
        transports = []
    if not isinstance(transports, list) or len(transports) > 8:
        raise ValueError("transports must be a list of at most 8 names")
    names_ = [_printable(t, "a transport", 32) for t in transports]
    serial = None if mds_serial is None else _count(mds_serial, "mds_serial")
    desc = None if mds_description is None else _printable(mds_description, "mds_description", 500)
    key_id = None if mds_key_id is None else _printable(mds_key_id, "mds_key_id", 100)
    store.prune_pending_passkeys(conn)
    name = _label(label) if label is not None else _free_passkey_name(conn, uid, desc or "Passkey")
    if store.find_passkey(conn, cred) is not None:
        raise Conflict("this passkey is registered already")
    if len(store.list_passkeys(conn, uid)) >= PASSKEYS_MAX:
        raise PasskeyLimit(f"an account can have {PASSKEYS_MAX} passkeys")
    pending = store.iso_ms(store._utcnow() + PASSKEY_PENDING) if kind == "synced" else None
    pid = store.add_passkey(conn, user_id=uid, credential_id=cred, public_key=key,
                            sign_count=_count(sign_count, "sign_count"), aaguid=_printable(aaguid, "aaguid", 36),
                            kind=kind, reason=_printable(reason, "reason"), backup_eligible=eligible, backed_up=state,
                            attestation_format=_printable(attestation_format, "attestation_format", 32),
                            mds_serial=serial, mds_description=desc, mds_key_id=key_id,
                            transports=json.dumps(names_), label=name, pending_until=pending)
    what = ("A synced passkey was added, waiting for its confirmation, to the sign-in" if pending else
            f"A {'hardware' if kind == 'hardware' else 'synced'} passkey was added to the sign-in")
    return _passkey_result(conn, uid, pid, what, None, keep=keep, factor=pending is None)


@action("passkey.confirm", "passkey", secret=("keep",))
def passkey_confirm(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, passkey_id: Any, keep: Any = None) -> Result:
    """The person confirmed the warning: the pending synced passkey becomes usable, if its time isn't up. keep:
    the session (id hash) it doesn't end. -> {passkey, ended_sessions, forgotten_devices, alerts}."""
    uid, row = _own_passkey(conn, ctx, "passkey.confirm", user_id, passkey_id, pages=("setup",))
    if not store.confirm_passkey(conn, row["id"], store.iso_ms(store._utcnow())):
        raise Conflict("this passkey isn't waiting for a confirmation")
    return _passkey_result(conn, uid, row["id"], "A synced passkey was confirmed for the sign-in",
                           _passkey_view(row), keep=keep)


@action("passkey.rename", "passkey")
def passkey_rename(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, passkey_id: Any, label: Any) -> Result:
    """Rename one's own passkey. -> {passkey}."""
    _, row = _own_passkey(conn, ctx, "passkey.rename", user_id, passkey_id)
    name = _label(label)
    store.rename_passkey(conn, row["id"], name)
    return Result({"passkey": _passkey_view({**row, "label": name})}, row["id"], {"label": row["label"]},
                  {"label": name})


@action("passkey.remove", "passkey", secret=("keep",))
def passkey_remove(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, passkey_id: Any, keep: Any = None) -> Result:
    """Delete one's own passkey (also how a pending one is cancelled); the last way in is refused (LastWayIn).
    keep: the session (id hash) it doesn't end.
    -> {passkey: None, ended_sessions, forgotten_devices, alerts}."""
    uid, row = _own_passkey(conn, ctx, "passkey.remove", user_id, passkey_id)
    before = ways_in(conn, uid)
    store.delete_passkey(conn, row["id"])
    _keeps_a_way_in(conn, uid, before)
    return _passkey_result(conn, uid, row["id"], "A passkey was removed from the sign-in", _passkey_view(row),
                           keep=keep, factor=row["pending_until"] is None)


@action("passkey.disable", "passkey")
def passkey_disable(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, passkey_id: Any, reason: Any) -> Result:
    """Switch a passkey off after a failed check (dashboard.auth.passkeys.check_assertion: a clone, a changed
    backup state), by the login page or the signed-in person; it stays listed with the reason. Every session
    ends: one of them may be the clone's. A no-op on one that is off already.
    -> {passkey, ended_sessions, forgotten_devices, alerts}."""
    uid, row = _own_passkey(conn, ctx, "passkey.disable", user_id, passkey_id, pages=("login",))
    why = _printable(reason, "reason")
    if not store.disable_passkey(conn, row["id"], why):
        return Result({"passkey": _passkey_view(row), "ended_sessions": [], "forgotten_devices": [], "alerts": []}, row["id"], None,
                      None, changed=False)
    return _passkey_result(conn, uid, row["id"], f"A passkey was switched off ({why}) in the sign-in",
                           _passkey_view(row))


@action("passkey.used", "passkey")
def passkey_used(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, passkey_id: Any, old_count: Any,
                 sign_count: Any, backed_up: Any) -> Result:
    """Record an assertion that passed: the counter, backup state and last use. old_count is the counter the
    check compared with; if it moved meanwhile, or the passkey is no longer usable, the assertion is refused.
    -> {passkey}."""
    _, row = _own_passkey(conn, ctx, "passkey.used", user_id, passkey_id)
    new = _count(sign_count, "sign_count")
    if not store.use_passkey(conn, row["id"], _count(old_count, "old_count"), new, _bool_of(backed_up, "backed_up")):
        raise Conflict("this passkey changed or can't be used: try again")
    return Result({"passkey": _passkey_view(row)}, row["id"], {"sign_count": row["sign_count"]},
                  {"sign_count": new}, changed=True)


@action("auth.clear_failures", "user", secret=("keys",))
def auth_clear_failures(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, keys: Any) -> Result:
    """Forget the failed sign-ins counted under the account's keys (`admin reset-auth`: a locked-out owner
    gets in at once; an address's own count stays). -> {user_id, cleared}."""
    _refuse_autonomous(conn, ctx, "auth.clear_failures")
    uid = _person(conn, user_id, active=False)["id"]
    if not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= FAILURE_KEYS_MAX:
        raise ValueError(f"keys must be a list of 1-{FAILURE_KEYS_MAX} hashes")
    n = store.delete_auth_failures(conn, [_sha256_hex(k, "a failure key") for k in keys])
    return Result({"user_id": uid, "cleared": n}, uid, {"failures": n}, {"failures": 0}, changed=bool(n))


@action("auth.record_failure", "auth_failure", secret=("keys",))
def auth_record_failure(conn: sqlite3.Connection, ctx: Ctx, keys: Any) -> Result:
    """One failed login, counted under each of `keys` (hashes of the account and of the address,
    dashboard.credentials); rows past the longest rate-limit window go. -> {recorded}. The login endpoint
    records only attempts the rate limit let through. The audit row says nothing about who, so one per
    REFUSAL_AUDIT_EVERY is enough: an attempt under ever new names can't grow the audit log, which is never pruned."""
    if not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= FAILURE_KEYS_MAX:
        raise ValueError(f"keys must be a list of 1-{FAILURE_KEYS_MAX} hashes")
    checked = dict.fromkeys(_sha256_hex(k, "a failure key") for k in keys)
    now = store._utcnow()
    store.prune_auth_failures(conn, store.iso_ms(now - FAILURE_KEEP))
    key = "login-failed"
    audit_due = not store.refusal_audited_since(conn, key, store.iso_ms(now - REFUSAL_AUDIT_EVERY), actor=ctx.actor)
    for k in checked:
        store.add_auth_failure(conn, k)
    return Result({"recorded": len(checked)}, NO_TARGET, None, {"key": key}, changed=audit_due)


# ---------------------------------------------------------------- setup codes (phase 6a W7)
#
# docs/phase6a_plan.md §3.5 (S7). dashboard/setup.py generates the raw token of a setup or reset link and
# hashes it; this module only ever sees its sha256. For 'first_owner' the claim, the new user, its owner
# grant and its factors are one transaction, written as the actor "setup" (permissions.py allows it those
# only while that transaction spends the link).

SETUP_CODE_TTL_MAX_H = 24 * 30


def _setup_kind(v: Any) -> str:
    return store._enum(v, store.SETUP_CODE_KINDS, "kind")


def _setup_code_id(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError(f"id must be a positive integer, got {v!r}")
    return v


@action("setup.mint_code", "setup_code", secret=("code_hash",))
def setup_mint_code(conn: sqlite3.Connection, ctx: Ctx, kind: Any, code_hash: Any, ttl_hours: Any,
                    user_id: Any = None) -> Result:
    """A fresh one-time code, already hashed by the caller: dashboard/setup.py generates the raw
    token and keeps it only long enough to print it once, never passing it to this module or into
    the audit log. 'first_owner' (user_id None, refused once a person is an owner) or 'reset'
    (user_id set, afclaude admin reset-auth). Supersedes any other open code of the same
    (kind, user_id) first, so at most one is ever live. -> {id, kind, user_id, expires_at}."""
    _refuse_machine(ctx, "setup.mint_code")
    _refuse_autonomous(conn, ctx, "setup.mint_code")
    k, h = _setup_kind(kind), _sha256_hex(code_hash, "code_hash")
    uid = None if user_id is None else _user_id(user_id)
    if k == "first_owner" and store.has_person_owner(conn):
        raise store.InvalidTransition("the dashboard has an owner already: no new setup link")
    if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, (int, float)) or not 0 < ttl_hours <= SETUP_CODE_TTL_MAX_H:
        raise ValueError(f"ttl_hours must be a number in (0, {SETUP_CODE_TTL_MAX_H}]")
    expires_at = store.iso_ms(store._utcnow() + timedelta(hours=ttl_hours))
    store.supersede_open_setup_codes(conn, k, uid)
    cid = store.add_setup_code(conn, k, uid, h, expires_at)
    return Result({"id": cid, "kind": k, "user_id": uid, "expires_at": expires_at}, cid, None,
                  {"kind": k, "user_id": uid, "expires_at": expires_at})


@action("setup.claim_code", "setup_code")
def setup_claim_code(conn: sqlite3.Connection, ctx: Ctx, id: Any, kind: Any, user_id: Any = None) -> Result:
    """Spend one setup code by row id: the caller found the row by the submitted token's hash
    (dashboard.setup) and names the (kind, user_id) it expects. Single use and not expired;
    store.claim_setup_code's UPDATE ... WHERE used_at IS NULL is the race guard (two browsers
    claiming the same code: one winner). Marks the connection's transaction as spending this link,
    which is what lets the `setup` actor write the registration. -> {id, kind, user_id}."""
    cid, k = _setup_code_id(id), _setup_kind(kind)
    uid = None if user_id is None else _user_id(user_id)
    row = store.get_setup_code_by_id(conn, cid)
    if row is None or row["kind"] != k or row["user_id"] != uid:
        raise store.NotFound("no such setup code")
    if row["used_at"] is not None:
        raise store.InvalidTransition("this code has already been used")
    now = store.now_iso()
    if store._utcnow() >= _when(row["expires_at"]):
        raise store.InvalidTransition("this code has expired")
    if not store.claim_setup_code(conn, cid, now):
        raise store.InvalidTransition("this code has already been used")   # lost the race
    store.mark_spending_link(conn, k, uid)
    return Result({"id": cid, "kind": k, "user_id": uid}, cid, {"used_at": None}, {"used_at": now})


# ---------------------------------------------------------------- users, grants, machine users (phase 5a A1)
#
# docs/phase5a_plan.md §3.2, §3.5, §3.6; roles.py holds the rules (pure), store.py the rows. D-149/D-172: owner
# is a grant, several allowed; D-192: a project's managers grant editor and viewer on it; D-183: the last
# manual person owner stays; D-195/D-198: a machine user per machine, no access until granted, any role.
# Nothing here is the permission matrix (A3): the host's own writers (cli, runner, ...) are unrestricted, a
# `user:<id>` / `machine:<id>` actor is held to roles.check_grant_change. An action that may raise an alert
# returns it in result["alerts"]: notify.py pushes and writes the alerts doc over another connection and
# can take minutes, so the caller delivers it after the transaction (deliver_alerts), never inside it.

REGISTER_MAX_FAILURES = 5                       # refused registrations per window before the next one is refused unseen
REGISTER_WINDOW = timedelta(minutes=15)
CLONE_WINDOW = timedelta(hours=24)              # a token seen from two hostnames within this alerts (D-198)
LABEL_MAX = 100
HOSTNAME_MAX = 128
CODE_TTL_MAX_MINUTES = 60                       # a code is for typing in now; the default is roles.CODE_TTL_MINUTES (15)


class RegistrationRefused(ValueError):
    """The registration code is unknown, used or expired (one message for all three: no oracle)."""


class RateLimited(ValueError):
    """Too many refused registrations lately."""


def _label(v: Any) -> str:
    t = store._text(v, "label", required=True)
    if not t or len(t) > LABEL_MAX or any(ord(c) < 32 for c in t):
        raise ValueError(f"label must be 1-{LABEL_MAX} printable characters")
    return t


def _hostname(v: Any) -> str:
    t = store._text(v, "hostname", required=True)
    if not t or len(t) > HOSTNAME_MAX or any(ord(c) < 33 or ord(c) == 127 for c in t):
        raise ValueError(f"hostname must be 1-{HOSTNAME_MAX} characters without spaces or control characters")
    return t


def _user(conn: sqlite3.Connection, user_id: Any, kind: str | None = None, active: bool = False) -> store.Row:
    row = store.get_user(conn, _user_id(user_id))
    if row is None:
        raise store.NotFound(f"no user {user_id}")
    if kind is not None and row["kind"] != kind:
        raise ValueError(f"user {row['id']} is a {row['kind']} user, not a {kind} user")
    if active and row["revoked_at"] is not None:
        raise store.InvalidTransition(f"user {row['id']} is revoked")
    return row


def _grant_rows(rows: Iterable[Mapping[str, Any]]) -> list[roles.GrantRow]:
    return [roles.GrantRow(r["user_id"], r["scope"], r["project_id"], r["level"], r["source"]) for r in rows]


def _owner_state(conn: sqlite3.Connection) -> frozenset[int]:
    """The manual person owners now (what D-183 protects)."""
    users = [roles.UserRow(u["id"], u["kind"], u["revoked_at"] is not None) for u in store.list_users(conn)]
    return roles.manual_person_owner_ids(users, _grant_rows(store.list_grants(conn)))


def _guard_last_owner(conn: sqlite3.Connection, before: frozenset[int]) -> None:
    """Call after the change, inside the transaction: a refusal rolls it back."""
    try:
        roles.check_last_owner(before, _owner_state(conn))
    except roles.Denied as e:
        raise Forbidden(str(e)) from None


def _check_grantor(conn: sqlite3.Connection, ctx: Ctx, scope: str, project_id: int | None,
                   new_level: str | None, old_level: str | None) -> None:
    """A `user:<id>` / `machine:<id>` actor must be allowed to make this change (D-192); the host's own
    writers (cli, owner, runner, ...) are not held to it, as before the matrix (A3)."""
    who = roles.parse_actor(ctx.actor)
    if who.user_id is None:
        return
    u = store.get_user(conn, who.user_id)
    if u is None or u["revoked_at"] is not None:
        raise Forbidden(f"{ctx.actor} is not an active user")
    try:
        roles.check_grant_change(_grant_rows(store.list_grants(conn, who.user_id)), scope, project_id,
                                 new_level, old_level)
    except roles.Denied as e:
        raise Forbidden(str(e)) from None


def _refuse_autonomous(conn: sqlite3.Connection, ctx: Ctx, what: str) -> None:
    """Grants, machine credentials and logins are a person's to manage: an autonomous AFClaude session is refused
    through the CLI as well as MCP, as decision_autonomous does for decisions;
    otherwise a launched session could mint itself an owner credential (machine code, register, grant)."""
    if decision_autonomous(conn, ctx):
        raise Forbidden(f"{what} is not allowed for an autonomous AFClaude session: only the owner does this")


def _grant_target(conn: sqlite3.Connection, scope: Any, project: Any, level: Any,
                  ) -> tuple[str, store.Row | None, str | None]:
    sc = store._enum(scope, roles.SCOPES, "scope")
    proj = _project(conn, project) if project is not None else None
    lv = None if level is None else store._enum(level, roles.LEVELS, "level")
    roles.check_grant_shape(sc, None if proj is None else proj["id"], lv, roles.MANUAL)
    return sc, proj, lv


def _grant_text(conn: sqlite3.Connection, g: Mapping[str, Any]) -> str:
    if g["scope"] == "owner":
        return "owner"
    p = store.get_project(conn, g["project_id"])
    return f"{g['level']} of {p['name'] if p else g['project_id']}"


def _owner_alert(conn: sqlite3.Connection, ctx: Ctx, user: Mapping[str, Any], how: str) -> dict[str, str]:
    # the subject reaches the progress doc and so the exported PROGRESS.md: the id only, never the label
    return {"subject": f"owner role given to {user['kind']} user {user['id']}",
            "body": f"{ctx.actor} {how} to {user['kind']} user {user['id']} ({user['label']}). "
                    "An owner can do everything, including granting it on (D-172)."}


@action("grant.set", "grant")
def grant_set(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, scope: Any, project: Any = None, level: Any = None,
              version: Any = None) -> Result:
    """Give a user the owner role (`scope` owner: no project, no level) or a level on one project (viewer |
    editor | manager), manually; an existing manual grant for the same thing changes its level. Owners
    grant anything; a project's managers grant editor and viewer on it (roles.check_grant_change).
    Making an owner returns an alert (result["alerts"])."""
    _refuse_autonomous(conn, ctx, "grant.set")
    user = _user(conn, user_id, active=True)
    sc, proj, lv = _grant_target(conn, scope, project, level)
    pid = None if proj is None else int(proj["id"])
    old = store.get_grant(conn, user["id"], sc, pid, roles.MANUAL)
    if old is not None:
        _check_version(old, version, f"grant #{old['id']}")
    _check_grantor(conn, ctx, sc, pid, lv, None if old is None else old["level"])
    if old is None:
        row = store.add_grant(conn, user["id"], sc, pid, lv, roles.MANUAL, ctx.actor)
    elif old["level"] == lv:
        return Result({**old, "unchanged": True}, old["id"], dict(old), dict(old), changed=False)
    else:
        row = store.set_grant_level(conn, old["id"], str(lv))
    alerts = [_owner_alert(conn, ctx, user, "granted it")] if sc == "owner" and old is None else []
    out = {**row, "alerts": alerts}
    return Result(out, row["id"], None if old is None else dict(old),
                  {**row, "user": user["label"], "grant": _grant_text(conn, row)})


@action("grant.remove", "grant")
def grant_remove(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, scope: Any, project: Any = None,
                 version: Any = None) -> Result:
    """Take a manual grant away (the owner role, or the user's grant on one project). A grant that
    comes from an OIDC group isn't removed here: it follows the group map at the next login. Refused when
    it would leave no manual person owner (D-183). Managers revoke editor and viewer on their project only."""
    _refuse_autonomous(conn, ctx, "grant.remove")
    user = _user(conn, user_id)
    sc, proj, _ = _grant_target(conn, scope, project, None if scope == "owner" else "viewer")
    pid = None if proj is None else int(proj["id"])
    old = store.get_grant(conn, user["id"], sc, pid, roles.MANUAL)
    if old is None:
        others = [g for g in store.list_grants(conn, user["id"])
                  if g["scope"] == sc and g["project_id"] == pid]
        hint = f" (it comes from {others[0]['source']}: change the group map)" if others else ""
        raise store.NotFound(f"user {user['id']} has no manual {sc} grant there{hint}")
    _check_version(old, version, f"grant #{old['id']}")
    _check_grantor(conn, ctx, sc, pid, None, old["level"])
    before_owners, before_sso = _owner_state(conn), _sso_owners(conn)
    store.delete_grant(conn, old["id"])
    _guard_last_owner(conn, before_owners)
    _guard_sso_owner(conn, before_sso)
    return Result({**old, "removed": True}, old["id"], dict(old), {"removed": True})


@action("grant.sync_groups", "grant")
def grant_sync_groups(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, groups: Any, provider: Any,
                      group_map: Any) -> Result:
    """The OIDC login's group claims -> the user's `oidc:<group>` grants (6b calls this at every login):
    adds the grants the map gives the groups, removes the user's `oidc:` grants it no longer gives, never
    touches a manual one. `group_map` is the auth_oidc_group_map setting's value (6b adds the setting;
    dashboard.auth.oidc_groups.parse_group_map checks it); a project it names that doesn't exist is an
    error, nothing applied (D-235). Group-derived owners don't count for the last-owner guard (D-183), so
    none is needed here. An owner newly granted returns an alert (result["alerts"])."""
    _refuse_autonomous(conn, ctx, "grant.sync_groups")
    from dashboard.auth import oidc_groups as og
    user = _user(conn, user_id, kind="person", active=True)
    prov = store._text(provider, "provider", required=True)
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        raise ValueError("groups must be a list of strings")
    entries = og.parse_group_map(group_map)
    projects = {p["name"]: int(p["id"]) for p in store.list_projects(conn)}
    entries = og.expand(entries, projects)
    names_to_ids: dict[str, int] = {n: i for n, i in projects.items()}
    for e in entries:
        if e.project is not None and e.project not in names_to_ids:
            names_to_ids[e.project] = int(_project(conn, e.project)["id"])   # NotFound names the project
    row_of: dict[og.Grant, store.Row] = {}
    for stored in store.list_grants(conn, user["id"]):
        if stored["source"].startswith(roles.OIDC_PREFIX):
            name = None if stored["project_id"] is None else store._project_row(conn, stored["project_id"])["name"]
            row_of[og.Grant(stored["scope"], name, stored["level"], stored["source"])] = stored
    plan = roles.plan_group_sync(list(row_of), groups, entries)
    def key(g: og.Grant) -> tuple[str, str | None, str]:
        return g.scope, g.project, g.source
    def rank(g: og.Grant) -> int:
        return 0 if g.level is None else og.LEVELS.index(g.level)
    # A change of level, or the same place now given by another group, stays the same row with its date, so nobody
    # loses older history items (D-620). A raise is written down with the row's id: history reads it (_manager_since)
    was = {key(g): g for g in plan.remove}
    pairs = [(was.pop(key(new)), new) for new in plan.add if key(new) in was]
    rest = [new for new in plan.add if new not in {n for _, n in pairs}]
    for new in sorted(rest, key=lambda g: (-rank(g), g.source)):
        same = [g for g in was.values() if (g.scope, g.project) == (new.scope, new.project)]
        if not same:
            store.add_grant(conn, user["id"], new.scope, None if new.project is None else names_to_ids[new.project],
                            new.level, new.source, ctx.actor)
            continue
        old = min(same, key=lambda g: (-rank(g), str(row_of[g]["created_at"])))
        del was[key(old)]
        pairs.append((old, new))
    raised: list[int] = []
    for old, new in pairs:
        store.move_group_grant(conn, row_of[old]["id"], new.level, new.source)
        if rank(new) > rank(old):
            raised.append(row_of[old]["id"])
    for gone in was.values():
        store.delete_grant(conn, row_of[gone]["id"])
    def fmt(g: og.Grant) -> dict[str, Any]:
        return {"scope": g.scope, "project": g.project, "level": g.level, "source": g.source}
    added, removed = sorted((fmt(g) for g in plan.add), key=str), sorted((fmt(g) for g in plan.remove), key=str)
    alerts = [_owner_alert(conn, ctx, user, f"derived it from the {prov} group claim")] if plan.owner_granted else []
    return Result({"user_id": user["id"], "added": added, "removed": removed, "alerts": alerts}, user["id"],
                  {"removed": removed},
                  {"added": added, "provider": prov, **({"raised": sorted(raised)} if raised else {})},
                  changed=bool(added or removed))


# ---- phase 6b P5: sign-in through an OIDC provider (dashboard/oidc_login.py is the caller) ----

# where a sign-in may return to: the web app's own pages (dashboard/web/src/router.ts) without /login and /setup
OIDC_RETURN_TO = ("/", "/stalled", "/queue", "/window", "/status", "/driven", "/decisions", "/prompts", "/docs",
                  "/settings", "/account", "/people", "/audit", "/host")
OIDC_PURPOSES = ("login", "stepup", "link")
OIDC_LINK_RETURN = "/account"               # where linking one's account returns to
OIDC_STEPUP_RETURN = "/auth/done"           # where a step-up at the provider returns to (phase 6b P7)
OIDC_FLOW_TTL = timedelta(minutes=10)
OIDC_SETTINGS = tuple(k for k in SETTINGS if k.startswith("auth_oidc_") and k != OIDC_SECRET_KEY)
_OIDC_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")
OIDC_JTI_KEEP = timedelta(days=1)   # far longer than a logout token is accepted (oidc.LOGOUT_MAX_AGE_S)


class OidcSetupNeeded(Forbidden):
    """An OIDC sign-in on an install without an owner: the first owner is the setup link's holder (D-293)."""


class LogoutReplayed(store.InvalidTransition):
    """A back-channel logout token that was already taken."""


class OidcSignedOut(store.InvalidTransition):
    """The provider signed this person out while AFClaude was still signing them in."""


class IdentityTaken(store.InvalidTransition):
    """The provider's sign-in already belongs to an account: never moved, never merged."""


class AlreadyLinked(store.InvalidTransition):
    """The account is linked to a sign-in of this provider already."""


class OidcRevoked(store.InvalidTransition):
    """The identity belongs to a revoked user."""
    def __init__(self, user_id: int) -> None:
        super().__init__(f"user {user_id} is revoked")
        self.user_id = user_id


def oidc_config_allowed(ctx: Ctx) -> bool:
    """Who may change the sign-in provider, beyond the permission matrix's owner rule: see
    permissions.OIDC_CONFIG_HUMAN_ONLY."""
    return not permissions.OIDC_CONFIG_HUMAN_ONLY or (
        ctx.via == "dashboard" and roles.parse_actor(ctx.actor).kind == "user")


def _drop_ungiven_group_grants(conn: sqlite3.Connection, group_map: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Remove every `oidc:` grant that no entry of this map gives (grant.sync_groups only sees a person at their next
    sign-in, and one who never comes back would keep the role). A lower level takes effect in the same row; a higher
    one waits for the person's sign-in, which shows they are still in the group. -> (the removed ones, the lowered ones as they were)."""
    from dashboard.auth import oidc_groups as og
    parsed = og.parse_group_map(group_map)
    projects = {p["name"]: int(p["id"]) for p in store.list_projects(conn)}
    named = {e.project: int(_project(conn, e.project)["id"]) for e in parsed if e.project is not None}
    given = {(g.source, g.scope, None if g.project is None else named.get(g.project, projects.get(g.project))): g.level
             for g in og.desired_grants({e.group for e in parsed}, og.expand(parsed, projects))}
    gone: list[dict[str, Any]] = []
    lowered: list[dict[str, Any]] = []
    for g in store.list_grants(conn):
        if not g["source"].startswith(roles.OIDC_PREFIX):
            continue
        place = (g["source"], g["scope"], g["project_id"])
        level = given.get(place)
        if place not in given:
            store.delete_grant(conn, g["id"])
            into = gone
        elif level is not None and og.LEVELS.index(level) < og.LEVELS.index(g["level"]):
            store.set_grant_level(conn, g["id"], level)
            into = lowered
        else:
            continue
        into.append({k: g[k] for k in ("user_id", "scope", "project_id", "level", "source")})
    return gone, lowered


@action("auth.oidc_configure", "setting", secret=("client_secret", "session_sha256"))
def auth_oidc_configure(conn: sqlite3.Connection, ctx: Ctx, values: Any, client_secret: Any = None,
                        session_sha256: Any = None) -> Result:
    """Change the sign-in provider's settings and auth_sign_in_ways together, after the caller ran discovery against the result
    (dashboard.oidc_login.save). values: {auth_oidc_* key: value, None = the default}; a key left out stays.
    client_secret: None = unchanged, False = remove it, else the value masterkey.seal made. A new issuer needs
    the secret given again (the old one must not be sent to another provider). Open sign-ins are dropped when
    the provider or client changes. Roles that came from a provider group end at once when the map stops giving
    them, the issuer changes or the sign-in is switched off; a sign-in brings back what still holds (D-183: the
    owner who isn't one through a group stays). Refused (LastWayIn) when no owner could sign in any more; the
    alert names the others it leaves without a way in.
    "Single sign-on only" (D-622) is switched on only by _require_sso_proof (session_sha256: the request's session)
    and not together with a change of what decides a sign-in; it ends the sessions that did not come from the
    provider. A change of that (OIDC_PROOF_KEYS, the client secret, a group map that was empty) or switching the
    provider off allows every way again, in this transaction. -> {changed, alerts}."""
    if not oidc_config_allowed(ctx):
        raise Forbidden("the sign-in provider is changed by a signed-in owner on the dashboard only")
    _refuse_autonomous(conn, ctx, "auth.oidc_configure")
    _refuse_machine(ctx, "auth.oidc_configure")
    keys = (*OIDC_SETTINGS, SIGN_IN_WAYS_KEY)
    if not isinstance(values, dict) or set(values) - set(keys):
        raise ValueError(f"values must be an object with keys of {', '.join(keys)}")
    before = {k: get_setting(conn, k) for k in OIDC_SETTINGS}
    before[SIGN_IN_WAYS_KEY] = "sso" if sso_only(conn) else "all"
    after = dict(before)
    for key, value in values.items():
        spec = SETTINGS[key]
        try:
            after[key] = spec.default() if value is None else spec.check(value, conn)
        except ValueError as e:
            raise ValueError(f"{key}: {e}") from None
    changed = [k for k in keys if after[k] != before[k]]
    locking = SIGN_IN_WAYS_KEY in changed and after[SIGN_IN_WAYS_KEY] == "sso"
    reopened = False
    if locking:
        if client_secret is not None or set(changed) & {*OIDC_PROOF_KEYS, "auth_oidc_group_map"}:
            raise SsoNotProven("save the provider's settings and the group roles first, sign in through it, then "
                               "allow only single sign-on")
    elif after[SIGN_IN_WAYS_KEY] == "sso":
        # a first group role makes every sign-in need the groups claim, which no sign-in had to carry until now
        map_on = not before["auth_oidc_group_map"] and bool(after["auth_oidc_group_map"])
        if (client_secret is not None or set(changed) & set(OIDC_PROOF_KEYS) or map_on
                or not after["auth_oidc_enabled"]):
            if values.get(SIGN_IN_WAYS_KEY) == "sso":
                raise SsoNotProven("these changes haven't been signed in with: they can't be kept together with "
                                   "single sign-on only")
            after[SIGN_IN_WAYS_KEY] = "all"
            changed.append(SIGN_IN_WAYS_KEY)
            reopened = True
    had_secret = store.get_oidc_client_secret(conn) is not None
    sealed = None if client_secret in (None, False) else _sealed(client_secret, "the client secret")
    has_secret = had_secret if client_secret is None else sealed is not None
    if "auth_oidc_issuer" in changed and had_secret and client_secret is None:
        raise ValueError("a new issuer needs its client secret entered again")
    if after["auth_oidc_enabled"] and not (after["auth_oidc_issuer"] and after["auth_oidc_client_id"]
                                           and has_secret):
        raise ValueError("sign-in through a provider needs the issuer, the client id and the client secret")
    if locking:
        _require_sso_proof(conn, _user_id(roles.parse_actor(ctx.actor).user_id), session_sha256)
    # which ways in count
    links_change = bool({"auth_oidc_issuer", "auth_oidc_enabled", SIGN_IN_WAYS_KEY} & set(changed))
    could, owner_could = _people_with_a_way_in(conn) if links_change else ({}, False)
    for key in changed:
        reset = key in values and values[key] is None
        store.put_setting(conn, key, None if reset else after[key], ctx.actor)
    secret_change = None
    if sealed is not None:
        secret_change = "set"
        store.put_oidc_client_secret(conn, sealed, ctx.actor)
    elif client_secret is False and had_secret:
        secret_change = "removed"
        store.put_oidc_client_secret(conn, None, ctx.actor)
    if secret_change or {"auth_oidc_issuer", "auth_oidc_client_id", "auth_oidc_enabled"} & set(changed):
        store.delete_oidc_flows(conn)
    gone: list[dict[str, Any]] = []
    lowered: list[dict[str, Any]] = []
    if {"auth_oidc_issuer", "auth_oidc_group_map", "auth_oidc_enabled"} & set(changed):
        same = after["auth_oidc_enabled"] and "auth_oidc_issuer" not in changed
        gone, lowered = _drop_ungiven_group_grants(conn, after["auth_oidc_group_map"] if same else [])
    ended_other: list[int] = []
    if locking:
        for person in store.list_users(conn, "person"):
            ended_other += [r["id"] for r in store.open_auth_sessions(conn, person["id"])
                            if "oidc" not in r["factors"] and store.end_auth_session(conn, r["id"], "revoked")]
    shut_out: list[str] = []
    if links_change:
        can, owner_can = _people_with_a_way_in(conn)
        if owner_could and not owner_can:
            raise LastWayIn("no owner could sign in any more: first add a passkey, or a password with an "
                            "authenticator app, to an owner's account")
        shut_out = [label for uid, label in could.items() if uid not in can]
    names = changed + ([OIDC_SECRET_KEY] if secret_change else [])
    alerts = []
    if names:
        from dashboard.auth import oidc_groups as og
        owner = ""
        if "auth_oidc_group_map" in changed and og.maps_owner(og.parse_group_map(after["auth_oidc_group_map"])):
            owner = " A provider group now gives the owner role: everyone in it can do everything."
        if gone:
            owner += (f" {len(gone)} role(s) that came from provider groups ended; a new sign-in brings back those the "
                      "settings still give.")
        if shut_out:
            owner += (f" {len(shut_out)} account(s) {'have' if locking else 'signed in only through the provider and have'} "
                      "no way in now: "
                      f"{', '.join(shut_out[:10])}{', ...' if len(shut_out) > 10 else ''}.")
        if reopened:
            owner += (" Single sign-on only is off again, so every way of signing in is allowed: the changed settings "
                      "haven't been signed in with. Sign in through the provider, then switch it on again.")
        if locking:
            owner += (f" Only single sign-on signs in now; {len(ended_other)} other session(s) ended. On the server, "
                      "`afclaude admin sso-only off` allows every way again.")
        alerts = [{"subject": "dashboard sign-in settings changed",
                   "body": f"{ctx.actor} changed {', '.join(names)}.{owner}"}]
    audit_before: dict[str, Any] = {k: before[k] for k in changed}
    audit_after: dict[str, Any] = {k: after[k] for k in changed}
    if secret_change:
        audit_before["client_secret_set"], audit_after["client_secret_set"] = had_secret, has_secret
        audit_after["client_secret"] = secret_change
    if gone:
        audit_after["grants_removed"] = gone
    if lowered:
        audit_after["grants_lowered"] = lowered
    if ended_other:
        audit_after["ended_sessions"] = ended_other
    return Result({"changed": names, "alerts": alerts}, "auth_oidc", audit_before, audit_after,
                  changed=bool(names))


@action("auth.sso_only_off", "setting")
def auth_sso_only_off(conn: sqlite3.Connection, ctx: Ctx) -> Result:
    """Allow every way of signing in again: the server's own way back from "single sign-on only" (D-293, D-439;
    `afclaude admin sso-only off`, which refuses a Claude chat). Never from the dashboard or an agent: there an
    owner uses the settings page (auth.oidc_configure). -> {changed, alerts}."""
    if ctx.via != "cli":
        raise Forbidden("auth.sso_only_off: only `afclaude admin sso-only off` on the server")
    _refuse_machine(ctx, "auth.sso_only_off")
    _refuse_autonomous(conn, ctx, "auth.sso_only_off")
    if not sso_only(conn):
        return Result({"changed": False, "alerts": []}, SIGN_IN_WAYS_KEY, changed=False)
    store.put_setting(conn, SIGN_IN_WAYS_KEY, "all", ctx.actor)
    alerts = [{"subject": "dashboard sign-in: every way is allowed again",
               "body": f"{ctx.actor} switched \"single sign-on only\" off on the server: passwords and passkeys sign "
                       "in again. If that wasn't you, someone has access to the server."}]
    return Result({"changed": True, "alerts": alerts}, SIGN_IN_WAYS_KEY, {"value": "sso"}, {"value": "all"})


def _oidc_provider_is(conn: sqlite3.Connection, issuer: Any) -> None:
    if not get_setting(conn, "auth_oidc_enabled") or issuer != get_setting(conn, "auth_oidc_issuer"):
        raise store.InvalidTransition("sign-in through this provider is switched off or was changed")


@action("auth.oidc_begin", "auth_session", secret=("state_sha256", "session_sha256", "nonce", "code_verifier"))
def auth_oidc_begin(conn: sqlite3.Connection, ctx: Ctx, state_sha256: Any, session_sha256: Any, issuer: Any,
                    nonce: Any, code_verifier: Any, purpose: Any, return_to: Any, user_id: Any = None) -> Result:
    """One authorization request about to be sent, kept for its callback (single use, 10 minutes, bound to the
    pre-session, for a step-up or a link to the signed-in session of `user_id`). Drops long-expired flows. No audit row:
    anyone who opens the login page can begin one, and the audit log is never pruned; what comes of it (claimed,
    refused, signed in) is audited. -> {flow_id}."""
    _oidc_provider_is(conn, issuer)
    if purpose not in OIDC_PURPOSES:
        raise ValueError(f"purpose must be one of {', '.join(OIDC_PURPOSES)}")
    if purpose != "login":
        uid: int | None = _user_id(user_id)
        allowed: tuple[str, ...] = (OIDC_STEPUP_RETURN if purpose == "stepup" else OIDC_LINK_RETURN,)
    elif user_id is None:
        uid, allowed = None, OIDC_RETURN_TO
    else:
        raise ValueError("only a step-up or a link names a user")
    if return_to not in allowed:
        raise ValueError("return_to is not a page of the dashboard")
    if not all(isinstance(v, str) and 16 <= len(v) <= 256 for v in (nonce, code_verifier)):
        raise ValueError("nonce and code_verifier must be the request's random values")
    store.prune_oidc_flows(conn)
    fid = store.add_oidc_flow(
        conn, state_sha256=_sha256_hex(state_sha256, "state_sha256"),
        session_sha256=_sha256_hex(session_sha256, "session_sha256"), issuer=issuer, nonce=nonce,
        code_verifier=code_verifier, purpose=purpose, user_id=uid, return_to=return_to,
        expires_at=store.iso_ms(store._utcnow() + OIDC_FLOW_TTL))
    return Result({"flow_id": fid}, fid, changed=False)


@action("auth.oidc_claim_flow", "auth_session", secret=("state_sha256", "session_sha256"))
def auth_oidc_claim_flow(conn: sqlite3.Connection, ctx: Ctx, state_sha256: Any, session_sha256: Any,
                         purpose: Any) -> Result:
    """The callback takes its flow: once, by the (pre-)session that began it, before it expires (NotFound else).
    -> {flow_id, nonce, code_verifier, return_to, created_at, user_id}."""
    row = store.claim_oidc_flow(conn, _sha256_hex(state_sha256, "state_sha256"),
                                _sha256_hex(session_sha256, "session_sha256"), purpose,
                                get_setting(conn, "auth_oidc_issuer"))
    if row is None:
        raise store.NotFound("there is no open sign-in to continue")
    return Result({"flow_id": row["id"], "nonce": row["nonce"], "code_verifier": row["code_verifier"],
                   "return_to": row["return_to"], "created_at": row["created_at"], "user_id": row["user_id"]},
                  row["id"], None, {"oidc_flow": row["id"], "used": True})


def _claim_text(v: Any, limit: int = 200) -> str | None:
    """A provider's claim as text to keep for display, or None."""
    t = "".join(c for c in v if c.isprintable()).strip()[:limit] if isinstance(v, str) else ""
    return t or None


def _free_username(conn: sqlite3.Connection, preferred: Any) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "", preferred if isinstance(preferred, str) else "")
    base = base.lstrip("._-")[:56] or "user"
    name, n = base, 2
    while store.find_person_login(conn, name) is not None:
        name, n = f"{base}-{n}", n + 1
    return name


def _logout_name(issuer: str, kind: str, value: str) -> str:
    """Whom a logout names (kind: 'sid' or 'sub'), as oidc_logout_jtis keeps it."""
    return hashlib.sha256(f"{issuer}\0{kind}\0{value}".encode("utf-8", "surrogatepass")).hexdigest()


@action("auth.oidc_identity", "user", secret=("sid",))
def auth_oidc_identity(conn: sqlite3.Connection, ctx: Ctx, issuer: Any, subject: Any, preferred_username: Any = None,
                       display_name: Any = None, email: Any = None, sid: Any = None, issued_at: Any = None) -> Result:
    """The person of a validated ID token: the one linked to (issuer, sub), else a new person without a password
    and without any grant. Never matched by e-mail or username. A revoked person is refused; so is everyone
    while the install has no owner (D-293). `sid`, `issued_at`: the ID token's; a back-channel logout of that
    provider session or person that is not older than the token overtook this sign-in (OidcSignedOut).
    -> {user_id, created}."""
    _oidc_provider_is(conn, issuer)
    if not isinstance(subject, str) or not 1 <= len(subject) <= 255:
        raise ValueError("sub must be 1-255 characters")
    if issued_at is not None:
        names = [_logout_name(issuer, "sub", subject)] + ([_logout_name(issuer, "sid", sid)] if sid is not None else [])
        if any(store.logged_out_since(conn, name, int(issued_at)) for name in names):
            raise OidcSignedOut("the provider signed this person out meanwhile")
    if not store.has_person_owner(conn):
        raise OidcSetupNeeded("set this install up first: nobody owns it yet")
    mail, shown = _claim_text(email), _claim_text(display_name)
    identity = store.find_identity(conn, issuer, subject)
    if identity is not None:
        user = _person(conn, identity["user_id"], active=False)
        uid = user["id"]
        if user["revoked_at"] is not None:
            raise OidcRevoked(uid)
        store.touch_identity(conn, identity["id"], mail, shown)
        return Result({"user_id": uid, "created": False}, uid, None, {}, changed=False)
    username = _free_username(conn, preferred_username)
    label = (shown or _claim_text(preferred_username) or username)[:LABEL_MAX]
    uid = store.add_user(conn, "person", label, ctx.actor)["id"]
    store.add_person_login(conn, uid, username, None)
    store.add_identity(conn, uid, issuer, subject, mail, shown)
    return Result({"user_id": uid, "created": True}, uid, None,
                  {"user_id": uid, "username": username, "issuer": issuer, "sub": subject})


@action("auth.oidc_link", "user", secret=("sid", "session_sha256"))
def auth_oidc_link(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, issuer: Any, subject: Any,
                   session_sha256: Any, display_name: Any = None, email: Any = None, sid: Any = None,
                   issued_at: Any = None) -> Result:
    """A signed-in person adds their own sign-in at the provider to their account (the callback of a `link` flow,
    which checked the fresh sign-in there). Refused when the identity has an account already (IdentityTaken: never
    moved or merged, never matched by name or e-mail), when this account is linked to the provider (AlreadyLinked)
    and while only the provider signs in. The person's other sessions end. -> {user_id, alerts}."""
    uid = _user_id(user_id)
    _acting_user(ctx, uid)
    user = _person(conn, uid)
    _oidc_provider_is(conn, issuer)
    if not isinstance(subject, str) or not 1 <= len(subject) <= 255:
        raise ValueError("sub must be 1-255 characters")
    if sso_only(conn):
        raise SsoOnly("only single sign-on signs in here: nothing is linked now")
    if issued_at is not None:
        names = [_logout_name(issuer, "sub", subject)] + ([_logout_name(issuer, "sid", sid)] if sid is not None else [])
        if any(store.logged_out_since(conn, name, int(issued_at)) for name in names):
            raise OidcSignedOut("the provider signed this person out meanwhile")
    if store.find_identity(conn, issuer, subject) is not None:
        raise IdentityTaken("that sign-in at the provider has an account already")
    if store.has_identity(conn, uid, issuer):
        raise AlreadyLinked("this account is linked to the provider already")
    store.add_identity(conn, uid, issuer, subject, _claim_text(email), _claim_text(display_name))
    keep = _sha256_hex(session_sha256, "session_sha256")
    ended = [r["id"] for r in store.open_auth_sessions(conn, uid)
             if r["id_sha256"] != keep and store.end_auth_session(conn, r["id"], "revoked")]
    alerts = [{"subject": "A sign-in provider was linked to an account",
               "body": f"The account {user['label']} on the dashboard can now be signed in through the sign-in "
                       "provider. If that wasn't them, unlink it on their account page or reset their sign-in."}]
    return Result({"user_id": uid, "alerts": alerts}, uid, None,
                  {"user_id": uid, "issuer": issuer, "sub": subject, "ended_sessions": ended})


@action("auth.oidc_unlink", "user", secret=("session_sha256",))
def auth_oidc_unlink(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, session_sha256: Any) -> Result:
    """A person removes the current provider from their own account. Refused (LastWayIn) when that would take the
    account's last way in, or leave no owner of their own under "single sign-on only". The roles that came from
    provider groups go with the link (no sign-in would check them again), and the person's other sessions that
    began through the provider end. -> {user_id, alerts}."""
    uid = _user_id(user_id)
    _acting_user(ctx, uid)
    user = _person(conn, uid)
    issuer = str(get_setting(conn, "auth_oidc_issuer"))
    if not store.has_identity(conn, uid, issuer):
        raise store.NotFound("this account isn't linked to the provider")
    before, owners = ways_in(conn, uid), _sso_owners(conn)
    store.delete_identity(conn, uid, issuer)
    _keeps_a_way_in(conn, uid, before)
    _guard_sso_owner(conn, owners)
    gone = [g for g in store.list_grants(conn, uid) if g["source"].startswith(roles.OIDC_PREFIX)]
    for g in gone:
        store.delete_grant(conn, g["id"])
    keep = _sha256_hex(session_sha256, "session_sha256")
    ended = [r["id"] for r in store.open_auth_sessions(conn, uid)
             if r["id_sha256"] != keep and "oidc" in r["factors"] and store.end_auth_session(conn, r["id"], "revoked")]
    alerts = [{"subject": "A sign-in provider was unlinked from an account",
               "body": f"The account {user['label']} on the dashboard is no longer signed in through the sign-in "
                       "provider."}]
    return Result({"user_id": uid, "alerts": alerts}, uid, {"issuer": issuer},
                  {"user_id": uid, "ended_sessions": ended,
                   "grants_removed": [{k: g[k] for k in ("scope", "project_id", "level", "source")} for g in gone]})


@action("auth.oidc_refused", "auth_session")
def auth_oidc_refused(conn: sqlite3.Connection, ctx: Ctx, code: Any, reason: Any, user_id: Any = None) -> Result:
    """The audit row of a sign-in the callback refused: the code the browser was given and AFClaude's own short
    reason, never the provider's text. -> {}."""
    if not all(isinstance(v, str) and _OIDC_CODE_RE.match(v) for v in (code, reason)):
        raise ValueError("code and reason must be short codes")
    uid = None if user_id is None else _user_id(user_id)
    return Result({}, uid or "auth_oidc", None, {"code": code, "reason": reason, "user_id": uid})


@action("auth.oidc_backchannel_logout", "auth_session", secret=("jti", "sid"))
def auth_oidc_backchannel_logout(conn: sqlite3.Connection, ctx: Ctx, issuer: Any, jti: Any, subject: Any = None,
                                 sid: Any = None, issued_at: Any = None) -> Result:
    """A validated back-channel logout token of the provider (§3.7): its `jti` is taken (LogoutReplayed when it
    was before) and the sessions end, in one transaction. With `sid`: the sessions that began with that provider
    session. With `subject` alone: every session the person linked to (issuer, subject) began through the provider;
    one begun with their password or passkey here isn't the provider's to end, nor is a
    remembered device (it only ever stands beside the password). `issued_at`: the token's `iat`, kept with whom it names for a sign-in still
    under way (auth.oidc_identity). A token that names nobody here ends nothing (no audit row).
    -> {ended: [session ids]}."""
    _oidc_provider_is(conn, issuer)
    if not get_setting(conn, "auth_oidc_backchannel_logout"):
        raise store.InvalidTransition("back-channel logout is switched off")
    if not isinstance(jti, str) or not jti or subject is None and sid is None:
        raise ValueError("a logout names a jti and a subject or a sid")
    if not all(v is None or isinstance(v, str) and v for v in (subject, sid)):
        raise ValueError("subject and sid must be non-empty text")
    if not isinstance(issued_at, int) or isinstance(issued_at, bool):
        raise ValueError("issued_at is the token's iat")
    store.prune_logout_jtis(conn)
    digest = hashlib.sha256(f"{issuer}\0{jti}".encode("utf-8", "surrogatepass")).hexdigest()
    named = _logout_name(issuer, "sid", sid) if sid is not None else _logout_name(issuer, "sub", subject)
    if not store.add_logout_jti(conn, digest, named, issued_at, store.iso_ms(store._utcnow() + OIDC_JTI_KEEP)):
        raise LogoutReplayed("this logout token was already used")
    if sid is not None:
        rows = store.open_sessions_of_oidc_sid(conn, issuer, sid)
    else:
        identity = store.find_identity(conn, issuer, subject)
        rows = [] if identity is None else [r for r in store.open_auth_sessions(conn, identity["user_id"])
                                            if "oidc" in r["factors"] or r["oidc_sid"] is not None]
    gone = [r for r in rows if store.end_auth_session(conn, r["id"], "revoked")]
    ended, users = [r["id"] for r in gone], {r["user_id"] for r in gone}
    target = f"user:{users.pop()}" if len(users) == 1 else "auth_oidc"
    return Result({"ended": ended}, target, {"open": ended},
                  {"open": [], "by": "sid" if sid is not None else "sub"}, changed=bool(ended))


def _rename(conn: sqlite3.Connection, user: store.Row, label: Any, version: Any) -> Result:
    new = _label(label)
    _check_version(user, version, f"user {user['id']}")
    after = store.rename_user(conn, user["id"], new)
    return Result(after, user["id"], user, after)


def _revoke(conn: sqlite3.Connection, user: store.Row, version: Any) -> Result:
    """Revoke a user: no access any more (its grants stay as history, effective roles ignore a revoked user),
    every token of a machine user revoked, every open browser session of a person ended. Refused when it
    would leave no manual person owner (D-183). Revoking a revoked user changes nothing."""
    _check_version(user, version, f"user {user['id']}")
    if user["revoked_at"] is not None:
        return Result({**user, "unchanged": True}, user["id"], user, user, changed=False)
    before_owners, before_sso = _owner_state(conn), _sso_owners(conn)
    store.revoke_user_row(conn, user["id"])
    store.delete_known_addresses(conn, user["id"])
    store.delete_preferences(conn, user["id"])
    tokens = store.revoke_machine_tokens(conn, user["id"]) if user["kind"] == "machine" else []
    ended = [r["id"] for r in store.open_auth_sessions(conn, user["id"])]
    for sid in ended:
        store.end_auth_session(conn, sid, "revoked")
    forgotten = store.revoke_remembered_devices(conn, user["id"])
    _guard_last_owner(conn, before_owners)
    _guard_sso_owner(conn, before_sso)
    after = store._user_row(conn, user["id"])
    out = {**after, "revoked_tokens": tokens, "ended_sessions": ended,
           **({"forgotten_devices": forgotten} if forgotten else {})}
    return Result(out, user["id"], user, out)


@action("user.rename", "user")
def user_rename(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, label: Any, version: Any = None) -> Result:
    return _rename(conn, _user(conn, user_id), label, version)


@action("user.revoke", "user")
def user_revoke(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, version: Any = None) -> Result:
    _refuse_autonomous(conn, ctx, "user.revoke")
    return _revoke(conn, _user(conn, user_id), version)


@action("machine.rename", "user")
def machine_rename(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, label: Any, version: Any = None) -> Result:
    return _rename(conn, _user(conn, user_id, kind="machine"), label, version)


@action("machine.revoke", "user")
def machine_revoke(conn: sqlite3.Connection, ctx: Ctx, user_id: Any, version: Any = None) -> Result:
    _refuse_autonomous(conn, ctx, "machine.revoke")
    return _revoke(conn, _user(conn, user_id, kind="machine"), version)


@action("machine.code", "machine_registration", secret=("code_sha256",))
def machine_code(conn: sqlite3.Connection, ctx: Ctx, code_sha256: Any, user_id: Any = None,
                 ttl_minutes: Any = roles.CODE_TTL_MINUTES) -> Result:
    """A one-time registration code, already hashed by the caller (roles.new_registration_code() makes it,
    the caller shows it once; the raw code never reaches the audit log or an idempotency record). Valid
    for ttl_minutes (15), single use. user_id: a re-issue for that machine (its other open codes are
    superseded); none: a new machine. -> {id, user_id, expires_at}."""
    _refuse_autonomous(conn, ctx, "machine.code")
    h = _sha256_hex(code_sha256, "code_sha256")
    if isinstance(ttl_minutes, bool) or not isinstance(ttl_minutes, int) or not 1 <= ttl_minutes <= CODE_TTL_MAX_MINUTES:
        raise ValueError(f"ttl_minutes must be a whole number from 1 to {CODE_TTL_MAX_MINUTES}")
    uid = None if user_id is None else int(_user(conn, user_id, kind="machine", active=True)["id"])
    now = store._utcnow()
    if uid is not None:
        conn.execute("UPDATE machine_registrations SET used_at=? WHERE user_id=? AND used_at IS NULL",
                     (store.iso_ms(now), uid))
    expires = store.iso_ms(now + timedelta(minutes=ttl_minutes))
    rid = store.add_machine_registration(conn, h, uid, ctx.actor, expires)
    return Result({"id": rid, "user_id": uid, "expires_at": expires}, rid, None,
                  {"user_id": uid, "expires_at": expires})


def _code_void(conn: sqlite3.Connection, reg: store.Row) -> bool:
    """Whether a code has lost its ground since it was made: the user (a person or a machine) who made it may not
    make one any more (revoked, no owner now), or the machine it re-issues was revoked."""
    by = str(reg["created_by"])
    if by.startswith(("user:", "machine:")) and permissions.check(conn, "machine.code", {}, by).outcome != "allowed":
        return True
    return reg["user_id"] is not None and store._user_row(conn, reg["user_id"])["revoked_at"] is not None


@action("machine.register", "user", secret=("code_sha256", "token_sha256"))
def machine_register(conn: sqlite3.Connection, ctx: Ctx, code_sha256: Any, token_sha256: Any,
                     hostname: Any, label: Any = None) -> Result:
    """Spend a registration code and issue a machine token: no principal, the code is the credential (use
    register_machine(), which makes the token and records a refusal for the rate limit). A new machine
    gets a user (label: the given one, else the hostname) with no grants (D-195); a re-issue (the code was minted for a machine)
    revokes that machine's old tokens in the same transaction. Only the sha256 of the token's random part
    arrives here and is stored. Refused unseen after REGISTER_MAX_FAILURES refusals in REGISTER_WINDOW (not
    via=dashboard: the web API counts per client address instead, dashboard.machines, so strangers' junk codes
    can't lock registering). A code that lost its ground since (_code_void) is refused like a used one.
    -> {user_id, token_id, label, reissued, revoked_tokens}: the caller joins token_id and its secret
    (roles.format_token)."""
    code_h, tok_h, host = _sha256_hex(code_sha256, "code_sha256"), _sha256_hex(token_sha256, "token_sha256"), _hostname(hostname)
    since = store.iso_ms(store._utcnow() - REGISTER_WINDOW)
    if ctx.via != "dashboard" and store.count_audit_since(conn, "machine.register_failed", since) >= REGISTER_MAX_FAILURES:
        raise RateLimited(f"too many refused registrations: wait {int(REGISTER_WINDOW.total_seconds() // 60)} minutes")
    reg = store.get_machine_registration(conn, code_h)
    now = store.now_iso()
    if reg is None or _code_void(conn, reg) or not store.claim_machine_registration(conn, reg["id"], now):
        raise RegistrationRefused("the registration code is not valid (unknown, already used or expired)")
    revoked: list[int] = []
    if reg["user_id"] is None:
        user = store.add_user(conn, "machine", host if label is None else _label(label), reg["created_by"])
    else:
        user = _user(conn, reg["user_id"], kind="machine", active=True)
        revoked = store.revoke_machine_tokens(conn, user["id"])
    tid = store.add_machine_token(conn, user["id"], tok_h, user["label"], host)
    out = {"user_id": user["id"], "token_id": tid, "label": user["label"], "reissued": reg["user_id"] is not None,
           "revoked_tokens": revoked}
    return Result(out, user["id"], None, {**out, "hostname": host, "registration": reg["id"]})


def register_machine(conn: sqlite3.Connection, code: str, hostname: str, *, actor: str, via: str,
                     label: str | None = None) -> dict[str, Any]:
    """The registration as callers use it: makes the token's secret, performs machine.register and returns
    its result plus the raw `token` (shown once by the caller, never stored). A refused code is recorded
    (machine.register_failed, no code in it) for the rate limit; a rate-limited attempt is not. Via the
    dashboard: machine.register_refused, at most one per REFUSAL_AUDIT_EVERY (it must not feed that limit,
    and strangers must not grow the audit log)."""
    secret = roles.new_token_secret()
    try:
        r = perform(conn, "machine.register", {"code_sha256": roles.code_sha256(code),
                                               "token_sha256": roles.secret_sha256(secret), "hostname": hostname,
                                               **({} if label is None else {"label": label})},
                    actor=actor, via=via)
    except RegistrationRefused:
        def record() -> None:
            with store.transaction(conn):
                after = {"hostname": str(hostname)[:HOSTNAME_MAX]}
                name = "machine.register_failed"
                if via == "dashboard":
                    name, after["key"] = "machine.register_refused", "register-refused"
                    since = store.iso_ms(store._utcnow() - REFUSAL_AUDIT_EVERY)
                    if store.refusal_audited_since(conn, after["key"], since, actor=actor):
                        return
                store.add_audit(conn, actor, via, name, "machine_registration", None, None, after)
        store.retrying(record, conn)
        raise
    return {**r, "token": roles.format_token(r["token_id"], secret)}


@action("machine.seen", "machine_token")
def machine_seen(conn: sqlite3.Connection, ctx: Ctx, token_id: Any, hostname: Any = None,
                 transport: Any = None) -> Result:
    """A token was used: its last_seen_* record (no audit row, as auth_sessions.last_seen_at), and the
    clone check (D-198): seen from another hostname than last time (or than it was issued for) within 24 h
    returns an alert (result["alerts"], at most one a day per token) and writes an audit row."""
    row = store.get_machine_token(conn, int(token_id))
    if row is None or row["revoked_at"] is not None:
        raise store.NotFound("no active machine token")
    host = None if hostname is None else _hostname(hostname)
    tr = None if transport is None else store._enum(transport, ("stdio", "http"), "transport")
    now = store._utcnow()
    base_host = row["last_hostname"] or row["hostname_at_issue"]
    base_time = _when(row["last_seen_at"] or row["created_at"])
    alerted = row["clone_alert_at"] is not None and now - _when(row["clone_alert_at"]) < CLONE_WINDOW
    clone = (host is not None and base_host is not None and host.casefold() != base_host.casefold()
             and now - base_time < CLONE_WINDOW and not alerted)
    store.record_machine_seen(conn, row["id"], host or row["last_hostname"], tr or row["last_transport"], alerted=clone)
    if not clone:
        return Result({"alerts": []}, row["id"], None, None, changed=False)
    user = store._user_row(conn, row["user_id"])
    alert = {"subject": f"machine token of user {user['id']} seen from a second host",   # no label: see _owner_alert
             "body": f"Machine {user['label']}: token #{row['id']} was issued for {row['hostname_at_issue']}, last seen from {base_host}, "
                     f"now from {host} within 24 hours: a cloned machine shares its token until re-issued "
                     f"(afclaude machine register with a new code). Revoke it with: tasks.py machine revoke {user['id']}."}
    return Result({"alerts": [alert]}, row["id"], {"last_hostname": base_host}, {"last_hostname": host, "alert": True},
                  changed=True)


TOUCH_MIN_INTERVAL = TOUCH_EVERY                 # a token's use is recorded at most once a minute (same host)


def check_machine_token(conn: sqlite3.Connection, token: str) -> tuple[dict[str, Any] | None, str]:
    """The read-only part of the token check: -> ({user_id, token_id, label, row}, "ok") for a well-formed,
    unrevoked token of an unrevoked machine user, else (None, why) with why = malformed | unknown or wrong
    secret | token revoked | machine user revoked (for the audit row of a refusal; the caller tells the
    client only "refused": no oracle). Constant-time on the secret; the token never reaches a log."""
    try:
        token_id, secret = roles.parse_token(token)
    except ValueError:
        return None, "malformed"
    row = store.get_machine_token(conn, token_id)
    ok = roles.secret_matches(row["token_sha256"] if row else "0" * 64, secret)
    if row is None or not ok:
        return None, "unknown or wrong secret"
    if row["revoked_at"] is not None:
        return None, "token revoked"
    user = store.get_user(conn, row["user_id"])
    if user is None or user["revoked_at"] is not None or user["kind"] != "machine":
        return None, "machine user revoked"
    return {"user_id": user["id"], "token_id": token_id, "label": user["label"], "row": row}, "ok"


def authenticate_machine(conn: sqlite3.Connection, token: str, hostname: str | None = None,
                         transport: str | None = None, *, actor: str | None = None, via: str = "cli",
                         notify: Callable[[str, str], Any] | None = None) -> dict[str, Any] | None:
    """The token check the MCP server and 5b's transport use: a well-formed, unrevoked token of an
    unrevoked machine user -> {user_id, token_id, label}; anything else None (no machine identity). Records the use
    (machine.seen, at most once a minute unless the hostname changed) and delivers the clone alert, if
    any, after the write (as `actor`, default the machine user itself: machine:<id>). Constant-time on the
    secret; the token never reaches a log."""
    found, _ = check_machine_token(conn, token)
    if found is None:
        return None
    row = found.pop("row")
    last = None if row["last_seen_at"] is None else _when(row["last_seen_at"])
    same_host = hostname is None or (row["last_hostname"] or "").casefold() == hostname.casefold()
    if last is None or not same_host or store._utcnow() - last >= TOUCH_MIN_INTERVAL:
        r = perform(conn, "machine.seen", {"token_id": found["token_id"], "hostname": hostname, "transport": transport},
                    actor=actor or f"machine:{found['user_id']}", via=via)
        deliver_alerts(r, notify)
    return found


REFUSAL_AUDIT_EVERY = timedelta(hours=1)        # one audit row per refused token / reason / host in this time


def record_token_refusal(conn: sqlite3.Connection, token: str, hostname: str | None, transport: str,
                         reason: str) -> bool:
    """A transport refused a bearer token (the HTTP server's 401, D-235: a refusal is audited, never silent):
    one `machine.token_refused` audit row (actor `mcp`: nobody is authenticated; `after` = reason, hostname,
    transport and a key; the token itself is never stored). The once-an-hour key (REFUSAL_AUDIT_EVERY) holds
    nothing the client chooses freely: a token whose id names no machine token (malformed, unknown id, wrong
    secret of an unknown id) is keyed by the reason alone, one row an hour for all of them, however many ids or
    host names an unauthenticated client tries; a real token id (wrong secret, revoked, no or bad host name) is
    keyed by that id and the reason, so the rows are bounded by the tokens that exist. The check reads the
    audit_log_actor index (actor `mcp`) as a plain read first; only a row that must be written takes the write lock
    (BEGIN IMMEDIATE), where the key is checked again. -> True when a row was written."""
    try:
        parsed: int | None = roles.parse_token(token)[0]
    except ValueError:
        parsed = None
    known = parsed is not None and store.get_machine_token(conn, parsed) is not None
    token_id = parsed if known else None
    host = None if hostname is None else str(hostname)[:HOSTNAME_MAX]
    key = f"token-refused:{token_id or '-'}:{reason}"
    since = store.iso_ms(store._utcnow() - REFUSAL_AUDIT_EVERY)

    if store.refusal_audited_since(conn, key, since, actor="mcp"):     # a plain read: no write lock for a repeat
        return False

    def record() -> bool:
        with store.transaction(conn):
            if store.refusal_audited_since(conn, key, since, actor="mcp"):     # another thread wrote it meanwhile
                return False
            store.add_audit(conn, "mcp", "mcp", "machine.token_refused", "machine_token", token_id, None,
                            {"refused": reason, "key": key, "hostname": host, "transport": transport})
            return True
    return store.retrying(record, conn)


def authenticate_remote(conn: sqlite3.Connection, token: str, hostname: str | None, transport: str, *,
                        via: str, notify: Callable[[str, str], Any] | None = None) -> tuple[dict[str, Any] | None, str]:
    """The token check of a transport that carries the client's host name beside the token (the HTTP server,
    K5): authenticate_machine, plus the host name is required (without it the clone check, D-198, could not see
    a second host) and every refusal is audited (record_token_refusal). -> ({user_id, token_id, label}, "ok") or
    (None, the reason)."""
    found, why = check_machine_token(conn, token)
    host: str | None = None
    if found is not None:
        if not hostname:
            found, why = None, "no host name given"
        else:
            try:
                host = _hostname(hostname)
            except ValueError:
                found, why = None, "bad host name"
    if found is None:
        record_token_refusal(conn, token, hostname, transport, why)
        return None, why
    who = authenticate_machine(conn, token, host, transport, via=via, notify=notify)
    if who is None:               # revoked between the two reads
        record_token_refusal(conn, token, hostname, transport, "token revoked")
        return None, "token revoked"
    return who, "ok"


def deliver_alerts(result: Mapping[str, Any] | None, notify: Callable[[str, str], Any] | None = None) -> None:
    """Send the alerts an action returned (result["alerts"]: {subject, body}) through notify.py, after its
    transaction. A failing notify raises (D-235): the caller reports it, the write stays."""
    for a in (result or {}).get("alerts") or []:
        fn = notify
        if fn is None:
            import notify as notify_mod
            fn = notify_mod.notify
        fn(a["subject"], a["body"])


# ---------------------------------------------------------------- typed messages (goal 12 usage split S2)
#
# docs/usage_split_plan.md §3.1: keepalive.fire records every message AFClaude types or launches with
# BEFORE it sends it (a failed record aborts the send, D-235); the sampler matches transcript prompts
# against these rows to learn who drove each turn. The raw text never reaches the DB, only its hash.

TYPED_PROMPT_MAX = 64


@action("typed.record", "typed_message")
def typed_record(conn: sqlite3.Connection, ctx: Ctx, session_id: Any, driver: Any, category: Any, prompt: Any,
                 text_sha256: Any) -> Result:
    """One typed_messages row: `session_id` the session the text goes to, `driver` auto (AFClaude's own
    text) | owner (the owner's inbox message it delivers), `category` the launch's Remote Control category
    (remote_control.CATEGORIES), `prompt` the sender's name for the text, `text_sha256` =
    usage_split.text_hash(text). The actor is the sending component; the runners' step, not for MCP.
    -> the row."""
    _runner_only(ctx, "typed.record")
    sid = store._session_id(session_id)
    d = store._enum(driver, store.TYPED_DRIVERS, "driver")
    cat = store._enum(category, tuple(remote_control.CATEGORIES), "category")
    name = store._text(prompt, "prompt", required=True)
    if len(name) > TYPED_PROMPT_MAX:
        raise ValueError(f"prompt must be at most {TYPED_PROMPT_MAX} characters")
    row = store.add_typed_message(conn, sid, d, cat, name, _sha256_hex(text_sha256, "text_sha256"), ctx.actor)
    return Result(row, row["id"], None, row)


# ---------------------------------------------------------------- telemetry appenders (§7.3, phase 2c, D-161)
#
# Append-only telemetry rows (usage samples, the weekly series, session windows, the forecast
# log, Haiku judgements, usage reports, the watcher's run readings, the stage-ETA log) are
# written through these registered appenders, not perform(): each row carries ts, actor, via
# and recorded_at and is immutable by trigger (store.TELEMETRY_SCHEMA), so the row is its own
# audit record and no audit_log row is written for it. The derived records that are recomputed
# in place (a run's fill-time row until it is final, a weekly cycle, the user model) go through
# put_record: an upsert carrying the same fields plus updated_at and a trigger-bumped version,
# also without an audit row -- they are recomputable from the append-only rows (an
# interpretation of §7.3 that gate 8a checks). The user model, which the usage review writes,
# is the exception: user_model.set is an audited action (its history); so is cost_model.set.
#
# Every row is the JSON line its producer used to write to its (now retired, D-161) file,
# stored as given; the importer of the legacy files dedupes on its sha256.
# Errors: ValueError (unknown kind, bad actor/via/account, not a JSON object, too big);
# database errors take the DB error path's retry (store.retrying) and then raise a DBError;
# the producers' door, telemetry.py, records the failed rows in the fallback file (§7.8).

TELEMETRY_LINE_MAX = 1024 * 1024


def _ts_of(field: str) -> Callable[[Mapping[str, Any]], str]:
    def get(row: Mapping[str, Any]) -> str:
        return store.telemetry_ts(row.get(field))
    return get


def _flag_field(field: str) -> Callable[[Mapping[str, Any]], bool]:
    def get(row: Mapping[str, Any]) -> bool:
        return row.get(field) is True
    return get


def _never(row: Mapping[str, Any]) -> bool:
    return False


def _sample_stale(row: Mapping[str, Any]) -> bool:
    """usage_stale.row_stale: the usage meters of this sampler row must not be used."""
    import usage_stale
    row_stale: Callable[[dict[str, Any]], object] = getattr(usage_stale, "row_stale")   # untyped module
    return bool(row_stale(dict(row)))


class Appender:
    """A registered telemetry kind: its table, and how a row's ts, stale flag (append-only
    kinds) or record key and final flag (record kinds) are derived from the row."""
    def __init__(self, kind: str, table: str, ts: Callable[[Mapping[str, Any]], str],
                 stale: Callable[[Mapping[str, Any]], bool] = _never,
                 key: Callable[[Mapping[str, Any]], str] | None = None,
                 final: Callable[[Mapping[str, Any]], bool] = _never) -> None:
        self.kind, self.table, self.ts, self.stale, self.key, self.final = kind, table, ts, stale, key, final
        self.record = key is not None
        if table not in (store.TELEMETRY_DOCS if self.record else store.TELEMETRY_APPEND):
            raise ValueError(f"{kind}: {table} is not a {'record' if self.record else 'append-only'} table")


APPENDERS: dict[str, Appender] = {}


def register_appender(a: Appender) -> Appender:
    APPENDERS[a.kind] = a
    return a


def _field_key(field: str) -> Callable[[Mapping[str, Any]], str]:
    def get(row: Mapping[str, Any]) -> str:
        v = row.get(field)
        if not isinstance(v, str) or not v:
            raise ValueError(f"the record has no {field}")
        return v
    return get


def _model_key(row: Mapping[str, Any]) -> str:
    return "model"


def _fitted_ts(row: Mapping[str, Any]) -> str:
    """The user model's time: when it was fitted (else its data end, else now)."""
    for f in ("fitted_at", "user_data_to"):
        if row.get(f):
            return store.telemetry_ts(row.get(f))
    return store.now_iso()


for _a in (Appender("usage.sample", "usage_samples", _ts_of("at"), _sample_stale),
           Appender("usage.series", "usage_weekly_series", _ts_of("at"), _flag_field("stale")),
           Appender("usage.session_window", "usage_session_windows", _ts_of("window_end")),
           Appender("usage.forecast", "forecast_log", _ts_of("at")),
           Appender("usage.haiku", "haiku_judgements", _ts_of("at")),
           Appender("usage.report", "usage_reports", _ts_of("at")),
           Appender("usage.run_reading", "usage_run_readings", _ts_of("at"), _flag_field("stale")),
           Appender("stage_eta.prediction", "stage_eta_log", _ts_of("at")),
           Appender("usage.weekly_cycle", "weekly_cycles", _ts_of("reset_at"), key=_field_key("reset_at")),
           Appender("usage.run", "usage_runs", _ts_of("start"), key=_field_key("run_id"),
                    final=_flag_field("final")),
           Appender("usage.user_model", "user_model", _fitted_ts, key=_model_key),
           # usage_reviews (§7.2): one record per review launch (usage_review.py), final once done
           Appender("usage.review", "usage_reviews", _ts_of("started_at"), key=_field_key("review_id"),
                    final=_flag_field("final")),
           # cost_model: the context cost model of compact_timing.py (D-237/D-238), one record
           Appender("usage.cost_model", "cost_model", _fitted_ts, key=_model_key)):
    register_appender(_a)


def _appender(kind: object, record: bool) -> Appender:
    a = APPENDERS.get(kind) if isinstance(kind, str) else None
    if a is None:
        raise ValueError(f"unknown telemetry kind {kind!r}")
    if a.record != record:
        raise ValueError(f"{a.kind} is {'a record' if a.record else 'an append-only'} kind: use "
                         f"{'put_record' if a.record else 'append'}")
    return a


def _check_writer(actor: object, via: object, account_id: object) -> None:
    if via not in CALLER_VIAS:
        raise ValueError(f"via must be one of {'|'.join(CALLER_VIAS)}, got {via!r}")
    if not isinstance(actor, str) or not ACTOR_RE.match(actor):
        raise ValueError(f"bad actor {actor!r}")
    if not isinstance(account_id, str) or not account_id:
        raise ValueError(f"bad account_id {account_id!r}")


def _parse_line(line: object) -> tuple[str, dict[str, Any]]:
    """-> (the line without its trailing newline, the parsed object)."""
    if not isinstance(line, str):
        raise ValueError("a telemetry row is a JSON text line")
    text = line.rstrip("\n")
    if not text.strip() or "\n" in text:
        raise ValueError("a telemetry row is one non-empty line")
    if len(text) > TELEMETRY_LINE_MAX:
        raise ValueError(f"a telemetry row is too big ({len(text)} > {TELEMETRY_LINE_MAX} characters)")
    try:
        row = json.loads(text)
    except ValueError as e:
        raise ValueError(f"a telemetry row is not JSON ({e})") from e
    if not isinstance(row, dict):
        raise ValueError("a telemetry row is a JSON object")
    return text, row


def _check_account(conn: sqlite3.Connection, account_id: str) -> None:
    if conn.execute("SELECT 1 FROM accounts WHERE id=?", (account_id,)).fetchone() is None:
        raise ValueError(f"unknown account {account_id!r}")


def append_many(conn: sqlite3.Connection, kind: str, lines: Iterable[object], *, actor: str, via: str,
                account_id: str = store.DEFAULT_ACCOUNT) -> dict[str, int]:
    """Append rows of an append-only kind in one transaction; rows already stored are skipped,
    lines that aren't a JSON object are counted (never stored, never raised: the importer
    reports them). -> {"inserted", "duplicate", "invalid"}."""
    a = _appender(kind, record=False)
    _check_writer(actor, via, account_id)
    parsed: list[tuple[str, str, bool]] = []
    invalid = 0
    for line in lines:
        try:
            text, row = _parse_line(line)
            parsed.append((text, a.ts(row), a.stale(row)))
        except ValueError:
            invalid += 1

    def run() -> dict[str, int]:
        with store.transaction(conn):
            _check_account(conn, account_id)
            n = sum(store.insert_telemetry(conn, a.table, text, ts, stale, actor, via, account_id)
                    for text, ts, stale in parsed)
        return {"inserted": n, "duplicate": len(parsed) - n, "invalid": invalid}
    return store.retrying(run, conn)


def append(conn: sqlite3.Connection, kind: str, line: object, *, actor: str, via: str,
           account_id: str = store.DEFAULT_ACCOUNT) -> bool:
    """Append one row (a JSON object line) of an append-only telemetry kind. -> stored (False:
    the same row was stored before). A line that isn't a JSON object is a ValueError."""
    _parse_line(line)
    return append_many(conn, kind, [line], actor=actor, via=via, account_id=account_id)["inserted"] == 1


def put_records(conn: sqlite3.Connection, kind: str, lines: Iterable[object], *, actor: str, via: str,
                account_id: str = store.DEFAULT_ACCOUNT) -> dict[str, int]:
    """Insert or update records of a record kind in one transaction (each line one record's
    JSON object). -> {"inserted", "updated", "same", "invalid"}."""
    a = _appender(kind, record=True)
    _check_writer(actor, via, account_id)
    keyfn = a.key
    if keyfn is None:   # a record kind always has a key (Appender.record)
        raise ValueError(f"{a.kind} has no record key")
    parsed: list[tuple[str, str, str, bool]] = []
    invalid = 0
    for line in lines:
        try:
            text, row = _parse_line(line)
            parsed.append((keyfn(row), text, a.ts(row), a.final(row)))
        except ValueError:
            invalid += 1

    def run() -> dict[str, int]:
        out = {"inserted": 0, "updated": 0, "same": 0, "invalid": invalid}
        with store.transaction(conn):
            _check_account(conn, account_id)
            for key, text, ts, final in parsed:
                out[store.put_telemetry_record(conn, a.table, key, text, ts, final, actor, via, account_id)] += 1
        return out
    return store.retrying(run, conn)


def put_record(conn: sqlite3.Connection, kind: str, line: object, *, actor: str, via: str,
               account_id: str = store.DEFAULT_ACCOUNT) -> str:
    """Insert or update one record. -> 'inserted' | 'updated' | 'same'. A line that isn't a
    JSON object, or a record without its key, is a ValueError."""
    keyfn = _appender(kind, record=True).key
    _, row = _parse_line(line)
    if keyfn is not None:
        keyfn(row)
    r = put_records(conn, kind, [line], actor=actor, via=via, account_id=account_id)
    return next(k for k in ("inserted", "updated", "same") if r[k])


@action("user_model.set", "user_model")
def user_model_set(conn: sqlite3.Connection, ctx: Ctx, doc: Any) -> Result:
    """Replace the user model (the usage review's user-specific predictor parameters; the DB is
    its only copy, D-161: `python3 telemetry.py user-model set`). Unlike the runners' records it
    is audited, with the old and the new document: the audit log is its history."""
    if not isinstance(doc, Mapping):
        raise ValueError("the user model is a JSON object")
    a = _appender("usage.user_model", record=True)
    old = conn.execute(f"SELECT payload FROM {a.table} WHERE account_id=? AND doc_key='model'",
                       (store.DEFAULT_ACCOUNT,)).fetchone()
    before = json.loads(old[0]) if old is not None else None
    line = json.dumps(dict(doc), ensure_ascii=False)
    r = put_record(conn, "usage.user_model", line, actor=ctx.actor, via=ctx.via)
    return Result({"status": r, "doc": dict(doc)}, "model", {"doc": before}, {"doc": dict(doc)}, changed=r != "same")


@action("cost_model.set", "cost_model")
def cost_model_set(conn: sqlite3.Connection, ctx: Ctx, doc: Any) -> Result:
    """Replace the task-manager's context cost model (compact_timing.py, D-237/D-238: the
    session-% weights per token kind that the compaction break-even and the quickview's re-read
    costs come from; `python3 compact_timing.py fit --store`, run by the monthly usage review).
    Checked by compact_timing.validate; audited with the old and the new document (the audit log
    is its history), like user_model.set."""
    import compact_timing
    new = compact_timing.validate(doc)
    a = _appender("usage.cost_model", record=True)
    old = conn.execute(f"SELECT payload FROM {a.table} WHERE account_id=? AND doc_key='model'",
                       (store.DEFAULT_ACCOUNT,)).fetchone()
    before = json.loads(old[0]) if old is not None else None
    r = put_record(conn, "usage.cost_model", json.dumps(new, ensure_ascii=False), actor=ctx.actor, via=ctx.via)
    return Result({"status": r, "doc": new}, "model", {"doc": before}, {"doc": new}, changed=r != "same")


# The fields of a telemetry row that come from counting transcripts; its meters are never corrected
USAGE_COUNTED = {"usage.sample": ("activity", "split", "own_w_tokens", "other_w_tokens", "own_cache_read", "own_cache_write",
                                  "other_cache_read", "other_cache_write"),
                 "usage.series": ("own_w_tokens", "other_w_tokens", "human_prompts"),
                 "usage.session_window": ("own_w_tokens", "other_w_tokens", "own_share", "other_share", "split")}


@action("usage.correct", "usage_correction")
def usage_correct(conn: sqlite3.Connection, ctx: Ctx, rows: Any, reason: Any) -> Result:
    """Correct the counted fields (USAGE_COUNTED) of stored telemetry rows that counted transcripts twice (tasks.py
    usage-recount). `rows`: [{kind, old: the stored payload, new: {field: value}}]. The stored row is never changed (immutable
    by trigger): the corrected one is kept in meta.usage_corrections, marked `corrected`, and every reader gets it instead
    (store.corrected_payloads). A row is corrected once. -> {corrected: [{kind, ts, before, after}]}."""
    reason = store._text(reason, "reason", required=True)
    if not isinstance(rows, list) or not rows:
        raise ValueError("rows must be a non-empty list")
    doc = store.usage_corrections(conn)
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, Mapping) or set(r) != {"kind", "old", "new"} or r["kind"] not in USAGE_COUNTED:
            raise ValueError(f"every row needs kind ({', '.join(USAGE_COUNTED)}), old and new")
        new, a = r["new"], _appender(r["kind"], record=False)
        if not isinstance(new, Mapping) or not new or set(new) - set(USAGE_COUNTED[r["kind"]]):
            raise ValueError(f"only the counted fields of a {r['kind']} row can be corrected: {', '.join(USAGE_COUNTED[r['kind']])}")
        text, old = _parse_line(r["old"])
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if key in doc.get(a.table, {}):
            raise Conflict(f"the {r['kind']} row of {a.ts(old)} is corrected already", current=key)
        if conn.execute(f"SELECT 1 FROM {a.table} WHERE account_id=? AND row_key=?", (store.DEFAULT_ACCOUNT, key)).fetchone() is None:
            raise store.NotFound(f"no such {r['kind']} row ({a.ts(old)})")
        before = {k: old.get(k) for k in new if k not in ("activity", "split")}
        doc.setdefault(a.table, {})[key] = json.dumps(
            {**old, **new, "corrected": {"at": store.now_iso(), "by": ctx.actor, "reason": reason, "was": before}}, ensure_ascii=False)
        out.append({"kind": r["kind"], "ts": a.ts(old), "before": before, "after": {k: new[k] for k in before}})
    store.set_meta(conn, store.USAGE_CORRECTIONS_META, json.dumps(doc, ensure_ascii=False))
    return Result({"corrected": out}, out[0]["ts"], {"rows": [{k: x[k] for k in ("kind", "ts", "before")} for x in out]},
                  {"rows": [{k: x[k] for k in ("kind", "ts", "after")} for x in out], "reason": reason})


# ---------------------------------------------------------------- runner state (§7.2/§7.3, phase 2d, D-161)
#
# The runners' state files (runner_state.py maps them) are written through state_save: one
# transaction per save, one audit_log row naming the changed paths (actor runner:<component>;
# not the values: the sampler's offsets change every 15 min, and the rows carry actor, via,
# updated_at and a trigger-bumped version). A state is stored as one row per top-level key, or
# per entry of its "split" parts (the maps updated entry by entry), so two writers that loaded
# the state, changed different entries and saved one after the other both keep their changes:
# with the `base` the writer loaded (merge), only the paths it changed or removed since are
# written; without one (the writer read the file or built a new state) its top-level values
# replace the DB's but split-part entries are only upserted ('file' mode, see state_save). A
# path is deleted only where the runner removed it from its state (or the importer replaces the
# DB copy with the file), and only in a component whose file semantics delete (StateComponent.deletes).
# The log lines go to app_log (append-only, rows immutable by trigger), the at-shim's jobs to
# scheduled_jobs (audited), own_sessions.txt to driven_sessions (kind 'own', audited).

class StateComponent:
    """A runner state file: its actor, the parts stored entry by entry, and whether the runner
    deletes from it (consumed deferrals, pruned dedup keys, a popped test entry)."""
    def __init__(self, name: str, actor: str, split: tuple[str, ...] = (), deletes: bool = True) -> None:
        if not ACTOR_RE.match(actor):
            raise ValueError(f"bad actor {actor!r}")
        self.name, self.actor, self.split, self.deletes = name, actor, split, deletes


STATE_COMPONENTS: dict[str, StateComponent] = {c.name: c for c in (
    StateComponent("keepalive", "runner:keepalive", ("handled", "fires", "limit_hits", "run_stops", "compactions",
                                                      "window_pings", "window_starts", "cleared",
                                                      "pace_notes",         # keepalive.note_chat_run -> the prompt hook
                                                      "pace_watch", "pace_lines",    # keepalive.pace_watch_tick -> the hooks
                                                      "login_cut")),        # one row per session (keepalive.store_login_cut)
    StateComponent("keepalive.deferred", "runner:keepalive"),        # one row per postponed window start
    StateComponent("keepalive.fillup", "runner:keepalive"),          # plan, test
    # the watcher passes under the resident runner (phase 3a S6): acts = the act run each pass's plan
    # step planned ({key, at, run}, one row per job), memo = the log-once memory of the pass children,
    # sprint = what the sprint job remembers of the open sprint (one row per field, keepalive._sprint_note);
    # sprint_over (one row) = the last sprint whose record was dropped, and when (keepalive._sprint_forget)
    StateComponent("keepalive.watch", "runner:keepalive", ("acts", "memo", "sprint")),
    StateComponent("keepalive.usage_refresh", "runner:keepalive", ("window_start",)),
    StateComponent("dispatcher", "runner:dispatcher", ("sessions", "handled", "starts", "alerted", "rc_held")),
    StateComponent("sampler", "runner:sampler", ("offsets", "sessions")),
    # the largest context and the lowest automatic compaction seen per model and Claude Code version, one entry each
    StateComponent("context_sizes", "runner:sampler", ("pairs",), deletes=False),   # compact_timing.context_sizes
    StateComponent("usage_review", "runner:usage_review", deletes=False),
    StateComponent("nightly_tasks", "runner:nightly_tasks", ("tasks",), deletes=False),   # D-254/D-261: one row per task
    StateComponent("runner", "runner"),       # the resident runner: boot, exit, drain (runner.py)
    # phase 3a S7: a delivered "now" message's post-send check (inbox_worker.store_verify), one
    # entry per pending message ({msg, path, offset, deadline}), so a restart resumes it from the
    # same offset and deadline instead of losing it with a thread.
    StateComponent("inbox", "runner:inbox", ("entries",)),
    StateComponent("phone_push", "runner:phone_push", ("waiting",)),   # the phone pushes still to send, one entry each (phone_push.py)
    # the memory guard's events read so far, what the owner was told about, the last starts (memory_watch.py)
    StateComponent("memory_watch", "runner:memory_watch", ("noticed", "strikes", "told")),
    StateComponent("models", "runner:models", ("newest", "forgotten")),   # D-408: the adopted model per class, the last check (models.py)
)}
# "db": store.TimedConnection's warnings about write transactions held too long, from any process
LOG_COMPONENTS = ("keepalive", "dispatcher", "sampler", "watchdog", "host_exec", "at_shim", "runner", "db",
                  "runner_shadow",   # runner_shadow: phase 3a S2-S7 (runner.py shadow_log)
                  "hostcheck")       # hostcheck: phase 5b K6, one line per host-check run (hostcheck.record)
LOG_LEVELS = ("info", "warn", "error")
STATE_MARK = "state_file:"          # meta: the state file as the last DB save saw it (mtime_ns:size)
STATE_AUDIT_PATHS = 20              # changed paths named in a save's audit row


def state_component(name: object) -> StateComponent:
    c = STATE_COMPONENTS.get(name) if isinstance(name, str) else None
    if c is None:
        raise ValueError(f"unknown runner state component {name!r}")
    return c


def _state_json(value: object) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


def state_flatten(component: str, doc: object) -> dict[str, str]:
    """A state (a JSON object) -> {path: payload}: path = JSON [key] or [split part, entry]."""
    c = state_component(component)
    if not isinstance(doc, Mapping):
        raise ValueError(f"{component}: a state is a JSON object")
    out: dict[str, str] = {}
    for k, v in doc.items():
        if not isinstance(k, str):
            raise ValueError(f"{component}: state keys are text, got {k!r}")
        if k in c.split and isinstance(v, Mapping):
            for e, ev in v.items():
                out[_state_json([k, str(e)])] = _state_json(ev)
        else:
            out[_state_json([k])] = _state_json(v)
    return out


def state_unflatten(component: str, rows: Mapping[str, str]) -> dict[str, Any]:
    """{path: payload} (in row order) -> the state; the split parts are always there ({})."""
    c = state_component(component)
    doc: dict[str, Any] = {p: {} for p in c.split}
    for path, payload in rows.items():
        keys = json.loads(path)
        value = json.loads(payload)
        if len(keys) == 1:
            doc[keys[0]] = value
        else:
            part = doc.get(keys[0])
            if not isinstance(part, dict):
                part = doc[keys[0]] = {}
            part[keys[1]] = value
    return doc


STATE_MODES = ("merge", "file", "replace")
STATE_MARKS_KEPT = 8                # recent file marks of DB saves (a writer's commit can land after the next one's)


def state_save(conn: sqlite3.Connection, component: str, doc: object, *, base: Optional[Mapping[str, str]] = None,
               mode: str = "merge", actor: str, via: str, account_id: str = store.DEFAULT_ACCOUNT,
               file_mark: Optional[str] = None) -> dict[str, int]:
    """Save a runner state in one transaction. mode:
      merge   (a state loaded from the DB, `base` = the rows it was loaded from): write only the
              paths this writer changed or removed since; other writers' changes stay;
      file    (a state read from the file or built anew): the top-level values become the
              given ones (removed ones deleted), the entries of the split parts are upserted
              but never deleted (other writers' entries stay; a pruned entry goes with the next
              merge save of a writer that removes it);
      replace (the importer): the DB copy becomes exactly the given state.
    file_mark: the state file's mark right after the runner wrote it (kept with the last few:
    the readers use the DB copy only while the file carries one of them). A path removed in a
    component that never deletes is a ValueError (nothing written).
    -> {"inserted", "updated", "same", "deleted"}."""
    c = state_component(component)
    _check_writer(actor, via, account_id)
    if mode not in STATE_MODES or (mode == "merge") != (base is not None):
        raise ValueError(f"bad state save mode {mode!r} (merge needs the base, the others none)")
    rows = state_flatten(component, doc)

    def run() -> dict[str, int]:
        out = {"inserted": 0, "updated": 0, "same": 0, "deleted": 0}
        changed: list[str] = []
        with store.transaction(conn):
            _check_account(conn, account_id)
            current = store.state_rows(conn, component, account_id)
            if base is not None:
                todo = {p: v for p, v in rows.items() if base.get(p) != v}
                gone = [p for p in base if p not in rows and p in current]
            else:
                todo = {p: v for p, v in rows.items() if current.get(p) != v}
                gone = [p for p in current if p not in rows and (mode == "replace" or len(json.loads(p)) == 1)]
            if gone and not c.deletes:
                raise ValueError(f"{component}: its runner never deletes, but {len(gone)} path(s) are gone "
                                 f"({', '.join(gone[:3])})")
            for p, v in todo.items():
                r = store.state_set(conn, component, p, v, actor, via, account_id)
                out[r] += 1
                if r != "same":
                    changed.append(p)
            for p in gone:
                if store.state_delete(conn, component, p, account_id):
                    out["deleted"] += 1
                    changed.append(p)
            out["same"] += len(rows) - len(todo)
            if changed:
                store.add_audit(conn, actor, via, "runner_state.save", "runner_state", component, None,
                                {"set": out["inserted"] + out["updated"], "deleted": out["deleted"],
                                 "paths": changed[:STATE_AUDIT_PATHS]})
            if file_mark is not None:
                marks = [] if mode == "replace" else state_marks(conn, component)
                store.set_meta(conn, STATE_MARK + component,
                               json.dumps(([file_mark] + [m for m in marks if m != file_mark])[:STATE_MARKS_KEPT]))
        return out
    return store.retrying(run, conn)


def state_marks(conn: sqlite3.Connection, component: str) -> list[str]:
    """The file marks of the component's last DB saves, newest first."""
    raw = store.get_meta(conn, STATE_MARK + component)
    try:
        marks = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [str(m) for m in marks] if isinstance(marks, list) else []


def _log_line(component: object, ts: object, level: object, line: object) -> tuple[str, str, str]:
    if component not in LOG_COMPONENTS:
        raise ValueError(f"unknown log component {component!r}")
    if level not in LOG_LEVELS:
        raise ValueError(f"bad log level {level!r}")
    if not isinstance(line, str) or "\n" in line or len(line) > TELEMETRY_LINE_MAX:
        raise ValueError("a log row is one line of text")
    return store.telemetry_ts(ts) or store.now_iso(), str(level), line


def app_log_append(conn: sqlite3.Connection, component: str, entries: Iterable[tuple[object, object, object]], *,
                   actor: str, via: str) -> int:
    """Append log lines (ts, level, line) of one component in one transaction. -> rows added."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    rows = [_log_line(component, ts, level, line) for ts, level, line in entries]

    def run() -> int:
        with store.transaction(conn):
            for ts, level, line in rows:
                store.insert_app_log(conn, ts, component, level, line, actor, via)
        return len(rows)
    return store.retrying(run, conn) if rows else 0


def run_log_add(conn: sqlite3.Connection, component: str, decision: str, reason: str, *,
                session_id: str | None = None, actor: str, via: str, once: str | None = None) -> int:
    """One keep-alive / usage-review decision row (run_log; RUN_LOG_DECISIONS). A log row like
    app_log's, so no audit row (D-256). `once`: the row's identity prefix (a start key and the
    point of the decision): when a row of the same component and decision already starts with it
    nothing is written (a retried decision is one row, not one per retry; the check and the insert
    share one transaction). -> its id, 0 when `once` found its row."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    if decision not in RUN_LOG_DECISIONS:
        raise ValueError(f"unknown run_log decision {decision!r} ({'|'.join(RUN_LOG_DECISIONS)})")
    if not isinstance(reason, str) or "\n" in reason or len(reason) > TELEMETRY_LINE_MAX:
        raise ValueError("a run_log reason is one line of text")
    if once is not None and not reason.startswith(once):
        raise ValueError("a run_log row's `once` prefix must start its reason")

    def run() -> int:
        with store.transaction(conn):
            if once is not None and store.has_run_log(conn, component, decision, once):
                return 0
            return store.add_run_log(conn, component, decision, reason, session_id=session_id)
    return store.retrying(run, conn)


# PICK / HOLD: a start's project (3b S4); GO / HOLD / POSTPONE: the budget gate at a session-window
# start, a postponed one's re-decision and a last-stretch slot (also HOLD for a start with no
# project); DEFER / FIRE: the D-274 timing (planned late / now); FILLUP: a fill-up start;
# START / POSTPONE: a usage review's launch / its quota postponement (component usage_review);
# COMPACT / FAILED / MISSED: a compaction attempt's outcome (component compaction, 3c S1; armed only,
# so a dry run's attempt has no row); ELIGIBLE: a review / request session passed D-218's age test
# (component compaction, 3c S2's detector: one row per session, the record of its one alert);
# AUTO: Claude Code compacted the task-manager by itself before our /clear (component compaction, D-417);
# HELD: a session above its clearing point for an hour that is never idle (component compaction).
RUN_LOG_DECISIONS = ("PICK", "HOLD", "GO", "POSTPONE", "DEFER", "FIRE", "FILLUP", "START", "COMPACT", "FAILED",
                     "MISSED", "ELIGIBLE", "AUTO", "HELD")


def app_log_sync(conn: sqlite3.Connection, component: str, entries: Iterable[tuple[object, object, object]], *,
                 actor: str, via: str) -> dict[str, int]:
    """The importer's append: a log file's lines (in file order) whose copies the DB doesn't
    hold yet. A line that occurs n times in the file and m < n times in the DB gets its last
    n - m copies added, so running it again adds nothing and a line the dual-write stored is
    not stored twice. -> {"inserted", "present"}."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    rows = [_log_line(component, ts, level, line) for ts, level, line in entries]

    def run() -> dict[str, int]:
        n = 0
        with store.transaction(conn):
            have = store.app_log_hash_counts(conn, component)
            seen: dict[str, int] = {}
            for ts, level, line in rows:
                h = hashlib.sha256(line.encode("utf-8")).hexdigest()
                seen[h] = seen.get(h, 0) + 1
                if seen[h] > have.get(h, 0):
                    store.insert_app_log(conn, ts, component, level, line, actor, via)
                    n += 1
        return {"inserted": n, "present": len(rows) - n}
    return store.retrying(run, conn)


def _iso(dt: datetime) -> str:
    s = store.iso(dt)
    assert s is not None      # store.iso only returns None for a None input; dt here never is
    return s


def _log_cutoffs(conn: sqlite3.Connection) -> dict[str, str]:
    """Each log component's cutoff (ISO ts; rows with ts before this are due for deletion):
    log_retention_days, or log_retention_overrides[component] when that component is listed
    (D-130: this is purely app_log's own retention, independent of telemetry/usage data)."""
    default_days = get_setting(conn, "log_retention_days")
    overrides = get_setting(conn, "log_retention_overrides")
    now = store._utcnow()
    return {c: _iso(now - timedelta(days=overrides.get(c, default_days))) for c in LOG_COMPONENTS}


def log_prune_preview(conn: sqlite3.Connection) -> dict[str, Any]:
    """The dry-run: what a `log.prune` action would delete right now, per log_retention_days /
    log_retention_overrides. Read-only (no gate, no transaction, not an audited action)."""
    cutoffs = _log_cutoffs(conn)
    counts = store.app_log_prune_counts(conn, cutoffs)
    return {"cutoffs": cutoffs, "would_delete": counts, "total": sum(counts.values())}


def _check_batch_size(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 100_000:
        raise ValueError(f"batch_size must be an integer in 1..100000, got {v!r}")
    return v


@action("log.prune", "app_log")
def log_prune(conn: sqlite3.Connection, ctx: Ctx, batch_size: Any = 1000) -> Result:
    """The daily retention prune (D-161/D-130; cron, `python3 store.py prune-logs`): delete
    app_log rows past log_retention_days / log_retention_overrides, in batches, through the one
    gated path (store.prune_app_log). Always writes one audit row with the counts, even when
    nothing was due (so the daily run leaves a trail either way)."""
    cutoffs = _log_cutoffs(conn)
    deleted = store.prune_app_log(conn, cutoffs, batch_size=_check_batch_size(batch_size))
    after = {"deleted": deleted, "total": sum(deleted.values()), "cutoffs": cutoffs, "batch_size": batch_size}
    return Result(after, "app_log", None, after, changed=True)



JOB_ON_INTERRUPT = ("rerun", "fail")   # an at-job's payload on_interrupt (phase 3a S4; absent: the runner's default)
JOB_TIMEOUT_MAX = 720.0                # minutes: an at-job's payload timeout (as the runner_timeout_* settings)


def job_put(conn: sqlite3.Connection, job: object, *, actor: str, via: str) -> str:
    """Store an at-shim job (its spool file's object: id, at, cmd, cwd; optional on_interrupt
    (JOB_ON_INTERRUPT: what the runner does with a run of it a restart cut off) and timeout (minutes
    the run may take), phase 3a S4). Audited. -> 'inserted' | 'updated' | 'same'."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    if not isinstance(job, Mapping):
        raise ValueError("a job is a JSON object")
    jid, at, cmd, cwd = job.get("id"), job.get("at"), job.get("cmd"), job.get("cwd")
    if not isinstance(jid, str) or not re.match(r"^[A-Za-z0-9_-]{1,64}$", jid):
        raise ValueError(f"bad job id {jid!r}")
    if not isinstance(cmd, str) or not cmd or not isinstance(at, str):
        raise ValueError(f"job {jid}: needs at and cmd")
    if job.get("on_interrupt") is not None and job.get("on_interrupt") not in JOB_ON_INTERRUPT:
        raise ValueError(f"job {jid}: on_interrupt is one of {'|'.join(JOB_ON_INTERRUPT)}, got {job.get('on_interrupt')!r}")
    t = job.get("timeout")
    if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 < t <= JOB_TIMEOUT_MAX):
        raise ValueError(f"job {jid}: timeout is minutes in (0, {JOB_TIMEOUT_MAX:g}], got {t!r}")
    job_id, run_at, command = jid, store.telemetry_ts(at), cmd
    workdir = cwd if isinstance(cwd, str) else None
    payload = _state_json(dict(job))

    def run() -> str:
        with store.transaction(conn):
            before = store.get_job(conn, job_id)
            r = store.put_job(conn, job_id, run_at, command, workdir, payload, actor, via)
            if r != "same":
                store.add_audit(conn, actor, via, "job.put", "scheduled_job", job_id,
                                None if before is None else {"run_at": before["run_at"], "cmd": before["cmd"]},
                                {"run_at": run_at, "cmd": command})
        return r
    return store.retrying(run, conn)


def job_started(conn: sqlite3.Connection, job_id: str, *, actor: str, via: str, at: Optional[str] = None) -> bool:
    """Mark a pending job started (the at-shim claimed and ran it). Audited. -> changed."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)

    def run() -> bool:
        with store.transaction(conn):
            ok = store.mark_job_started(conn, job_id, actor, via, store.telemetry_ts(at) if at else None)
            if ok:
                store.add_audit(conn, actor, via, "job.started", "scheduled_job", job_id,
                                {"status": "pending"}, {"status": "started"})
        return ok
    return store.retrying(run, conn)


def own_session_add(conn: sqlite3.Connection, session_id: object, *, actor: str, via: str,
                    started_at: Optional[str] = None) -> bool:
    """A session id of data/own_sessions.txt into driven_sessions (kind 'own'), if it isn't
    there yet. Audited. -> added."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    if not isinstance(session_id, str) or not re.match(r"^[A-Za-z0-9-]{8,64}$", session_id):
        raise ValueError(f"bad session id {session_id!r}")
    sid = session_id

    def run() -> bool:
        with store.transaction(conn):
            if store.get_driven_session(conn, sid) is not None:
                return False
            row = store.upsert_driven_session(conn, sid, kind="own", started_at=started_at or store.now_iso())
            store.add_audit(conn, actor, via, "driven_session.add", "driven_session", sid, None, row)
        return True
    return store.retrying(run, conn)


# ---------------------------------------------------------------- the resident runner (phase 3a)
#
# runner.py's writes (docs/phase3a_plan.md §3.3): its job rows (runner_jobs), its run records
# (runner_runs: run_begin -> run_pid -> run_end), its own state (runner_state 'runner': boot,
# clean exit, drain; runner_state_put), the status snapshot (snapshot_put, S9(b)) and the retention
# prune (runner.prune). The run writes are
# plain functions like job_put (no perform(): one per run, not an owner's action), with the writer
# check, store.retrying and the §7.8 DB-error path (report_db_error, runner=True); the runner then
# fails (failstop) and exits. D-256: a run row carries its actor (runner:<job>) and via, and gets no
# audit_log row of its own (about 3,000 runs a day); what a run changes in work or state is audited
# by the handler's own actions.

RUN_STATUSES = ("running", "ok", "failed", "timeout", "interrupted", "skipped")
RUN_END_STATUSES = ("ok", "failed", "timeout", "interrupted")
RUN_ERROR_MAX = 2048            # characters of a run's error (a failed child's stderr: its tail)
RUN_RESULT_MAX = 16 * 1024      # characters of the handler's JSON result line
JOB_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
RUN_KEY_RE = re.compile(r"^[A-Za-z0-9_.:+-]{1,128}$")
BOOT_ID_RE = re.compile(r"^[0-9a-f]{8,64}$")
RUNNER_ACTOR = "runner"         # the runner's own writes (job rows, its state); a run's actor is runner:<job>
RUNNER_ROW = "runner"           # the runner_jobs row of the loop itself (its heartbeat), not a job


def _runner_write(conn: sqlite3.Connection, action_name: str, actor: str, params: Mapping[str, Any],
                  fn: Callable[[], _T]) -> _T:
    """fn() on the DB error path: retried when transient; a persistent failure is recorded in the
    fallback file (§7.8) and raised (store.DBError)."""
    try:
        return store.retrying(fn, conn)
    except store.DBError as e:
        if e.escalation is None:
            store.report_db_error(e, actor=actor, action=action_name, params=params, db_path=_db_path(conn),
                                  runner=True)
        raise


def _job_name(job: object) -> str:
    if not isinstance(job, str) or not JOB_NAME_RE.match(job):
        raise ValueError(f"bad runner job name {job!r}")
    return job


def _run_key(key: object) -> Optional[str]:
    if key is None:
        return None
    if not isinstance(key, str) or not RUN_KEY_RE.match(key):
        raise ValueError(f"bad run key {key!r}")
    return key


def runner_state_put(conn: sqlite3.Connection, entries: Mapping[str, Any], *, actor: str, via: str) -> None:
    """Set top-level entries of the runner's own state (runner_state 'runner'), keeping the others
    (a merge save on the rows as they are now; value None deletes the entry). Audited like every
    state save (runner_state.save)."""
    base = store.state_rows(conn, "runner")
    doc = state_unflatten("runner", base)
    for k, v in entries.items():
        if v is None:
            doc.pop(k, None)
        else:
            doc[k] = v
    state_save(conn, "runner", doc, base=base, actor=actor, via=via)


def context_sizes_note(conn: sqlite3.Connection, pairs: Mapping[str, Mapping[str, int]], *, actor: str,
                       via: str) -> dict[str, dict[str, int]]:
    """Merge what was seen per model and Claude Code version (compact_timing.SizeTally) into what is remembered:
    "high" only grows, "auto" only falls, so the same transcript may be read twice. -> the entries that changed
    (audited; none: nothing is written)."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    changed: dict[str, dict[str, int]] = {}
    with store.transaction(conn):
        old = state_unflatten("context_sizes", store.state_rows(conn, "context_sizes"))["pairs"]
        for key, new in pairs.items():
            was = old.get(key, {})
            now = {"high": max(new["high"], was.get("high", 0))}
            autos = [d["auto"] for d in (new, was) if "auto" in d]
            if autos:
                now["auto"] = min(autos)
            if now != was:
                changed[key] = now
                store.state_set(conn, "context_sizes", _state_json(["pairs", key]), _state_json(now), actor, via)
        if changed:
            store.add_audit(conn, actor, via, "runner_state.save", "runner_state", "context_sizes",
                            {k: old.get(k) for k in changed}, changed)
    return changed


def runner_state_get(conn: sqlite3.Connection) -> dict[str, Any]:
    return state_unflatten("runner", store.state_rows(conn, "runner"))


def runner_drain(conn: sqlite3.Connection) -> Optional[dict[str, Any]]:
    """The drain in force (`runner.py drain`: no new run that acts on a session), else None:
    the runner state's "drain" entry while its `until` is in the future."""
    d = runner_state_get(conn).get("drain")
    if not isinstance(d, dict) or not isinstance(d.get("until"), str):
        return None
    until = store.parse_iso(d["until"])
    return dict(d) if until is not None and until > store._utcnow() else None


def runner_job_set(conn: sqlite3.Connection, name: str, *, actor: str, via: str, **fields: Any) -> store.Row:
    """Create the job's runner_jobs row or update its fields (store.RUNNER_JOB_FIELDS). -> the row."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    job = RUNNER_ROW if name == RUNNER_ROW else _job_name(name)

    def run() -> store.Row:
        with store.transaction(conn):
            return store.put_runner_job(conn, job, fields)
    return _runner_write(conn, "runner_job.set", actor, dict(fields, name=job), run)


SNAPSHOT_SECTION_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SNAPSHOT_MAX = 64 * 1024        # bytes of one section's payload JSON (docs/phase6c_plan.md §3.3)


def snapshot_put(conn: sqlite3.Connection, sections: Mapping[str, Mapping[str, Any]], *, builder: int,
                 actor: str, via: str, account_id: str = store.DEFAULT_ACCOUNT,
                 computed_at: str | None = None) -> None:
    """Replace the status snapshot's rows (status_snapshot, S9(b)): `sections` = {name: {"payload":
    JSON object} | {"error": text}}, all in one transaction. A section that cannot be built is an
    error row (shown, never dropped); a payload over SNAPSHOT_MAX is refused (ValueError: the caller
    makes it an error section). Runner rows like run_begin: actor and via, no audit_log row (D-154,
    D-256: one write a minute would be 1,440 audit rows a day for a value that is replaced)."""
    _check_writer(actor, via, account_id)
    if not actor.startswith("runner"):
        raise PermissionError("the status snapshot is written by runner actors only")
    if not isinstance(builder, int) or isinstance(builder, bool) or builder < 1:
        raise ValueError(f"bad snapshot builder version {builder!r}")
    at = computed_at if computed_at is not None else store.now_iso()
    rows: list[tuple[str, str, str | None, str | None]] = []
    for name, sec in sections.items():
        if not SNAPSHOT_SECTION_RE.match(name):
            raise ValueError(f"bad snapshot section name {name!r}")
        if "error" in sec:
            if "payload" in sec:
                raise ValueError(f"snapshot section {name}: a payload and an error")
            rows.append((name, "error", None, _short(sec["error"], "snapshot error", RUN_ERROR_MAX)))
            continue
        payload = sec.get("payload")
        if not isinstance(payload, dict):
            raise ValueError(f"snapshot section {name}: the payload is a JSON object")
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        if len(text.encode("utf-8")) > SNAPSHOT_MAX:
            raise ValueError(f"snapshot section {name}: {len(text)} characters over the {SNAPSHOT_MAX} byte cap")
        rows.append((name, "ok", text, None))

    def run() -> None:
        with store.transaction(conn):
            for name, state, text, err in rows:
                store.put_snapshot(conn, name, account_id, state=state, payload=text, error=err, builder=builder,
                                   computed_at=at)
    _runner_write(conn, "snapshot.put", actor, {"sections": sorted(sections)}, run)


HOST_CHECK_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
HOST_CHECK_STATUSES = ("ok", "warn", "fail", "skip")
HOST_CHECK_TEXT_MAX = 1500      # characters of a check's detail / fix hint


def hostcheck_put(conn: sqlite3.Connection, results: Sequence[Mapping[str, Any]], *, actor: str, via: str,
                  ran_at: str | None = None) -> dict[str, str | None]:
    """Replace the host checks' rows (host_checks, phase 5b K6): each result is {name, status ok|warn|fail|skip,
    detail, fix, duration_ms, kit_version, blocking}, all in one transaction. Runner rows like snapshot_put
    (actor and via, or the `afclaude host check` CLI; no audit_log row: an hourly run plus one per window start would be a dozen rows each for
    values that are replaced; the run's app_log line is the history, D-256). -> {name: when the check's current
    episode was alerted (None: not yet; a new status is a new episode, a skip keeps the one it interrupts)}, which the caller reads to alert once per
    episode (hostcheck_alerted marks it, whoever wrote the row: a fail the CLI recorded first is still alerted)."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    if not (actor.startswith("runner") or via == "cli"):
        raise PermissionError("the host checks are written by runner actors and the `host check` CLI only")
    at = ran_at if ran_at is not None else store.now_iso()
    rows: list[dict[str, Any]] = []
    for r in results:
        name = r.get("name")
        if not isinstance(name, str) or not HOST_CHECK_NAME_RE.match(name):
            raise ValueError(f"bad host check name {name!r}")
        status = r.get("status")
        if status not in HOST_CHECK_STATUSES:
            raise ValueError(f"host check {name}: bad status {status!r}")
        kit = r.get("kit_version")
        if kit is not None and not isinstance(kit, str):
            raise ValueError(f"host check {name}: bad kit version {kit!r}")
        duration = r.get("duration_ms", 0)
        if isinstance(duration, bool) or not isinstance(duration, int) or duration < 0:
            raise ValueError(f"host check {name}: bad duration {duration!r}")
        rows.append({"name": name, "status": status, "detail": str(_short(r.get("detail") or "", "detail", HOST_CHECK_TEXT_MAX, required=False) or ""),
                     "fix": str(_short(r.get("fix") or "", "fix", HOST_CHECK_TEXT_MAX, required=False) or ""),
                     "duration_ms": duration, "kit_version": kit, "blocking": bool(r.get("blocking"))})

    def run() -> dict[str, str | None]:
        alerted: dict[str, str | None] = {}
        with store.transaction(conn):
            for row in rows:
                alerted[row["name"]] = store.put_host_check(conn, ran_at=at, **row)
        return alerted
    return _runner_write(conn, "hostcheck.put", actor, {"checks": [r["name"] for r in rows]}, run)


def hostcheck_alerted(conn: sqlite3.Connection, names: Sequence[str], *, actor: str, via: str) -> None:
    """Mark the current fail episodes of these host checks as alerted (hostcheck.report_failures, after the alert;
    runner actors only, no audit_log row like hostcheck_put)."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    if not actor.startswith("runner"):
        raise PermissionError("host check alerts are marked by runner actors only")
    for name in names:
        if not isinstance(name, str) or not HOST_CHECK_NAME_RE.match(name):
            raise ValueError(f"bad host check name {name!r}")
    at = store.now_iso()

    def run() -> None:
        with store.transaction(conn):
            store.mark_host_checks_alerted(conn, list(names), at)
    _runner_write(conn, "hostcheck.alerted", actor, {"checks": list(names)}, run)


def run_begin(conn: sqlite3.Connection, *, boot_id: str, job: str, key: Optional[str], timeout_s: Optional[float],
              actor: str, via: str, session: bool = False, rerun: bool = True,
              skipped: Optional[str] = None, claim: Optional[str] = None) -> tuple[Optional[int], Optional[str]]:
    """Record a run start ('running'), or with `skipped` (the reason) a run that was not started
    ('skipped', finished). In one transaction with the checks: a keyed run that ran before is
    refused (UNIQUE (job, key): any row that was not interrupted; with rerun=False, for a job whose
    interrupted run must never run again, any row at all), and so is a run that acts on a session
    (`session`) while a drain is in force. claim: the id of the pending scheduled job (an at-job,
    phase 3a S4) this run claims in the same transaction (marked started, audited as job.started,
    as the at-shim's claim); one claimed elsewhere already (`at --run-due`) is refused, so a job
    never runs twice and a refused run never leaves its job claimed but not run.
    -> (run id, None) or (None, why not)."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    name, k = _job_name(job), _run_key(key)
    if not isinstance(boot_id, str) or not BOOT_ID_RE.match(boot_id):
        raise ValueError(f"bad boot id {boot_id!r}")
    why = None if skipped is None else _short(skipped, "skip reason", RUN_ERROR_MAX)
    if claim is not None and (why is not None or not isinstance(claim, str)):
        raise ValueError("a run claims a scheduled job (its id) only when it starts")

    def run() -> tuple[Optional[int], Optional[str]]:
        with store.transaction(conn):
            if k is not None:
                done = [r for r in store.key_runs(conn, name, k) if not rerun or r["status"] != "interrupted"]
                if done:
                    return None, f"{name} {k} ran before (run {done[0]['id']}, {done[0]['status']})"
            if session and why is None:
                d = runner_drain(conn)
                if d is not None:
                    return None, f"drained until {d['until']}"
            if claim is not None:
                if not store.mark_job_started(conn, claim, actor, via):
                    j = store.get_job(conn, claim)
                    return None, (f"scheduled job {claim} is unknown" if j is None else
                                  f"scheduled job {claim} was claimed already ({j['status']} {j['started_at']})")
                store.add_audit(conn, actor, via, "job.started", "scheduled_job", claim,
                                {"status": "pending"}, {"status": "started"})
            status = "running" if why is None else "skipped"
            return store.insert_run(conn, boot_id, name, k, status, timeout_s, actor, via, why), None
    return _runner_write(conn, "run.begin", actor, {"job": name, "key": k, "boot_id": boot_id, "claim": claim}, run)


def run_pid(conn: sqlite3.Connection, run_id: int, pid: int, *, actor: str, via: str) -> bool:
    """The running run's child pid (its process group). -> False: it is not running."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)

    def run() -> bool:
        with store.transaction(conn):
            return store.set_run_pid(conn, int(run_id), int(pid))
    return _runner_write(conn, "run.pid", actor, {"run_id": run_id, "pid": pid}, run)


def run_end(conn: sqlite3.Connection, run_id: int, status: str, *, actor: str, via: str,
            result: Optional[str] = None, error: Optional[str] = None) -> bool:
    """running -> status (RUN_END_STATUSES), with the handler's JSON result line and the error
    (its tail is kept: RUN_ERROR_MAX). -> False: the run was not running (nothing changed)."""
    _check_writer(actor, via, store.DEFAULT_ACCOUNT)
    if status not in RUN_END_STATUSES:
        raise ValueError(f"a run ends as one of {'|'.join(RUN_END_STATUSES)}, got {status!r}")
    if result is not None:
        if not isinstance(result, str) or len(result) > RUN_RESULT_MAX:
            raise ValueError(f"a run result is a JSON text of at most {RUN_RESULT_MAX} characters")
        json.loads(result)
    err = None if error is None else str(error)[-RUN_ERROR_MAX:]

    def run() -> bool:
        with store.transaction(conn):
            return store.finish_run(conn, int(run_id), status, result, err)
    return _runner_write(conn, "run.end", actor, {"run_id": run_id, "status": status}, run)


def runner_runs_cutoff(conn: sqlite3.Connection) -> str:
    """Runs started before this (ISO) are due for deletion (runner_runs_retention_days)."""
    return _iso(store._utcnow() - timedelta(days=get_setting(conn, "runner_runs_retention_days")))


@action("runner.prune", "runner_runs")
def runner_prune(conn: sqlite3.Connection, ctx: Ctx, batch_size: Any = 1000) -> Result:
    """The runner's daily retention prune of its run records (runner_runs_retention_days; the
    runner's prune_runs job), through the one gated path (store.prune_runner_runs). Always one
    audit row with the count, as log.prune (a daily trail either way)."""
    _runner_only(ctx, "runner.prune")
    cutoff = runner_runs_cutoff(conn)
    deleted = store.prune_runner_runs(conn, cutoff, batch_size=_check_batch_size(batch_size))
    after = {"deleted": deleted, "cutoff": cutoff}
    return Result(after, "runner_runs", None, after, changed=True)
