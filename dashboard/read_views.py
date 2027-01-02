"""The reads two or more dashboard pages share (docs/phase6c_plan.md §3.4, §3.5; step S3): project references,
phases with subtasks and ETA, order and lineup, message threads, what waits "for you", and the problems (pause,
Claude login, backup, runner) with the status snapshot's sections.

Read only, and filtered by the reader's grants (§3.6): every function takes a `Reader` (routes.Visibility is one),
a list holds what that reader may see, and one project asked for without a grant is a 404, never a hint that it
exists. No writer, runner, keep-alive or model module is imported (design §4; test_dashboard_read_views walks the
imports): what such a module computes comes from the status snapshot, and what one owns is read from its rows here,
with a test that compares the two."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol

import owner_words
import permissions
import pictures
import roles
import store
from dashboard.errors import ApiError

log = logging.getLogger("afclaude.web")


class Reader(Protocol):
    """Who reads: routes.Visibility."""

    def role_on(self, project_id: int | None) -> roles.Role | None:
        """None = no access; `project_id` None (no project): owners only."""

    def own_color(self, project_id: int) -> str | None:
        """The reader's own colour for it; None: the one for everyone."""


def sees(reader: Reader, project_id: int | None) -> bool:
    return reader.role_on(project_id) is not None


def can_write(reader: Reader, project_id: int | None) -> bool:
    """May answer and send messages there: editor and above; a viewer only reads (D-196)."""
    role = reader.role_on(project_id)
    return role is not None and roles.ROLE_RANK[role] >= roles.ROLE_RANK["editor"]


def can_manage(reader: Reader, project_id: int | None) -> bool:
    """May run the project (rename, describe, take suggestions, D-334): its managers and owners."""
    role = reader.role_on(project_id)
    return role is not None and roles.ROLE_RANK[role] >= roles.ROLE_RANK["manager"]


def is_owner(reader: Reader) -> bool:
    return reader.role_on(None) == "owner"


def may_change_decision(reader: Reader, project_id: int | None) -> bool:
    """May change, undo and say something under a decision of `project_id` (D-735): who may write there; one for
    all projects (None) only an owner."""
    return is_owner(reader) if project_id is None else can_write(reader, project_id)


def not_found() -> ApiError:
    return ApiError(404, "not_found", "not found")


# ---- projects -----------------------------------------------------------------------------------

# a project without a colour of its own (projects.color) gets one by its id
PALETTE = ("#19838f", "#9c585f", "#8885e1", "#8a8b2d", "#c2568f", "#4a7fc1", "#b06a2f", "#4f8f5b")


@dataclass(frozen=True)
class ProjectRef:
    id: int
    name: str
    color: str
    highlighted: bool       # D-503; nothing stores a mark before 7a
    can_write: bool
    can_manage: bool


def project_color(row: Mapping[str, Any], reader: Reader | None = None) -> str:
    """The colour this reader sees: their own (D-472), else the project's for everyone, else the palette's one for
    it. The one place that decides it; without a `reader`, the colour for everyone."""
    pid = int(row["id"])
    own = None if reader is None else reader.own_color(pid)
    return str(own or row["color"] or PALETTE[pid % len(PALETTE)])


def _ref(row: Mapping[str, Any], reader: Reader) -> ProjectRef:
    pid = int(row["id"])
    return ProjectRef(pid, str(row["name"]), project_color(row, reader), False, can_write(reader, pid),
                      can_manage(reader, pid))


def projects(conn: sqlite3.Connection, reader: Reader) -> list[ProjectRef]:
    """The reader's projects by rank."""
    return [_ref(row, reader) for row in store.list_projects(conn) if sees(reader, int(row["id"]))]


def project_ref(conn: sqlite3.Connection, reader: Reader, project_id: int) -> ProjectRef:
    """One project; 404 both for none and for one the reader has no grant on."""
    found = next((p for p in projects(conn, reader) if p.id == project_id), None)
    if found is None:
        raise not_found()
    return found


