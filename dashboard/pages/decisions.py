"""The Decisions page's reads (docs/phase6c_plan.md §4.3, §5 S6): `decisions`, the list (all entries the reader may
see, without their text) and the search over every field the page shows, and `decision`, one entry in full with
what touches it. The writes (phase 7 X3, D-545): a new decision or a change is said to the task-manager, which writes the entry
(decision add / edit); the page's own press is Undo.

Who sees what is decided here (D-620): an entry of a project without a grant is a 404 and is in no list, count,
search hit or link of another entry; an entry for all projects is everyone's with a grant; a proposal is the
owners' until it is confirmed (as the question about it, read_views.question_project). The authors' words go out
exactly as stored: nothing here rewrites, trims or shortens them."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field

import actions
import decisions as entries
import inbox
import owner_words
import permissions
import store
from dashboard import login, read_views, writes
from dashboard.api_types import Model, Params
from dashboard.errors import ApiError
from dashboard.pages.projects import MessageOut, message_out
from dashboard.routes import Call, Endpoint, Reply

Row = Mapping[str, Any]

WRITTEN_IN = ZoneInfo("Europe/Berlin")     # the zone an entry's date is written in (decisions.BERLIN)
LIMIT_DEFAULT = 400             # entries of one answer
LIMIT_MAX = 1000
PAGE_BYTES = 200 * 1024         # a page ends before it gets here (routes.RESPONSE_MAX is 256 KiB)
QUERY_MAX = 200                 # characters searched for
WORDS_MAX = 12                  # words of them
HITS_MAX = 100                  # found entries told in one answer of a search
AROUND = 40                     # characters of a hit's piece on each side of the found word

Kind = Literal["replaces", "refines", "needs", "conflicts", "names"]
Replaced = Literal["all", "part"]


class Hit(Model):
    """Where a searched word was found: the field's name and a piece of it."""
    label: str
    text: str


class DecisionItem(Model):
    id: str
    title: str
    project: int | None                 # null: for all projects
    at: str | None                      # ISO 8601 UTC; null: no date is written
    by: str                             # the author's name
    you: bool                           # the reader's own
    topics: list[str]
    keywords: list[str]
    proposed: bool                      # waits for an owner's yes (D-322)
    replaced: Replaced | None           # another decision replaced it
    hits: list[Hit]                     # with q only


class DecisionProject(Model):
    id: int
    name: str
    color: str
    highlighted: bool
    can_write: bool


class DecisionsResponse(Model):
    """GET /api/v1/decisions: newest first. `total`: how many matched (filters and q), whatever the page."""
    projects: list[DecisionProject]
    items: list[DecisionItem]
    total: int
    next_before: str | None             # the `before` of the next page; null: nothing left


class Also(Model):
    """Something said or noted later, word for word as stored."""
    label: str
    words: str


class Stamp(Model):
    at: str
    by: str


class Line(Model):
    """One decision that touches this one. `title` null: it is no longer kept."""
    kind: Kind
    out: bool                           # this entry does it to the other, else the other to this one
    part: str | None                    # for "replaces": the part that no longer holds
    id: str
    title: str | None
    text: str | None                    # what the other holds, in full
    project: int | None


class DecisionResponse(Model):
    """GET /api/v1/decisions/{id}."""
    id: str
    title: str
    words: str                          # what its author said, as stored
    also: list[Also]
    rule: str | None
    reading: str | None
    scope: str | None
    by: str
    you: bool
    project: int | None
    keywords: list[str]
    topics: list[str]
    source: str | None
    status: str | None
    supersedes: str | None
    proposed: bool
    confirmed: Stamp | None
    before: str | None
    changed: Stamp | None
    at: str | None
    lines: list[Line]
    version: int
    talk: list[MessageOut]              # what was written under it and answered, oldest first (X3)
    undo: str | None                    # how it read before the change decision.undo can take back, else null


