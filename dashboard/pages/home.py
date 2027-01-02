"""Home and its past items (docs/phase6c_plan.md §4.1, §5 S4, S5), over read_views. Reading only: every writing
button stays for phases 7a and 7b. Usage, "Holding until", the owner tiles, the plan and the last run are made in
home_status.py and are part of `home`.

`home` holds the top of the page; what can grow without end pages on its own endpoints: the questions with the
proposals, the notices and the past items. Conversations are the projects' own (`project_threads`).

Who sees what is decided here (§3.6): a project without a grant is in no list and no count; a proposal and what
belongs to no project are the owners'; nothing of a notice from before the reader's first sign-in is shown
(D-637: read_views.first_login). A notice the reader put away is left out for them alone (D-635)."""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Literal, TypeVar
from zoneinfo import ZoneInfo

import store
from dashboard import login, read_views
from dashboard.pages import home_status
from dashboard.api_types import Model, PageParams
from dashboard.pages.projects import MessageOut, PictureOut, message_out, pictures_out, replies_in
from dashboard.routes import Call, Endpoint, Reply

PAGE_BYTES = 200 * 1024         # a page of a list stays below routes.RESPONSE_MAX
ITEMS_LIMIT_DEFAULT = 50
DECISION_ZONE = ZoneInfo("Europe/Berlin")       # a decision's `date` is written in it
DECISION_DATE_RE = re.compile(r"^(\d{4}-\d\d-\d\d)(?: (\d\d:\d\d))?")
# a part of the status snapshot that can't be used now (D-235)
Unread = Literal["login", "holds", "paused_reason", "usage", "next_run", "eta", "last_run", "fill", "threshold",
                 "context", "split", "review"]


class HomeListParams(PageParams):
    limit: int = ITEMS_LIMIT_DEFAULT


class PausedOut(Model):
    since: str | None
    reason: str                     # in plain words; "": not known
    by_error: bool


class ProblemOut(Model):
    kind: Literal["login", "backup"]
    since: str
    text: str | None                # owners': the server's sign-in instructions with their commands


class HomeProject(Model):
    id: int
    name: str
    color: str
    highlighted: bool
    current: bool                   # the run that is going is its own, or its turn is next
    can_write: bool


class HomeResponse(Model):
    """GET /api/v1/home."""
    paused: PausedOut | None
    runner: Literal["working", "idle", "problem"]
    problems: tuple[ProblemOut, ...]
    projects: tuple[HomeProject, ...]
    usage: home_status.UsageOut
    holding: home_status.HoldingOut
    owner: home_status.OwnerOut | None      # null for anyone but an owner (D-298)
    plan: home_status.PlanOut | None        # the current project's phases
    lineup: tuple[home_status.LineupOut, ...]
    last_run: home_status.LastRunOut | None
    unread: tuple[Unread, ...]


class OptionOut(Model):
    key: str
    text: str


class QuestionOut(Model):
    """A question, or (`proposal`) a change to one of the owner's decisions that waits for their yes or no."""
    id: int
    project: int | None             # null: no project (owners only)
    proposal: bool
    text: str
    options: tuple[OptionOut, ...]
    pictures: tuple[PictureOut, ...]
    blocking: bool                  # a stage of the work stands until it is answered
    at: str
    version: int | None             # a proposal's: of the entry shown, which the yes or no names


class QuestionsResponse(Model):
    """GET /api/v1/home/questions: what waits for an answer, newest first."""
    items: tuple[QuestionOut, ...]
    next_before: int | None


class NoticeOut(Model):
    id: int
    project: int | None
    title: str
    text: str
    at: str
    pictures: tuple[PictureOut, ...]
    thread: int | None              # the conversation under it (its first message)
    seen: int                       # how many replies that holds
    replies: tuple[MessageOut, ...]


class NoticesResponse(Model):
    """GET /api/v1/home/notices: the notices up for this reader, newest first."""
    items: tuple[NoticeOut, ...]
    next_before: int | None


class PastOut(Model):
    id: str
    project: int | None
    text: str                       # what it was about
    outcome: str                    # how it ended
    at: str
    more: str | None                # what is read on opening the row; null: nothing to open
    replies: tuple[MessageOut, ...]