# ---- which project an item belongs to, so who may see it (§3.6) ---------------------------------
# One place for the rule: the pictures, the threads and the "for you" count all go by it.

def _one(conn: sqlite3.Connection, sql: str, key: object) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute(sql, (key,)).fetchone()
    if row is None:
        raise not_found()
    return row


def question_project(conn: sqlite3.Connection, question_id: int) -> int | None:
    q = _one(conn, "SELECT project_id, decision_id FROM tasks WHERE id=?", question_id)
    return asked_of(conn, q)


def asked_of(conn: sqlite3.Connection, task: Mapping[str, Any] | sqlite3.Row) -> int | None:
    """The project whose people a question is put to. A proposal (a change to a decision) belongs to that
    decision's project (D-735); None (owners only) for one of all projects."""
    if task["decision_id"] is None:
        project: int | None = task["project_id"]
    else:
        entry = store.get_decision_entry(conn, task["decision_id"])
        project = None if entry is None else entry["project_id"]
    return project


def notice_project(conn: sqlite3.Connection, notice_id: int) -> int | None:
    project: int | None = _one(conn, "SELECT project_id FROM notices WHERE id=?", notice_id)["project_id"]
    return project


def message_projects(conn: sqlite3.Connection, message_id: int) -> tuple[int | None, ...]:
    """The projects a message belongs to, never empty; None: owners only. It goes by what its thread is about (a
    notice, a question); one about neither is its task-manager's: every project of a chat that runs several (rank
    order), and AFClaude's own where its chat is no project's. Only who may see all of them sees it."""
    message = _one(conn, "SELECT id, parent_id, question_id, session_id FROM inbox_messages WHERE id=?", message_id)
    root = _one(conn, "SELECT notice_id, question_id, decision_id FROM inbox_messages WHERE id=?",
                message["parent_id"] or message["id"])
    if root["notice_id"] is not None:
        return (notice_project(conn, root["notice_id"]),)
    question = message["question_id"] or root["question_id"]
    if question is not None:
        return (question_project(conn, question),)
    of_chat = store.session_projects(conn, message["session_id"])               # the rule the actions go by
    if root["decision_id"] is not None:     # X3: a chat that is no project's any more shows it to owners only
        return tuple(of_chat) or (None,)
    return tuple(of_chat) or (permissions.afclaude_project_id(conn),)


def message_project(conn: sqlite3.Connection, message_id: int) -> int | None:
    """The project a message is listed under: the first of message_projects."""
    return message_projects(conn, message_id)[0]


def sees_message(conn: sqlite3.Connection, reader: Reader, message_id: int) -> bool:
    return all(sees(reader, p) for p in message_projects(conn, message_id))


# ---- questions and message threads --------------------------------------------------------------

@dataclass(frozen=True)
class Question:
    """A task waiting for an answer: a question, or a stage blocked on one. `project_id` None: owners only."""
    row: Mapping[str, Any]          # store's task row
    project_id: int | None


def open_questions(conn: sqlite3.Connection, reader: Reader) -> list[Question]:
    """What waits for an answer and the reader may see, oldest first. One an agent blocked is not here until its
    task-manager forwards it (phase 5a A4)."""
    out: list[Question] = []
    for row in store.list_tasks(conn, status="blocked"):
        if row["blocked_by"] and not row["forwarded_at"]:
            continue
        project = asked_of(conn, row)
        if sees(reader, project):
            out.append(Question(row, project))
    return sorted(out, key=lambda q: int(q.row["id"]))


@dataclass(frozen=True)
class Thread:
    """A message thread with a card of its own (store.inbox_threads; a reply thread on a notice that is still up
    belongs under the notice instead)."""
    root_id: int
    project_id: int | None
    messages: Sequence[Mapping[str, Any]]       # store's inbox rows, the first message first
    needs_you: bool                             # the last reply asks for an answer (D-324)
    can_write: bool