class DecisionMessageRequest(Model):
    project: int | None = Field(ge=1)                  # null: for all projects
    text: str = Field(min_length=1, max_length=writes.LENGTHS["text"])


class DecisionTalkRequest(Model):
    text: str = Field(min_length=1, max_length=writes.LENGTHS["text"])


class DecisionUndoRequest(Model):
    version: int = Field(ge=1)                         # the entry as the page showed it


class DecisionSent(Model):
    id: int                             # the message


class DecisionUndone(Model):
    id: str


class DecisionsParams(Params):
    project: int | None = Field(default=None, ge=0)   # 0: for all projects
    q: str | None = Field(default=None, max_length=QUERY_MAX)
    before: str | None = Field(default=None, max_length=8)
    limit: int = Field(default=LIMIT_DEFAULT, ge=1, le=LIMIT_MAX)


class DecisionParams(Params):
    id: str = Field(max_length=8)


# ---- the text of one stored entry ---------------------------------------------------------------

_LINE = re.compile(r"^- \*\*(.+?)\*\*:?[ \t]*(.*)$")
_HEADER = re.compile(r"^\*\*Type:\*\*")
_STRAY = re.compile(r"^\*\*(.+?):\*\*[ \t]*(.*)$")
# written into a column of its own, or derived from one: never repeated
# (an "Owner's words" line is the words column with its own quote marks around it)
_DERIVED = ("Type", "Date", "Keywords", "Owner's words")
_JOINED = re.compile(r" · \*\*(.+?):\*\*[ \t]*")          # "**Source:** x · **Scope:** y" on one line
_COLUMNS = ("words", "summary", "interpretation", "scope", "source", "supersedes", "status", "title")
_ADDED = (("Addendum", "Added later"), ("Clarified", "Clarified"), ("Owner's addition", "Owner's addition"))


def _label(raw: str) -> str:
    """"Addendum (owner, 13.10.)" -> "Added later (13.10.)"; any other label as written."""
    for start, said in _ADDED:
        if raw.startswith(start):
            found = re.search(r"\(([^)]*)\)", raw)
            when = found.group(1).split(", ", 1)[1:] if found else []
            return f"{said} ({when[0]})" if when else said
    return raw


def _bare(text: str) -> str:
    """A quoted line without its list dash, quote marks and spacing, to find it in the words column."""
    return re.sub(r'[\s"“”]+', "", text).lstrip("-")


def extras(row: Row) -> list[Also]:
    """The lines of the body that none of the entry's columns holds: later additions and notes, whole."""
    held = [str(row[c]) for c in _COLUMNS if row.get(c)]
    out: list[Also] = []
    quoted = False                                      # inside the owner's words, which the column holds
    said = _bare(str(row.get("words") or ""))
    for line in str(row["body"]).split("\n"):
        if not line.strip() or line.startswith("### ") or (quoted and line.startswith(" ") and _bare(line) in said):
            continue
        found = _LINE.match(line)
        quoted = bool(found) and line.startswith(("- **Owner's words", "- **Words of the "))
        if found:
            parts = _JOINED.split(found.group(2))
            pairs = [(found.group(1).rstrip(":"), parts[0]), *zip(parts[1::2], parts[2::2])]
            out += [Also(label=_label(label), words=text) for label, text in pairs
                    if label not in _DERIVED and not label.startswith("Words of the ") and text.strip() and not any(text.strip() in value for value in held)]
            continue
        if _HEADER.match(line) or any(line.strip() in value for value in held):
            continue
        stray = _STRAY.match(line)
        if stray:
            out.append(Also(label=stray.group(1), words=stray.group(2)))
        elif line.startswith(" ") and out:            # a continuation of the addition above
            out[-1] = Also(label=out[-1].label, words=f"{out[-1].words}\n{line}")
        else:
            out.append(Also(label="Note", words=line))
    return out


_REPLACED_ONE = re.compile(r"\s*([DM]-\d{1,5})(?:\s*\(((?:[^()]|\([^()]*\))*)\))?\s*")