class PastResponse(Model):
    """GET /api/v1/past: what is settled, newest first."""
    items: tuple[PastOut, ...]
    next_before: int | None


M = TypeVar("M", bound=Model)
T = TypeVar("T")


def sized(rows: Sequence[T], limit: int, key: Callable[[T], int], out: Callable[[T], M],
          before: int | None) -> tuple[tuple[M, ...], int | None]:
    """A page of `rows` (newest first by `key`): those below `before`, at most `limit` and PAGE_BYTES, at least
    one; and the next page's cursor (None: nothing left)."""
    left = [row for row in rows if before is None or key(row) < before]
    shown: list[M] = []
    size = 0
    for row in left[:limit]:
        made = out(row)
        size += len(made.model_dump_json().encode())
        if shown and size > PAGE_BYTES:
            break
        shown.append(made)
    return tuple(shown), key(left[len(shown) - 1]) if shown and len(shown) < len(left) else None


# ---- the top of the page ------------------------------------------------------------------------

def build_home(conn: sqlite3.Connection, reader: read_views.Reader, now: datetime) -> HomeResponse:
    owner = read_views.is_owner(reader)
    paused = read_views.pause(conn)
    runner = read_views.runner_state(conn, paused, now)
    unread: list[Unread] = []
    stopped: PausedOut | None = None
    if paused is not None:
        reason = ""
        if paused.by_error:         # the owner's plain words for it (D-345), never the stored technical reason
            found = read_views.section(conn, "runner", now)
            automation = found.payload.get("automation") if found.payload is not None else None
            words = automation.get("owner") if isinstance(automation, Mapping) else None
            if isinstance(words, list):
                reason = " ".join(str(w) for w in words)
            else:
                unread.append("paused_reason")
        stopped = PausedOut(since=paused.since, reason=reason, by_error=paused.by_error)
    problems: list[ProblemOut] = []
    expired = read_views.login_expired_since(conn)
    if expired is not None:
        text = None
        if owner:                   # the commands name the server's folders
            card = read_views.section(conn, "login", now)
            text = card.payload.get("text") if card.payload is not None else None
            if not text:
                unread.append("login")
        problems.append(ProblemOut(kind="login", since=expired, text=text or None))
    failing = read_views.backup_failing_since(conn, reader)
    if failing is not None:
        problems.append(ProblemOut(kind="backup", since=failing, text=None))
    current = read_views.current_project(conn, runner.state == "working")
    projects = tuple(HomeProject(id=p.id, name=p.name, color=p.color, highlighted=p.highlighted,
                                 current=p.id == current, can_write=p.can_write)
                     for p in read_views.projects(conn, reader))
    sections = home_status.Sections(conn, now)
    usage = home_status.usage(sections)
    holding = home_status.holding(sections, paused is not None, runner)
    tiles = home_status.owner(conn, sections) if owner else None
    plan, lineup = home_status.plan(conn, reader, sections, runner.state == "working", now)
    done = home_status.last_run(conn, reader, sections)
    return HomeResponse(paused=stopped, runner=runner.state, problems=tuple(problems), projects=projects,
                        usage=usage, holding=holding, owner=tiles, plan=plan, lineup=lineup, last_run=done,
                        unread=(*unread, *sections.unread))


# ---- questions, proposals and notices -----------------------------------------------------------

def option_out(at: int, option: object) -> OptionOut:
    """An option "B) Blue" or "Blue" as the card shows it: its letter (else the one of its place) and the words."""
    found = re.match(r"^([A-Za-z0-9]{1,2})[).:]\s+(.+)$", str(option), re.S)
    return OptionOut(key=found.group(1), text=found.group(2)) if found else OptionOut(key=chr(65 + at % 26),
                                                                                      text=str(option))