def needs_answer(messages: Sequence[Mapping[str, Any]]) -> bool:
    """D-324, as inbox.thread_needs_input says it (a test compares them): the latest reply asks for input and
    nothing was written since."""
    replies = [m for m in messages if m["answered_at"]]
    if not replies:
        return False
    last = max(replies, key=lambda m: str(m["answered_at"]))
    return bool(last["needs_input"]) and all(m["created_at"] <= last["answered_at"] for m in messages if m is not last)


def newer_than(conn: sqlite3.Connection, reader: Reader, user_id: int, rows: Iterable[Mapping[str, Any]],
               seen_at: str) -> bool:
    """D-636: of `rows`, something the reader may see is newer than what the user had seen when they put it away:
    a reply of the task-manager, or a message of anyone but them."""
    seen = store.parse_iso(seen_at)
    if seen is None:
        return False
    for m in rows:
        if not sees_message(conn, reader, m["id"]):
            continue
        stamps = [r["at"] for r in store.inbox_replies(m)]
        if m["created_by"] != f"user:{user_id}":
            stamps.append(m["created_at"])
        if any((at := store.parse_iso(str(s))) is not None and at > seen for s in stamps):
            return True
    return False


WAITING = ("pending", "delivered", "noted", "error")    # a message without a card that the page still shows


def threads(conn: sqlite3.Connection, reader: Reader, user_id: int | None = None) -> list[Thread]:
    """The threads the reader may see, oldest first: the cards (store.inbox_threads) and the messages still on
    their way, kept for later or failed, which the page shows as such (D-246, D-250, D-378). Every message of one
    must be theirs to see: an answer to another project's question inside a thread hides the thread from who can't
    see that project. `user_id`: without what this user put away, unless something newer came (D-731)."""
    under_notice = {root["id"] for n in store.list_notices(conn)
                    if (root := store.inbox_notice_root(conn, n["id"])) is not None}
    found = store.inbox_threads(conn)
    carded = {rows[0]["id"] for rows in found}
    found += [[m] for m in store.list_inbox(conn, WAITING, limit=200)
              if m["parent_id"] is None and m["dismissed_at"] is None and m["id"] not in carded]
    away = {} if user_id is None else store.inbox_put_away(conn, user_id)
    out: list[Thread] = []
    for rows in sorted(found, key=lambda r: int(r[0]["id"])):
        root = rows[0]
        if root["id"] in under_notice or root["origin"] in (store.PROPOSAL_ORIGIN, store.DESCRIPTION_ORIGIN):
            continue
        mark = away.get(int(root["id"]))
        if mark is not None and user_id is not None and not newer_than(conn, reader, user_id, rows, mark["seen_at"]):
            continue
        owners = [p for m in rows for p in message_projects(conn, m["id"])]
        if not all(sees(reader, p) for p in owners):
            continue
        out.append(Thread(int(root["id"]), owners[0], rows, needs_answer(rows),
                          all(can_write(reader, p) for p in owners) and _may_go_on(conn, reader, root["decision_id"])))
    return out


def _may_go_on(conn: sqlite3.Connection, reader: Reader, about: str | None) -> bool:
    """Whether inbox.post takes a follow-up in a thread about the decision `about` (X3): only from who may change
    that one, and none once it is gone. None: a thread about no decision."""
    if about is None:
        return True
    if about.startswith("new:"):
        return may_change_decision(reader, None if about == "new:all" else int(about[4:]))
    entry = store.get_decision_entry(conn, about)
    return entry is not None and may_change_decision(reader, entry["project_id"])


def for_you(conn: sqlite3.Connection, reader: Reader, user_id: int | None = None) -> int:
    """The inbox badge (views/types.ts inboxCount): the questions and proposals the reader may settle and the
    threads waiting for their reply. Notices need nothing and don't count."""
    return (sum(can_write(reader, q.project_id) for q in open_questions(conn, reader))
            + sum(t.needs_you and t.can_write for t in threads(conn, reader, user_id)))


CHAT_RESET_HOURS = 5.0          # actions' default of ui_chat_reset_hours (a test compares)