def _same(did: str) -> str:
    letter, number = did.split("-")
    return f"{letter}-{int(number):03d}"


def replaced_list(text: str | None) -> tuple[list[tuple[str, str | None]], str | None]:
    """What `supersedes` names: ([(id, the replaced part or null)], the text left over). Only a list that starts
    with a number is read as one; anything else stays as written, and "none" says nothing."""
    if text is None or text.strip().rstrip(".").lower() in ("", "none"):
        return [], None
    found: list[tuple[str, str | None]] = []
    at = 0
    while True:
        one = _REPLACED_ONE.match(text, at)
        if one is None:
            break
        found.append((_same(one.group(1)), one.group(2)))
        at = one.end()
        if at >= len(text):
            return found, None
        if text[at] not in ",;":
            break
        at += 1
    # what is left can't be told apart from the list, so the whole text is kept
    return found, text


_CHAT = re.compile(r"^chat [0-9a-f]{8}-[0-9a-f-]{27}")


def plain_source(source: str | None) -> str | None:
    """Where it was said, without the id of a chat."""
    return _CHAT.sub("A chat,", source) if source else None


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?")


def instant(date: str | None) -> str | None:
    """An entry's date as written as ISO 8601 UTC; null where none is written."""
    found = _DATE.match(date or "")
    if found is None:
        return None
    local = datetime.fromisoformat(found.group(0)).replace(tzinfo=WRITTEN_IN)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_NAMED = re.compile(r"\b([DM])-0*(\d+)\b")


def named(texts: Sequence[str | None]) -> list[str]:
    """The decisions the texts name by their numbers, as ids."""
    out: list[str] = []
    for text in texts:
        for letter, number in _NAMED.findall(text or ""):
            did = f"{letter}-{int(number):03d}"
            if did not in out:
                out.append(did)
    return out


# ---- who wrote it -------------------------------------------------------------------------------

@dataclass(frozen=True)
class People:
    user_id: int
    owners: Mapping[int, str]
    users: Mapping[int, str]

    @property
    def owner(self) -> str:
        return next(iter(self.owners.values())) if len(self.owners) == 1 else "an owner"

    def name(self, actor: str | None) -> str:
        """Who made a change, by the store's actor string."""
        kind, _, rest = (actor or "").partition(":")
        if kind == "user" and rest.isdigit():
            return "you" if int(rest) == self.user_id else self.users.get(int(rest), "someone removed")
        if kind == "owner":
            return "you" if self.user_id in self.owners else self.owner
        return "AFClaude"

    def author(self, author: str, type: str | None = None) -> tuple[str, bool]:
        """(name, is the reader's own). Several owners: an entry of "owner" doesn't say which. An editor's or
        manager's entry names them (its type, D-192)."""
        if entries.of_another(type):
            said_by = entries.speakers(type)
            if len(said_by) > 1:        # pieces of several people stand in it: all are named (X3)
                return " and ".join(self.owner if s == "the owner" else s.split('"')[1] for s in said_by), False
            name = said_by[0].split('"')[1]
            return name, name == owner_words.clean_name(self.users.get(self.user_id, ""))
        if author != "owner":
            return "AFClaude", False
        return self.owner, list(self.owners) == [self.user_id]


def people(conn: sqlite3.Connection, user_id: int) -> People:
    users = {int(u["id"]): str(u["label"]) for u in store.list_users(conn)}
    owners = {int(g["user_id"]): users[int(g["user_id"])] for g in store.list_grants(conn)
              if g["scope"] == "owner" and int(g["user_id"]) in users}
    return People(user_id, owners, users)


# ---- what the reader may see --------------------------------------------------------------------

def visible(rows: Sequence[Row], reader: read_views.Reader) -> list[Row]:
    """The entries the reader may see (D-620, D-192)."""
    owner = read_views.is_owner(reader)
    return [r for r in rows
            if (r["project_id"] is None or read_views.sees(reader, r["project_id"]))
            and (owner or r["state"] != "proposed")]