def question_out(conn: sqlite3.Connection, question: read_views.Question) -> QuestionOut:
    row = question.row
    proposal = row["decision_id"] is not None
    entry = store.get_decision_entry(conn, row["decision_id"]) if proposal else None
    return QuestionOut(
        id=int(row["id"]), project=row["project_id"], proposal=proposal,
        text=str(row["blocked_question"] or row["title"] or ""),
        options=() if proposal else tuple(option_out(i, o) for i, o in enumerate(row["options"] or [])),
        pictures=pictures_out(read_views.pictures_of(conn, "task", int(row["id"]))),
        blocking=row["kind"] != store.QUESTION_KIND, at=str(row["created_at"]),
        version=None if entry is None else int(entry["version"]))


def build_questions(conn: sqlite3.Connection, reader: read_views.Reader, params: HomeListParams) -> QuestionsResponse:
    found = list(reversed(read_views.open_questions(conn, reader)))
    items, next_before = sized(found, params.limit, lambda q: int(q.row["id"]),
                               lambda q: question_out(conn, q), params.before)
    return QuestionsResponse(items=items, next_before=next_before)


def notice_replies(conn: sqlite3.Connection, reader: read_views.Reader, notice_id: int, user_id: int,
                   now: datetime) -> tuple[MessageOut, ...]:
    """The messages under a notice that the reader may see (D-409, D-636); without suggestions, which go with a
    card that can be answered."""
    root = store.inbox_notice_root(conn, notice_id)
    if root is None:
        return ()
    rows = [m for m in store.inbox_thread_rows(conn, root["id"])
            if read_views.sees(reader, read_views.message_project(conn, m["id"]))]
    thread = read_views.Thread(int(root["id"]), read_views.notice_project(conn, notice_id), rows,
                               bool(rows) and read_views.needs_answer(rows), False)
    extra = read_views.extras(conn, reader, now, [thread], user_id)
    return tuple(message_out(m) for m in read_views.messages(conn, thread, extra))


def notice_rows(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int,
                dismissed: bool) -> list[sqlite3.Row]:
    """The notices up (or removed for everyone) that the reader may see and that are not from before their first
    sign-in."""
    since = read_views.first_login(conn, user_id)
    if since is None:
        return []
    sql = f"SELECT * FROM notices WHERE dismissed_at IS {'NOT ' if dismissed else ''}NULL ORDER BY id DESC"
    return [n for n in conn.execute(sql) if read_views.sees(reader, n["project_id"])
            and (made := store.parse_iso(n["created_at"])) is not None and made >= since]


def brought_back(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int, notice_id: int,
                 seen_at: str) -> bool:
    """D-636: something under the notice is newer than what the user had seen when they put it away."""
    root = store.inbox_notice_root(conn, notice_id)
    return root is not None and read_views.newer_than(conn, reader, user_id,
                                                      store.inbox_thread_rows(conn, root["id"]), seen_at)


def split_notices(conn: sqlite3.Connection, reader: read_views.Reader,
                  user_id: int) -> tuple[list[sqlite3.Row], list[tuple[sqlite3.Row, str]]]:
    """The notices up for this reader, and those they put away with when (D-635); newest first."""
    marks = store.notice_put_away(conn, user_id)
    up: list[sqlite3.Row] = []
    away: list[tuple[sqlite3.Row, str]] = []
    for n in notice_rows(conn, reader, user_id, dismissed=False):
        mark = marks.get(int(n["id"]))
        if mark is None or brought_back(conn, reader, user_id, int(n["id"]), mark["seen_at"]):
            up.append(n)
        else:
            away.append((n, str(mark["at"])))
    return up, away


def build_notices(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int, params: HomeListParams,
                  now: datetime) -> NoticesResponse:
    def notice_out(n: sqlite3.Row) -> NoticeOut:
        root = store.inbox_notice_root(conn, int(n["id"]))
        return NoticeOut(id=int(n["id"]), project=n["project_id"], title=str(n["title"]), text=str(n["text"]),
                         at=str(n["created_at"]),
                         pictures=pictures_out(read_views.pictures_of(conn, "notice", int(n["id"]))),
                         thread=None if root is None else int(root["id"]),
                         seen=0 if root is None else replies_in(store.inbox_thread_rows(conn, root["id"])),
                         replies=notice_replies(conn, reader, int(n["id"]), user_id, now))

    items, next_before = sized(split_notices(conn, reader, user_id)[0], params.limit, lambda n: int(n["id"]),
                               notice_out, params.before)
    return NoticesResponse(items=items, next_before=next_before)