@dataclass(frozen=True)
class Message:
    """One bubble of a thread: what a person wrote, or one reply of the task-manager (D-387). The flags are a
    waiting message's own."""
    mine: bool              # written by a person, not by the task-manager
    text: str
    at: str
    failed: bool = False
    noted: bool = False     # kept for the next message into the chat
    sorting: bool = False   # not yet decided whether it is answered now (D-246)
    suggestions: tuple[str, ...] = ()   # D-440: still offered, on the newest reply only
    held_until: str | None = None       # kept back until then: the task-manager can't take it sooner
    by: str | None = None               # another person's name, as this reader sees it (D-636)
    pictures: tuple[PictureRef, ...] = ()


OWNER_NAME = "The owner"        # an owner's message, to anyone but an owner


@dataclass(frozen=True)
class Extras:
    """What the bubbles need beside their rows, for one reader."""
    held: Mapping[int, str]             # message id -> until when, from the snapshot's `holds`
    holds_unread: bool                  # a message is held and that section can't be used now (D-235)
    by: str | None                      # what a person's message is signed with; None: the reader wrote it
    others: Mapping[int, str] = field(default_factory=dict)     # message id -> another user's name (D-636)
    own: frozenset[int] = frozenset()   # the messages the reader wrote


def extras(conn: sqlite3.Connection, reader: Reader, now: datetime, found: Iterable[Thread],
           user_id: int | None = None) -> Extras:
    found = list(found)
    rows = [m for t in found for m in t.messages]
    others = {} if user_id is None else other_writers(conn, rows, user_id)
    own = frozenset(int(m["id"]) for m in rows if user_id is not None and m["created_by"] == f"user:{user_id}")
    waiting = any(m["hold"] and m["status"] == "pending" for t in found for m in t.messages)
    holds = section(conn, "holds", now)
    items = holds.payload.get("held") if holds.payload is not None else None
    held = {int(i["id"]): str(i["until"]) for i in items} if isinstance(items, list) else {}
    return Extras(held, waiting and not isinstance(items, list), None if is_owner(reader) else OWNER_NAME,
                  others, own)


def other_writers(conn: sqlite3.Connection, rows: Iterable[Mapping[str, Any]], user_id: int) -> dict[int, str]:
    """message id -> how the signed-in user other than `user_id` who wrote it is named: by owner_words, as in what
    the task-manager is given (D-192)."""
    out: dict[int, str] = {}
    for m in rows:
        kind, _, number = str(m["created_by"]).partition(":")
        if kind == "user" and int(number) != user_id:
            writer = owner_words.message_writer(conn, m)
            out[int(m["id"])] = OWNER_NAME if writer.owner else writer.name
    return out


def messages(conn: sqlite3.Connection, thread: Thread, extra: Extras) -> list[Message]:
    """The thread's messages and replies, oldest first (inbox.message_view's states; a test compares)."""
    rows = thread.messages
    covered = {m["id"] for m in rows if m["status"] not in ("answered", "error")   # D-377
               and any(r["answered_at"] and r["id"] > m["id"] and r["answered_at"] >= m["created_at"] for r in rows)}
    out: list[Message] = []
    asked = rows[0]["question_id"] if rows else None
    # D-304: question, answer, reply; without a reply it is the answer alone, on its way like any message
    if (asked is not None and any(m["answered_at"] for m in rows)
            and (question := store.get_task(conn, asked)) is not None):
        out.append(Message(False, str(question["blocked_question"] or question["title"]), str(question["created_at"])))
    for m in rows:
        waits = m["id"] not in covered and m["status"] != "answered"
        held = extra.held.get(int(m["id"])) if waits and m["status"] == "pending" and m["hold"] else None
        out.append(Message(True, str(m["text"]), str(m["created_at"]),
                           failed=waits and m["status"] == "error",
                           noted=waits and m["status"] in ("noted", "included"),
                           sorting=waits and m["status"] == "pending" and m["verdict"] is None,
                           held_until=held,
                           by=None if m["id"] in extra.own else extra.others.get(int(m["id"]), extra.by),
                           pictures=pictures_of(conn, "inbox", m["id"])))
        out += [Message(False, r["text"], str(r["at"]), pictures=pictures_of(conn, "inbox", m["id"], i))
                for i, r in enumerate(store.inbox_replies(m))]
    out.sort(key=lambda msg: msg.at)
    if thread.needs_you:
        last = max((m for m in rows if m["answered_at"]), key=lambda m: str(m["answered_at"]))
        replies = store.inbox_replies(last)
        offered = tuple(replies[-1].get("options", ())) if replies else ()
        at = next((i for i in range(len(out) - 1, -1, -1) if not out[i].mine), None)
        if offered and at is not None:
            out[at] = replace(out[at], suggestions=offered)
    return out