def _newest_first(rows: Sequence[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: (instant(r["date"]) or "", str(r["id"])), reverse=True)


def _holds(r: Row) -> str:
    return str(r["summary"] or r["words"] or "")


def _words_of(r: Row) -> str:
    """What the author said; an entry without quoted words (the task-manager's) is its summary."""
    return str(r["words"] or r["summary"] or "")


def _replaced_state(rows: Sequence[Row]) -> dict[str, Replaced]:
    """Which entries another one replaced, by what `rows` say."""
    out: dict[str, Replaced] = {}
    for r in rows:
        for did, part in replaced_list(r["supersedes"])[0]:
            if out.get(did) != "all":
                out[did] = "all" if part is None else "part"
    return out


# ---- search -------------------------------------------------------------------------------------

def fields(r: Row, project: str, author: str, you: bool) -> list[tuple[str, str]]:
    """Everything a reader can look for in one entry, each with the name the page gives it; the title first."""
    did = str(r["id"])
    letter, number = did.split("-")
    replaced, _left = replaced_list(r["supersedes"])
    every: list[tuple[str, str | None]] = [
        ("Title", r["title"]), ("Number", f"{did} {letter.lower()}-{int(number)}"), ("Words", _words_of(r))]
    every += [(a.label, a.words) for a in extras(r)]
    every += [
        ("What holds", r["summary"]), ("AFClaude's reading", r["interpretation"]), ("Applies to", r["scope"]),
        ("Keywords", ", ".join(r["effective_keywords"])), ("Topics", ", ".join(r["topics"])), ("Project", project),
        ("Decided by", "you" if you else author), ("Said", plain_source(r["source"])),
        ("State", None if r["status"] == "active" else r["status"]), ("Replaces", r["supersedes"]),
        ("Replaces in part", " ".join(part for _d, part in replaced if part))]
    return [(label, text) for label, text in every if text]


def typed_words(q: str) -> list[str]:
    return q.lower().split()[:WORDS_MAX]


def find(entry: Sequence[tuple[str, str]], typed: Sequence[str]) -> list[Hit] | None:
    """None: not every word is in the entry. Else a piece of each field that shows a word the title doesn't.
    Plain substring matching, as the preview's search: nothing typed is a pattern."""
    haystack = " \n ".join(text for _field, text in entry).lower()
    if not all(word in haystack for word in typed):
        return None
    title = entry[0][1].lower()
    found: list[Hit] = []
    for word in typed:
        if word in title or any(word in hit.text.lower() for hit in found):
            continue
        where = next(((label, text) for label, text in entry if word in text.lower()), None)
        if where is None:
            continue
        label, text = where
        at = text.lower().index(word)
        start, end = max(0, at - AROUND), min(len(text), at + len(word) + AROUND)
        found.append(Hit(label=label, text=("... " if start > 0 else "") + text[start:end]
                         + (" ..." if end < len(text) else "")))
    return found


# ---- the list -----------------------------------------------------------------------------------

def build_list(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int,
               params: DecisionsParams) -> DecisionsResponse:
    refs = read_views.projects(conn, reader)
    if params.project:
        read_views.project_ref(conn, reader, params.project)          # 404 without a grant there
    names = {p.id: p.name for p in refs}
    who = people(conn, user_id)
    rows = visible(store.list_decision_entries(conn), reader)
    replaced = _replaced_state(rows)
    if params.project is not None:
        rows = [r for r in rows if (r["project_id"] or 0) == params.project]
    ordered = _newest_first(rows)
    typed = typed_words(params.q or "")
    hits: dict[str, list[Hit]] = {}
    if typed:
        matched = []
        for r in ordered:
            author, you = who.author(r["author"], r["type"])
            project = "all projects" if r["project_id"] is None else names.get(r["project_id"], "")
            found = find(fields(r, project, author, you), typed)
            if found is not None:
                matched.append(r)
                hits[r["id"]] = found
        ordered = matched
    total = len(ordered)
    if params.before is not None:
        at = next((i for i, r in enumerate(ordered) if r["id"] == params.before), None)
        if at is None:
            raise ApiError(422, "validation", "before: no such entry in this list")
        ordered = ordered[at + 1:]
    items: list[DecisionItem] = []
    size = 0
    for r in ordered[:min(params.limit, HITS_MAX) if typed else params.limit]:
        author, you = who.author(r["author"], r["type"])
        item = DecisionItem(
            id=r["id"], title=r["title"], project=r["project_id"], at=instant(r["date"]), by=author, you=you,
            topics=r["topics"], keywords=r["effective_keywords"], proposed=r["state"] == "proposed",
            replaced=replaced.get(r["id"]), hits=hits.get(r["id"], []))
        size += len(item.model_dump_json().encode()) + 1
        if size > PAGE_BYTES and items:
            break
        items.append(item)
    return DecisionsResponse(
        projects=[DecisionProject(id=p.id, name=p.name, color=p.color, highlighted=p.highlighted,
                                  can_write=p.can_write) for p in refs],
        items=items, total=total, next_before=items[-1].id if len(items) < len(ordered) else None)


# ---- one entry ----------------------------------------------------------------------------------

def _changes(conn: sqlite3.Connection, did: str, current: str, who: People) -> tuple[str | None, Stamp | None]:
    """How the entry read before its last change of the text in force, and its last edit."""
    changed: Stamp | None = None
    before: str | None = None
    for row in conn.execute("SELECT ts, actor, before FROM audit_log WHERE target_type = 'decision' "
                            "AND target_id = ? AND action IN ('decision.edit', 'decision.undo') ORDER BY id DESC", (did,)):
        if changed is None:
            changed = Stamp(at=row["ts"], by=who.name(row["actor"]))
        old = json.loads(row["before"]) if row["before"] else {}
        said = old.get("summary") or old.get("words")
        if said and said != current:
            before = str(said)
            break
    return before, changed


def _named_texts(r: Row) -> list[str | None]:
    return [r["title"], r["words"], r["summary"], r["interpretation"], r["scope"], r["supersedes"],
            *(a.words for a in extras(r))]


def _lines(entry: Row, rows: Sequence[Row], every: frozenset[str]) -> list[Line]:
    """What touches `entry`, both ways: its links, what it replaced, then the decisions named in a text. One the
    reader may not see (`every` but not `rows`) is left out altogether; one that is gone says so."""
    seen = {str(r["id"]): r for r in rows}
    did = str(entry["id"])
    out: list[Line] = []
    linked: set[str] = set()

    def add(kind: Kind, other: str, outward: bool, part: str | None = None) -> None:
        linked.add(other)
        row = seen.get(other)
        if row is None and other in every:
            return
        out.append(Line(kind=kind, out=outward, part=part, id=other,
                        title=None if row is None else row["title"],
                        text=None if row is None else _holds(row),
                        project=None if row is None else row["project_id"]))

    kinds: dict[str, Kind] = {"refines": "refines", "requires": "needs", "conflicts": "conflicts"}
    for link in entry["links"]:
        add(kinds[link["kind"]], link["id"], link["direction"] == "out", None)
    for other, part in replaced_list(entry["supersedes"])[0]:
        add("replaces", other, True, part)
    for row in rows:
        for other, part in replaced_list(row["supersedes"])[0]:
            if other == did:
                add("replaces", str(row["id"]), False, part)
    for other in named(_named_texts(entry)):
        if other != did and other not in linked:
            add("names", other, True)
    for row in rows:
        if row["id"] != did and row["id"] not in linked and did in named(_named_texts(row)):
            add("names", str(row["id"]), False)
    return out


def talk(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int, did: str) -> list[MessageOut]:
    """What was written under the entry, with the answers, as far as the reader may see the chat it went to."""
    rows = [m for m in store.decision_messages(conn, did)
            if read_views.sees(reader, read_views.message_project(conn, m["id"]))]
    if not rows:
        return []
    thread = read_views.Thread(rows[0]["id"], None, rows, False, False)
    extra = read_views.extras(conn, reader, datetime.now(timezone.utc), [thread])
    extra = replace(extra, others=read_views.other_writers(conn, rows, user_id))
    return [message_out(m) for m in read_views.messages(conn, thread, extra)]


def _undo(conn: sqlite3.Connection, reader: read_views.Reader, row: Row) -> str | None:
    if not read_views.may_change_decision(reader, row["project_id"]):
        return None
    try:
        _id, old, _linked = actions.chat_change(conn, row)
    except actions.Conflict:
        return None
    return str(old.get("summary", row["summary"]) or old.get("words", row["words"]) or "")


def build_entry(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int, did: str) -> DecisionResponse:
    all_rows = store.list_decision_entries(conn)
    rows = visible(all_rows, reader)
    entry = next((r for r in rows if r["id"] == did), None)
    if entry is None:
        raise ApiError(404, "not_found", "not found")
    who = people(conn, user_id)
    author, you = who.author(entry["author"], entry["type"])
    words = _words_of(entry)
    before, changed = _changes(conn, did, str(entry["summary"] or words), who)
    confirmed = None
    if entry["confirmed_at"]:
        confirmed = Stamp(at=entry["confirmed_at"], by=who.name(entry["confirmed_by"]))
    reading = entry["interpretation"]
    return DecisionResponse(
        id=did, title=entry["title"], words=words, also=extras(entry), rule=entry["summary"],
        reading=None if not reading or reading.strip().rstrip(".").lower() == "none" else reading,
        scope=entry["scope"], by=author, you=you, project=entry["project_id"],
        keywords=entry["effective_keywords"], topics=entry["topics"], source=plain_source(entry["source"]),
        status=None if entry["status"] in (None, "active") else entry["status"],
        supersedes=replaced_list(entry["supersedes"])[1], proposed=entry["state"] == "proposed",
        confirmed=confirmed, before=before, changed=changed, at=instant(entry["date"]),
        version=entry["version"], talk=talk(conn, reader, user_id, did), undo=_undo(conn, reader, entry),
        lines=_lines(entry, rows, frozenset(str(r["id"]) for r in all_rows)))


def _user(call: Call) -> int:
    assert call.principal is not None              # a session endpoint has one
    return call.principal.user_id


async def decisions(call: Call) -> Reply:
    reader = await call.visible_projects()
    params = call.typed_params(DecisionsParams)
    user = _user(call)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_list(conn, reader, user, params)))