# ---- the past items (D-365) ---------------------------------------------------------------------

# a past item's cursor is its time in seconds, then its kind and number, so equal times still page exactly
NOTICE, QUESTION, THREAD, DECISION, MEMO = range(5)


class Past:
    """A settled item before it is worded: `key` orders and pages; `out` builds it (only for the page shown)."""

    def __init__(self, at: str, kind: int, number: int, out: Callable[[], PastOut]) -> None:
        stamp = store.parse_iso(at)
        seconds = max(0, int(stamp.timestamp())) if stamp is not None else 0
        self.key = seconds * 1_000_000 + kind * 100_000 + number % 100_000
        self.out = out


def decision_at(date: str | None, otherwise: str) -> str:
    found = DECISION_DATE_RE.match(date or "")
    if found is None:
        return otherwise
    local = datetime.strptime(f"{found.group(1)} {found.group(2) or '00:00'}", "%Y-%m-%d %H:%M")
    return local.replace(tzinfo=DECISION_ZONE).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def past_item(ident: str, project: int | None, text: str, outcome: str, at: str, more: str | None = None,
              replies: tuple[MessageOut, ...] = ()) -> PastOut:
    return PastOut(id=ident, project=project, text=text, outcome=outcome, at=at, more=more, replies=replies)


def past_notices(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int, now: datetime) -> list[Past]:
    why = {int(r["id"]): str(r["note"]) for r in store.notice_removals(conn, 1_000_000)}      # D-564

    def item(n: sqlite3.Row, at: str, outcome: str) -> Past:
        return Past(at, NOTICE, int(n["id"]), lambda: past_item(
            f"n{n['id']}", n["project_id"], str(n["title"]), outcome, at, str(n["text"]),
            notice_replies(conn, reader, int(n["id"]), user_id, now)))

    return [*(item(n, str(n["dismissed_at"]), why.get(int(n["id"]), "Put away"))
              for n in notice_rows(conn, reader, user_id, dismissed=True)),
            *(item(n, at, "Put away") for n, at in split_notices(conn, reader, user_id)[1])]


def past_questions(conn: sqlite3.Connection, reader: read_views.Reader) -> list[Past]:
    def item(q: store.Row, project: int | None) -> Past:
        asked = str(q["blocked_question"] or "")
        title = str(q["title"] or asked)
        at = str(q["answered_at"] or q["updated_at"])
        return Past(at, QUESTION, int(q["id"]), lambda: past_item(
            f"q{q['id']}", project, title, f"Answered: {q['answer']}", at, asked if asked and asked != title else None))

    out: list[Past] = []
    for q in store.past_questions(conn, 1_000_000):
        project = None if q["decision_id"] is not None else q["project_id"]
        if read_views.sees(reader, project):
            out.append(item(q, project))
    return out


def past_threads(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int, now: datetime) -> list[Past]:
    """The conversations put away, for everyone (the temporary dashboard) or by the reader for themselves (D-731);
    one on a notice that is still up is read with its notice."""
    def item(rows: list[store.Row], project: int | None, at: str) -> Past:
        root = rows[0]

        def make() -> PastOut:
            thread = read_views.Thread(int(root["id"]), project, rows, False, False)
            asked = store.get_task(conn, root["question_id"]) if root["question_id"] is not None else None
            extra = read_views.extras(conn, reader, now, [thread], user_id)
            return past_item(
                f"t{root['id']}", project,
                str(asked["title"]) if asked else str(root["text"]).strip().split("\n", 1)[0][:140], "Put away",
                at, "",                 # what was asked is its first bubble
                tuple(message_out(m) for m in read_views.messages(conn, thread, extra)))

        return Past(at, THREAD, int(root["id"]), make)

    found = {int(rows[0]["id"]): (rows, str(rows[0]["dismissed_at"])) for rows in
             store.inbox_past_threads(conn, 1_000_000)}
    for root_id, mark in store.inbox_put_away(conn, user_id).items():
        rows = store.inbox_thread_rows(conn, root_id)
        if rows and root_id not in found and not read_views.newer_than(conn, reader, user_id, rows, mark["seen_at"]):
            found[root_id] = (rows, str(mark["at"]))
    out: list[Past] = []
    for rows, at in found.values():
        root = rows[0]
        if root["notice_id"] is not None or root["origin"] == store.PROPOSAL_ORIGIN:
            continue
        projects = [read_views.message_project(conn, m["id"]) for m in rows]
        if all(read_views.sees(reader, p) for p in projects):
            out.append(item(rows, projects[0], at))
    return out