def quiet(conn: sqlite3.Connection, thread: Thread, now: datetime) -> bool:
    """D-324: not waiting for anyone and nothing happened for ui_chat_reset_hours, so its card folds."""
    if thread.needs_you:
        return False
    row = store.get_setting_row(conn, "ui_chat_reset_hours")
    hours = float(row["value"]) if row and row["value"] is not None else CHAT_RESET_HOURS
    stamps = (m.get(k) for m in thread.messages
              for k in ("created_at", "triaged_at", "delivered_at", "included_at", "answered_at", "error_at"))
    last = max(t for s in stamps if s and (t := store.parse_iso(s)) is not None)
    return now - last > timedelta(hours=hours)


def first_login(conn: sqlite3.Connection, user_id: int) -> datetime | None:
    """When this user first signed in, by whatever way (D-637): the first auth.session_login of the audit log
    (never pruned) or an earlier session row. None: they never did."""
    found = [r[0] for r in conn.execute(
        "SELECT ts FROM audit_log WHERE target_type='auth_session' AND action='auth.session_login' "
        "AND json_extract(after, '$.user_id')=? ORDER BY ts LIMIT 1", (user_id,))]
    found += [r[0] for r in conn.execute("SELECT MIN(created_at) FROM auth_sessions WHERE user_id=?", (user_id,))]
    times = [t for s in found if (t := store.parse_iso(s)) is not None]
    return min(times, default=None)


# ---- pictures (D-428) ---------------------------------------------------------------------------

PICTURE_HEAD = 256 * 1024       # what is read of a picture to find its size; more only if it isn't in there


@dataclass(frozen=True)
class PictureRef:
    id: int
    label: str          # its caption ("A"), "" without one
    width: int
    height: int
    removed: str = ""   # "Removed by X on DATE: why"; no bytes and no size then


def pictures_of(conn: sqlite3.Connection, kind: Literal["task", "notice", "inbox"], owner_id: int,
                reply: int | None = None) -> tuple[PictureRef, ...]:
    """The pictures of one question, notice or message (`reply`: the task-manager's reply of that number, None:
    the message's own), in the order they were attached. Who may see them is the item's rule, checked by the
    caller, and again by the `picture` endpoint."""
    column = {"task": "task_id", "notice": "notice_id", "inbox": "inbox_id"}[kind]
    rows = conn.execute(f"SELECT id, caption, substr(data, 1, ?) AS head, removed_at, removed_by, removed_reason FROM pictures WHERE {column}=? AND reply IS ? "
                        "ORDER BY id", (PICTURE_HEAD, owner_id, reply)).fetchall()
    out: list[PictureRef] = []
    for row in rows:
        if row["removed_at"] is not None:
            line = store.removed_line(row["removed_by"], row["removed_at"], row["removed_reason"])
            out.append(PictureRef(int(row["id"]), str(row["caption"] or ""), 0, 0, line))
            continue
        size = pictures.dimensions(bytes(row["head"]))
        if size is None:
            full = store.get_picture(conn, int(row["id"]))
            size = pictures.dimensions(full[1]) if full else None
        if size is None:        # prepare() checked it when it came in, so this is a bug
            log.error("picture %s: its size can't be read", row["id"])
            continue
        out.append(PictureRef(int(row["id"]), str(row["caption"] or ""), *size))
    return tuple(out)


# ---- goals (D-298: a project's goals document) ---------------------------------------------------