async def decision(call: Call) -> Reply:
    reader = await call.visible_projects()
    params = call.typed_params(DecisionParams)
    user = _user(call)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_entry(conn, reader, user, params.id)))


# ---- saying something about one, a new one, and Undo (X3) ----------------------------------------

NOT_YOURS = "Only someone who may write in this project can change its decisions."
NOT_YOURS_ALL = "Only an owner can change a decision that holds for all projects."
TOO_MANY = "Too many messages in one hour. Try again later."
BLANK = "Write something first."
NOWHERE = "There is no task-manager to send this to yet."


def _may(reader: read_views.Reader, project_id: int | None) -> None:
    if not read_views.may_change_decision(reader, project_id):
        raise ApiError(403, "forbidden", NOT_YOURS_ALL if project_id is None else NOT_YOURS)


def _entry(conn: sqlite3.Connection, reader: read_views.Reader, did: str) -> Row:
    """The entry the reader may see, or 404 (also one that was replaced or removed since)."""
    row = next((r for r in visible(store.list_decision_entries(conn), reader) if r["id"] == did), None)
    if row is None:
        raise ApiError(404, "not_found", "This decision is no longer here. It may have been replaced or removed.")
    return row


async def _may_send(call: Call, text: str, nowhere: bool) -> None:
    """What holds for any message before it is posted. `nowhere`: there is no task-manager it could go to."""
    if not text.strip():
        raise ApiError(422, "validation", BLANK)
    if nowhere:
        raise ApiError(422, "validation", NOWHERE)
    by = f"user:{_user(call)}"
    if not await login._db(call.ctx.db_path, lambda conn: inbox.rate_ok(conn, by=by)):
        raise ApiError(429, "rate_limited", TOO_MANY)


