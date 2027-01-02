"""History (docs/phase6c_plan.md §4.13, §5 S13; D-620): the audit log, only the items the caller may see.

A change counts only for who may read the thing now and already could when it happened ("by monitoring for
changes"): an owner sees all; anyone else a project's item from the start of their earliest grant still held on that
project (every project it touches), an install-wide decision from their earliest grant at all, and another's role
grant, as a manager, from when they became manager there. Their own account's items and grants are not cut by time.

Who may read the thing is decided by the rule that guards reading it: a project's things
(and the project itself) need a role on that project (Call.visible_projects, the check every project endpoint
uses), global settings and everything install-wide are the owner's (D-149), an account's sign-in data is the
person's own (GET /account) or the owner's, a role grant is its project's managers' (D-192), the person's and the
owner's, and an install-wide decision is readable by everyone with a role (actions.read_filter, public_global).
Which project a row touches is resolved by the permission matrix's own resolvers (permissions.SCOPES). A target
type without a rule here is the owner's (and test_dashboard_page_history fails on it). A refused write is not a
change: the owner's. What a visible row says, and its old and new value, is history_words.py's (an allow-list);
machinery rows are hidden from everyone. Undo comes with phase 7b.

Paging and search run over the visible items only, so neither a count nor a match tells of a hidden one. A request
looks at no more than LOOK rows, visible or not (so where it stops says nothing about them) and says when it stopped
early; the next request goes on from there.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from typing import Any, Final, Literal

from pydantic import Field
from starlette.concurrency import run_in_threadpool

import permissions
import roles
import store
from dashboard import read_views
from dashboard.pages import history_words
from dashboard.api_types import Model, PageParams
from dashboard.routes import Call, Endpoint, Reply, Visibility, role_allows

Reader = Literal["project", "decision", "grant", "account", "owner"]
# audit_log.target_type -> who reads it
READERS: Final[dict[str, Reader]] = {
    **{t: "project" for t in ("task", "project", "doc", "notice", "proposal", "refusal", "inbox", "handoff",
                              "prompt_var", "agent_run", "request")},
    "decision": "decision",
    "grant": "grant",
    **{t: "account" for t in ("user", "passkey", "auth_session", "put_away")},      # put_away: D-635
    **{t: "owner" for t in (
        "setting", "rule", "session", "install", "models", "backup", "prompt", "prompt_defaults", "sprint",
        "driven_session", "start_insert", "auth_challenge", "auth_failure", "setup_code", "machine_registration",
        "machine_token", "mds_list", "typed_message", "user_model", "cost_model", "usage_correction", "app_log",
        "picture", "file", "runner_runs", "scheduled_job", "runner_state", "health_check", "colors", "preference")},
}
SCAN = 500                                        # rows read at a time while filling a page
LOOK = 20_000                                     # rows one request looks at, at most


class HistoryParams(PageParams):
    q: str | None = Field(default=None, max_length=200)     # every word must be somewhere in the item


class HistoryActor(Model):
    kind: Literal["person", "chat", "app"]
    name: str


class HistoryProject(Model):
    id: int
    name: str
    color: str
    highlighted: bool                               # D-503; nothing stores a mark before 7a


class HistoryItem(Model):
    id: int
    at: str
    actor: HistoryActor
    project: HistoryProject | None
    say: str                                        # one plain sentence (history_words.py)
    before: str | None                              # the old and the new value, both or neither
    after: str | None
    secret: bool                                    # the change is of a secret: only that it happened


class HistoryResponse(Model):
    items: list[HistoryItem]
    next_before: int | None
    stopped: bool                                   # looked at LOOK rows: older ones were not searched yet


def _by_then(since: str | None, row: store.Row) -> bool:
    """Had the access begun when the row was written? (now_iso strings compare in time order.)"""
    return since is not None and since <= str(row["ts"])


class _Judge:
    """One request's reading rights over audit rows."""

    def __init__(self, conn: sqlite3.Connection, user_id: int, visibility: Visibility) -> None:
        self.conn, self.user_id, self.visibility = conn, user_id, visibility
        self._names: dict[str, HistoryActor] = {}
        self._labels: dict[int, str] = {}
        self._projects: dict[int, HistoryProject | None] = {}
        self._now: dict[tuple[str, str], list[int | None] | None] = {}
        self.cut: int | None = None                  # where items() stopped early
        self._grants = store.list_grants(conn, user_id)
        self._managed: dict[int, str | None] = {}

    def _held_since(self, project_id: int | None) -> str | None:
        """When the caller's earliest grant on the project (None: on anything) still held began."""
        return min((str(g["created_at"]) for g in self._grants
                    if project_id is None or g["project_id"] == project_id), default=None)

    def _manager_since(self, project_id: int) -> str | None:
        """When the caller became manager there, by the earliest manager grant still held. grant.set and
        grant.sync_groups change a level in place, so a later promotion is its audit row, not the grant's
        created_at."""
        if project_id not in self._managed:
            starts = []
            for g in self._grants:
                if g["project_id"] != project_id or g["level"] != "manager":
                    continue
                by_hand = [str(a["ts"]) for a in store.audit_log(self.conn, -1, "grant", g["id"])
                           if a["action"] == "grant.set" and a["before"] is not None
                           and a["before"].get("level") != "manager"
                           and (a["after"] or {}).get("level") == "manager"]
                by_group = [str(a["ts"]) for a in store.audit_log(self.conn, -1, "grant", self.user_id)
                            if a["action"] == "grant.sync_groups" and g["id"] in (a["after"] or {}).get("raised", [])]
                raised = max(by_hand + by_group, default=None)
                starts.append(raised or str(g["created_at"]))
            self._managed[project_id] = min(starts, default=None)
        return self._managed[project_id]

    def project_of(self, row: store.Row) -> tuple[bool, HistoryProject | None]:
        """-> (may see, the project to show)."""
        owner = self.visibility.all_projects
        kind = READERS.get(str(row["target_type"]), "owner")
        after = row["after"] if isinstance(row["after"], dict) else {}
        before = row["before"] if isinstance(row["before"], dict) else {}
        if "refused" in after:
            kind = "owner"
        touched = self._touched(row, kind, before, after)
        shown = next((p for p in (self._project(i) for i in touched if i is not None) if p is not None), None)
        if owner:
            return True, shown
        if kind == "account":
            return self._account_of(row, before, after) == self.user_id, None
        if kind == "grant":
            if after.get("user_id", before.get("user_id")) == self.user_id:
                return True, shown
            return bool(touched) and all(
                i is not None and role_allows(self.visibility.role_on(i), "manager")
                and _by_then(self._manager_since(i), row) for i in touched), shown
        if kind in ("project", "decision"):
            # every project the change touches (a task or decision moved between two) has to be readable
            return bool(touched) and all(
                (role_allows(self.visibility.role_on(i), "viewer") if i is not None else kind == "decision")
                and _by_then(self._held_since(i), row) for i in touched), shown
        return False, None

    def _touched(self, row: store.Row, kind: Reader, before: dict[str, Any], after: dict[str, Any]) -> list[int | None]:
        """The projects a change touches (None in it = install-wide); empty = not known."""
        if kind not in ("project", "decision", "grant"):
            return []
        found: list[int | None] = [d["project_id"] for d in (before, after) if "project_id" in d]
        target, ttype = str(row["target_id"]), str(row["target_type"])
        found += self._where(ttype, target, after or before)
        return list(dict.fromkeys(found))

    def _where(self, ttype: str, target: str, doc: dict[str, Any]) -> list[int | None]:
        """_current, once for each thing (a request's answer depends on the row, so not that one)."""
        key = (ttype, target)
        if ttype == "request" or key not in self._now:
            try:
                now: list[int | None] | None = self._current(ttype, target, doc)
            except (permissions.Unresolved, store.NotFound, ValueError):
                now = None                          # gone or unreadable: only what the row itself says
            self._now[key] = now
        return self._now[key] or []

    def _current(self, ttype: str, target: str, doc: dict[str, Any]) -> list[int | None]:
        """Where the changed thing is now, by the permission matrix's resolvers."""
        conn = self.conn
        if ttype == "project":
            return [int(target)]
        if ttype == "task":
            return list(permissions.SCOPES["task"](conn, {"task_id": int(target)}))
        if ttype == "decision":
            return list(permissions.SCOPES["decision"](conn, {"decision": target}))
        if ttype == "proposal":
            return list(permissions.SCOPES["proposal"](conn, {"proposal_id": int(target)}))
        if ttype == "refusal":
            return list(permissions.SCOPES["refusal"](conn, {"cause_id": int(target)}))
        if ttype == "notice":
            return list(permissions.SCOPES["notice"](conn, {"notice_id": int(target)}))
        if ttype == "inbox":
            return list(permissions.SCOPES["inbox_message"](conn, {"message_id": int(target)}))
        if ttype == "request" and "kind" in doc:          # without it the row only has what it says
            return list(permissions.SCOPES["request"](conn, doc))
        if ttype == "prompt_var":
            return [int(target.partition(":")[0])]
        if ttype == "doc":
            name = target.partition("/")[0]
            project = store.get_project(conn, name, nearest=False) if name else None
            return [] if project is None else [int(project["id"])]
        if ttype == "handoff":
            row = store.get_handoff(conn, int(target))
            return [] if row is None else [row["project_id"]]
        if ttype == "agent_run":
            row = store.get_agent_run(conn, int(target))
            return [] if row is None else [row["project_id"]]
        return []

    def _project(self, project_id: int) -> HistoryProject | None:
        if project_id not in self._projects:
            row = store.get_project(self.conn, project_id)
            self._projects[project_id] = None if row is None else HistoryProject(
                id=project_id, name=str(row["name"]), color=read_views.project_color(row, self.visibility), highlighted=False)
        return self._projects[project_id]

    def _account_of(self, row: store.Row, before: dict[str, Any], after: dict[str, Any]) -> int | None:
        """The user an account row belongs to; None = not known (owner only)."""
        for d in (after, before):
            if isinstance(d.get("user_id"), int):
                return int(d["user_id"])
        target = str(row["target_id"])
        if not target.isdigit() or row["target_type"] == "put_away":      # its target is the thing, not a user
            return None
        if row["target_type"] == "user":
            return int(target)
        return store.row_user_id(self.conn, "passkeys" if row["target_type"] == "passkey" else "auth_sessions",
                                 int(target))

    def label(self, user_id: int) -> str:
        if user_id not in self._labels:
            user = store.get_user(self.conn, user_id)
            self._labels[user_id] = f"user {user_id}" if user is None else str(user["label"])
        return self._labels[user_id]

    def actor(self, actor: str) -> HistoryActor:
        if actor not in self._names:
            who = roles.parse_actor(actor)
            if who.user_id is not None:
                self._names[actor] = HistoryActor(kind="person" if who.kind == "user" else "chat",
                                                  name=history_words.clean(self.label(who.user_id), 60))
            elif who.kind in ("task-manager", "agent"):
                self._names[actor] = HistoryActor(
                    kind="chat", name="Task-manager chat" if who.kind == "task-manager" else "Claude chat")
            elif who.kind == "host":
                self._names[actor] = HistoryActor(kind="person", name="The server's own command")
            else:
                self._names[actor] = HistoryActor(kind="app", name="AFClaude")
        return self._names[actor]

    def items(self, before: int | None, q: str | None) -> Iterator[HistoryItem]:
        """The visible items that match, newest first; `cut` is set when older rows were left unlooked at."""
        words = (q or "").lower().split()
        looked = 0
        while True:
            rows = store.audit_before(self.conn, before, min(SCAN, LOOK - looked))
            for row in rows:
                item = self.item(row)
                if item is None:
                    continue
                text = " ".join((item.say, item.actor.name, item.project.name if item.project else "",
                                 item.before or "", item.after or "")).lower()
                if all(word in text for word in words):
                    yield item
            looked += len(rows)
            if not rows:
                return
            before = rows[-1]["id"]
            if looked >= LOOK:
                if store.audit_before(self.conn, before, 1):
                    self.cut = before
                return

    def item(self, row: store.Row) -> HistoryItem | None:
        """The row as the caller reads it; None: hidden from everyone, or not theirs to see."""
        action = str(row["action"])
        if not history_words.shown(action):
            return None
        seen, project = self.project_of(row)
        if not seen:
            return None
        before = row["before"] if isinstance(row["before"], dict) else {}
        after = row["after"] if isinstance(row["after"], dict) else {}
        said = history_words.word(action, str(row["target_id"]), before, after, self.label)
        return HistoryItem(id=row["id"], at=row["ts"], actor=self.actor(str(row["actor"])), project=project,
                           say=said.say, before=said.before, after=said.after, secret=said.secret)


def read_history(conn: sqlite3.Connection, user_id: int, visibility: Visibility, params: HistoryParams) -> HistoryResponse:
    judge = _Judge(conn, user_id, visibility)
    found: list[HistoryItem] = []
    for item in judge.items(params.before, params.q):
        found.append(item)
        if len(found) > params.limit:               # one more: there is a next page
            break
    shown = found[:params.limit]
    if len(found) > params.limit:
        return HistoryResponse(items=shown, next_before=shown[-1].id, stopped=False)
    return HistoryResponse(items=shown, next_before=judge.cut, stopped=judge.cut is not None)


async def history(call: Call) -> Reply:
    params = call.typed_params(HistoryParams)
    principal = call.principal
    if principal is None:
        raise RuntimeError("history without a signed-in principal")
    visibility = await call.visible_projects()

    def read() -> HistoryResponse:
        conn = store.connect(call.ctx.db_path)
        try:
            return read_history(conn, principal.user_id, visibility, params)
        finally:
            conn.close()

    return Reply(await run_in_threadpool(read))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("history", "GET", "/api/v1/history", "session", None, HistoryResponse, history,
             "What changed, newest first: only what the caller may read. `q` searches those.",
             role="viewer", params=HistoryParams),
)