_GOAL_RE = re.compile(r"^\d+\.\s*\[( |x|X|~|!)\]\s*(.+)$")
_SIDE_RE = re.compile(r"^-\s*\[( |x|X|~|!)\]\s*(.+)$")


def parse_goals(markdown: str) -> list[tuple[str, str]]:
    """(marker, text) per numbered goal line and per bullet under "Side work", as export_quickview.parse_goals
    reads them (a test compares them); long lines are cut to about 140 characters."""
    out: list[tuple[str, str]] = []
    side = False
    for line in markdown.splitlines():
        if line.strip().lower().startswith("side work"):
            side = True
            continue
        found = (_SIDE_RE if side else _GOAL_RE).match(line)
        if not found:
            continue
        marker, text = found.group(1).lower(), re.sub(r"\s+", " ", found.group(2).strip())
        parts = text.split(". Follow-up:")[0].split(": ", 1)
        short = parts[0] if len(parts) == 1 else text
        if len(short) > 140:
            short = short[:137].rstrip() + "..."
        out.append((marker if marker in "x~!" else " ", short))
    return out


# ---- the status snapshot (§3.3) ------------------------------------------------------------------

SNAPSHOT_STALE = timedelta(minutes=3)       # three times its job's cadence (§0), for the every-minute sections


def stale_after(name: str) -> timedelta:
    """Three times the section's own cadence (store.SNAPSHOT_CADENCE; else every minute)."""
    return timedelta(seconds=3 * store.SNAPSHOT_CADENCE[name]) if name in store.SNAPSHOT_CADENCE else SNAPSHOT_STALE


@dataclass(frozen=True)
class Section:
    """One section of the status snapshot: only `ok` has a payload, an older or failed value is never passed
    off (D-235)."""
    state: Literal["ok", "missing", "failed", "stale"]
    payload: Mapping[str, Any] | None = None
    computed_at: str | None = None
    error: str | None = None            # the builder's words, for owners