def _nowhere(conn: sqlite3.Connection, project_id: int | None) -> bool:
    return project_id is None and permissions.afclaude_project_id(conn) is None


async def decision_new(call: Call) -> Reply:
    body = call.json_body(DecisionMessageRequest)
    reader = await call.visible_projects()
    if body.project is not None and not read_views.sees(reader, body.project):
        raise ApiError(404, "not_found", "not found")
    _may(reader, body.project)

    def look(conn: sqlite3.Connection) -> bool:
        if body.project is not None and store.get_project(conn, body.project, nearest=False) is None:
            raise ApiError(404, "not_found", "not found")
        return _nowhere(conn, body.project)

    nowhere = await login._db(call.ctx.db_path, look)
    await _may_send(call, body.text, nowhere)
    sent = await writes.perform(call, "inbox.post", {"text": body.text, "decision": "new", "project": body.project},
                                wake=True)
    return Reply(DecisionSent(id=sent["id"]))


async def decision_talk(call: Call) -> Reply:
    body, did = call.json_body(DecisionTalkRequest), call.typed_params(DecisionParams).id
    reader = await call.visible_projects()
    row, nowhere = await login._db(call.ctx.db_path, lambda conn: (
        entry := _entry(conn, reader, did), _nowhere(conn, entry["project_id"])))
    _may(reader, row["project_id"])
    await _may_send(call, body.text, nowhere)
    sent = await writes.perform(call, "inbox.post", {"text": body.text, "decision": did}, wake=True)
    return Reply(DecisionSent(id=sent["id"]))