def past_decisions(conn: sqlite3.Connection, reader: read_views.Reader) -> list[Past]:
    """The owner's decisions (the entries for all projects are everyone's to read, §3.6)."""
    def item(d: sqlite3.Row) -> Past:
        at = decision_at(d["date"], str(d["updated_at"]))
        return Past(at, DECISION if d["id"].startswith("D") else MEMO, int(re.sub(r"\D", "", d["id"]) or "0"),
                    lambda: past_item(str(d["id"]), d["project_id"], str(d["title"]), "Decided", at,
                                      str(d["words"] or d["summary"] or "") or None))

    out: list[Past] = []
    anyone = bool(read_views.projects(conn, reader)) or read_views.is_owner(reader)
    for d in conn.execute("SELECT id, project_id, title, date, words, summary, updated_at FROM decisions "
                          "WHERE type = 'owner' AND state = 'active'"):
        if not (anyone if d["project_id"] is None else read_views.sees(reader, d["project_id"])):
            continue
        out.append(item(d))
    return out


def build_past(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int, params: HomeListParams,
               now: datetime) -> PastResponse:
    found = [*past_notices(conn, reader, user_id, now), *past_questions(conn, reader),
             *past_threads(conn, reader, user_id, now), *past_decisions(conn, reader)]
    found.sort(key=lambda item: item.key, reverse=True)
    items, next_before = sized(found, params.limit, lambda item: item.key, lambda item: item.out(), params.before)
    return PastResponse(items=items, next_before=next_before)


# ---- the endpoints ------------------------------------------------------------------------------

def _user(call: Call) -> int:
    if call.principal is None:
        raise RuntimeError("a session endpoint without a principal")
    return call.principal.user_id


async def _read(call: Call, build: Callable[[sqlite3.Connection, read_views.Reader, datetime], Any]) -> Reply:
    reader = await call.visible_projects()
    now = datetime.now(timezone.utc)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, reader, now)))


async def home(call: Call) -> Reply:
    return await _read(call, build_home)


async def home_questions(call: Call) -> Reply:
    params = call.typed_params(HomeListParams)
    return await _read(call, lambda conn, reader, now: build_questions(conn, reader, params))


async def home_notices(call: Call) -> Reply:
    params, user = call.typed_params(HomeListParams), _user(call)
    return await _read(call, lambda conn, reader, now: build_notices(conn, reader, user, params, now))


async def past(call: Call) -> Reply:
    params, user = call.typed_params(HomeListParams), _user(call)
    return await _read(call, lambda conn, reader, now: build_past(conn, reader, user, params, now))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("home", "GET", "/api/v1/home", "session", None, HomeResponse, home,
             "The top of Home: the pause, problems and the reader's projects.", role="viewer"),
    Endpoint("home_questions", "GET", "/api/v1/home/questions", "session", None, QuestionsResponse, home_questions,
             "The questions and proposals that wait and the reader may see, newest first, paged.",
             params=HomeListParams, role="viewer"),
    Endpoint("home_notices", "GET", "/api/v1/home/notices", "session", None, NoticesResponse, home_notices,
             "The notices up, with their replies, newest first, paged.", params=HomeListParams, role="viewer"),
    Endpoint("past", "GET", "/api/v1/past", "session", None, PastResponse, past,
             "What is settled (D-365): notices put away, answered questions, closed conversations and the owner's "
             "decisions, newest first, paged.", params=HomeListParams, role="viewer"),
)