def section(conn: sqlite3.Connection, name: str, now: datetime) -> Section:
    row = store.snapshot_rows(conn).get(name)
    if row is None:
        return Section("missing")
    at = str(row["computed_at"])
    if row["state"] != "ok":
        return Section("failed", computed_at=at, error=row["error"])
    computed = store.parse_iso(at)
    if computed is None or now - computed > stale_after(name):
        return Section("stale", computed_at=at)
    try:
        payload = json.loads(row["payload"])
    except (TypeError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        log.error("status snapshot: the %s section's payload is no JSON object", name)
        return Section("failed", computed_at=at, error="its payload can't be read")
    return Section("ok", payload, at)


# ---- phases, order and lineup (§3.5) -------------------------------------------------------------

DAY_MS = 86_400_000
LINEUP_MAX = 10
PhaseState = Literal["done", "doing", "finishing", "blocked", "pending"]
_STEP_STATE: Mapping[str, PhaseState] = {"done": "done", "in_progress": "doing", "finishing": "finishing",
                                         "blocked": "blocked", "pending": "pending"}
_BUILT: tuple[PhaseState, ...] = ("done", "finishing")       # D-395: finishing counts as done


@dataclass(frozen=True)
class Subtask:
    id: str
    title: str
    state: PhaseState


@dataclass(frozen=True)
class Phase:
    id: str
    project_id: int | None
    name: str
    state: PhaseState
    eta_ms: int | None                  # cumulative (D-213); None: no date yet
    subtasks: tuple[Subtask, ...]       # D-453; empty: nothing to open
    task_ids: tuple[int, ...]


@dataclass(frozen=True)
class Etas:
    """Milliseconds from now until each open stage is done, from the snapshot's `eta` section; `source.state`
    says why there are none."""
    source: Section
    by_task: Mapping[int, int]


def etas(conn: sqlite3.Connection, now: datetime) -> Etas:
    found = section(conn, "eta", now)
    by_task: dict[int, int] = {}
    stages = found.payload.get("stages") if found.payload is not None else None
    for stage in stages if isinstance(stages, list) else []:
        done = store.parse_iso(stage.get("done_at"))
        if done is not None:
            by_task[int(stage["id"])] = max(0, int((done - now).total_seconds() * 1000))
        elif stage.get("eta_days") is not None:
            by_task[int(stage["id"])] = int(float(stage["eta_days"]) * DAY_MS)
    return Etas(found, by_task)


def _phase_state(states: Sequence[PhaseState]) -> PhaseState:
    """export_quickview._phase_status in the views' words (a test compares them)."""
    if all(s == "done" for s in states):
        return "done"
    if all(s in _BUILT for s in states):
        return "finishing"
    if "blocked" in states:
        return "blocked"
    if "doing" in states or any(s in _BUILT for s in states):
        return "doing"
    return "pending"


def phases(tasks: Iterable[Mapping[str, Any]], eta: Etas) -> list[Phase]:
    """One project's stages (store's task rows) as phases in stage order: titles "Dashboard 6a: ..." with the same
    number are one phase with subtasks, any other stage is a phase of its own without. Questions and cancelled
    stages are not phases."""
    groups: dict[str, list[tuple[str, Mapping[str, Any]]]] = {}
    names: dict[str, str] = {}
    for task in tasks:
        if task["kind"] == store.QUESTION_KIND or task["status"] == "cancelled":
            continue
        found = store.PHASE_RE.match(task["title"] or "")
        if found:
            key = f"{task['project_id']}-{int(found.group(1))}"
            names[key] = f"Dashboard {int(found.group(1))}"
            step, title = found.group(2).lower(), found.group(3) or task["title"]
        else:
            key, step, title = str(task["id"]), "", task["title"]
            names[key] = title
        groups.setdefault(key, []).append((step, {**task, "short_title": title}))
    out: list[tuple[int, Phase]] = []
    for key, steps in groups.items():
        steps.sort(key=lambda s: (s[0], s[1]["stage_seq"] or 0, s[1]["id"]))
        rows = [row for _, row in steps]
        subtasks = tuple(Subtask(str(r["id"]), r["short_title"], _STEP_STATE[r["status"]]) for r in rows)
        state = _phase_state([s.state for s in subtasks])
        open_ids = [int(r["id"]) for r in rows if r["status"] != "done"]
        known = [eta.by_task[i] for i in open_ids if i in eta.by_task]
        grouped = "-" in key
        out.append((min(r["stage_seq"] or 0 for r in rows), Phase(
            f"p{key}" if grouped else key, rows[0]["project_id"], names[key], state,
            max(known) if known and len(known) == len(open_ids) else None,
            subtasks if grouped else (), tuple(int(r["id"]) for r in rows))))
    return [phase for _, phase in sorted(out, key=lambda item: item[0])]


def project_phases(conn: sqlite3.Connection, reader: Reader, project_id: int, eta: Etas) -> list[Phase]:
    project_ref(conn, reader, project_id)
    return phases(store.list_tasks(conn, project=project_id), eta)


def order(conn: sqlite3.Connection, reader: Reader, eta: Etas) -> list[Phase]:
    """The open phases the reader may see, in the order AFClaude takes them (store's: high, medium, low by project
    rank, D-064, until 7a stores the list of D-502): a phase stands where its first open step does."""
    tasks = store.list_tasks(conn)          # in execution order
    of_project: dict[int | None, list[Mapping[str, Any]]] = {}
    for task in tasks:
        if sees(reader, task["project_id"]):
            of_project.setdefault(task["project_id"], []).append(task)
    at = {int(task["id"]): position for position, task in enumerate(tasks)
          if task["status"] in store.OPEN_STATUSES}
    found = [phase for rows in of_project.values() for phase in phases(rows, eta) if phase.state != "done"]
    return sorted(found, key=lambda phase: min(at[i] for i in phase.task_ids if i in at))


def current_project(conn: sqlite3.Connection, running: bool) -> int | None:
    """The project of the run that is going (the newest run-log line of a session that drives a project);
    otherwise, or when no line says, the next pick's."""
    if running:
        row = conn.execute("SELECT d.project_id FROM run_log r JOIN driven_sessions d ON d.session_id = r.session_id "
                           "WHERE d.project_id IS NOT NULL AND d.ended_at IS NULL ORDER BY r.id DESC LIMIT 1").fetchone()
        if row is not None:
            return int(row["project_id"])
    ready = store.execution_order(conn, limit=1)
    return ready[0]["project_id"] if ready else None


def lineup(ordered: Sequence[Phase], project_id: int | None) -> tuple[Phase | None, list[Phase]]:
    """(the current phase, what comes after it: at most LINEUP_MAX) of `order`'s phases. A built phase
    (finishing) waits on something else and is in neither."""
    left = [phase for phase in ordered if phase.state not in _BUILT]
    current = next((phase for phase in left if phase.project_id == project_id), None)
    return current, [phase for phase in left if phase is not current][:LINEUP_MAX]


# ---- problems: the pause, the Claude login, the backup, the runner ------------------------------

LOGIN_COMPONENT, LOGIN_KEY = "keepalive.usage_refresh", "auth"       # claude_auth's (a test compares)
RUNNER_ROW = "runner"                                                # actions.RUNNER_ROW (a test compares)
HEARTBEAT_STALE = timedelta(minutes=3)                               # runner.HEALTH_STALE (a test compares)


@dataclass(frozen=True)
class Pause:
    since: str | None
    reason: str
    by_error: bool          # AFClaude stopped itself, so the reason is news


def pause(conn: sqlite3.Connection) -> Pause | None:
    """The install-wide pause (D-234); a project's own pause is that project's. A saved value that is no
    true/false counts as paused, as for the runners (afclaude_config._install_pause)."""
    row = store.get_setting_row(conn, "automation_paused")
    if row is None or row["value"] is None or row["value"] is False:
        return None
    why = store.get_setting_row(conn, "automation_paused_reason")
    return Pause(row["updated_at"], str((why or {}).get("value") or ""),
                 str(row["updated_by"] or "").startswith("runner:"))


def login_expired_since(conn: sqlite3.Connection) -> str | None:
    """D-320: when the Claude login was first found expired, while it still is."""
    payload = store.state_rows(conn, LOGIN_COMPONENT).get(json.dumps([LOGIN_KEY]))
    state = json.loads(payload) if payload else None
    if not isinstance(state, dict) or not state.get("expired"):
        return None
    return str(state["since"])


def backup_failing_since(conn: sqlite3.Connection, reader: Reader) -> str | None:
    """D-350, shown to owners only (D-436)."""
    rows = store.backup_problem_rows(conn) if is_owner(reader) else []
    return str(rows[0]["since"]) if rows else None


def runner_alive(conn: sqlite3.Connection, now: datetime) -> bool:
    beat = store.parse_iso((store.get_runner_job(conn, RUNNER_ROW) or {}).get("heartbeat_at"))
    return beat is not None and now - beat <= HEARTBEAT_STALE


Why = Literal["signed_out", "runner_silent", "state_unread", "stopped_on_error"]


@dataclass(frozen=True)
class RunnerState:
    state: Literal["working", "idle", "problem"]
    why: Why | None             # with a problem
    state_at: str | None        # when the snapshot it is read from was built


def runner_state(conn: sqlite3.Connection, paused: Pause | None, now: datetime) -> RunnerState:
    """"working" only while a run goes (D-224: the snapshot's next_run says "now", or a sprint is open, D-403).
    A problem goes before that: what can't be read is never shown as idle or working (D-235)."""
    found = section(conn, "next_run", now)
    kind = found.payload.get("kind") if found.payload is not None else None
    why: Why | None = None
    if login_expired_since(conn) is not None:
        why = "signed_out"
    elif paused is not None and paused.by_error:
        why = "stopped_on_error"
    elif not runner_alive(conn, now):
        why = "runner_silent"
    elif not isinstance(kind, str):
        why = "state_unread"
    if why is not None:
        return RunnerState("problem", why, found.computed_at)
    working = paused is None and kind in ("now", "sprint")
    return RunnerState("working" if working else "idle", None, found.computed_at)