async def decision_undo(call: Call) -> Reply:
    body, did = call.json_body(DecisionUndoRequest), call.typed_params(DecisionParams).id
    reader = await call.visible_projects()
    row = await login._db(call.ctx.db_path, lambda conn: _entry(conn, reader, did))
    _may(reader, row["project_id"])
    await writes.perform(call, "decision.undo", {"decision": did, "version": body.version})
    return Reply(DecisionUndone(id=did))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("decisions", "GET", "/api/v1/decisions", "session", None, DecisionsResponse, decisions,
             "The decisions the reader may see, newest first; with q, those that hold every word, with where.",
             role="viewer", params=DecisionsParams),
    Endpoint("decision", "GET", "/api/v1/decisions/{id}", "session", None, DecisionResponse, decision,
             "One decision in full, with what touches it.", role="viewer", params=DecisionParams),
    # who may is the entry's or the named project's (read_views.may_change_decision): the handler checks it
    Endpoint("decision_new", "POST", "/api/v1/decisions/messages", "session", DecisionMessageRequest, DecisionSent,
             decision_new, "Say a new decision to the task-manager.", idempotent=True, role="viewer",
             no_project_data=True),
    Endpoint("decision_talk", "POST", "/api/v1/decisions/{id}/messages", "session", DecisionTalkRequest,
             DecisionSent, decision_talk, "Write to the task-manager about one decision.", idempotent=True,
             role="viewer", params=DecisionParams, no_project_data=True),
    Endpoint("decision_undo", "POST", "/api/v1/decisions/{id}/undo", "session", DecisionUndoRequest,
             DecisionUndone, decision_undo, "Take back the last change made through a decision's chat.",
             idempotent=True, role="viewer", params=DecisionParams, no_project_data=True),
)
