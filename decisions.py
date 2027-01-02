#!/usr/bin/env python3
"""
decisions.py: the owner's decision store in the DB (D-242; phase 4b of docs/dashboard_design/07_data_model.md
§7.6, D-107/D-151/D-158/D-176). The table is in store.py (DECISIONS_SCHEMA: `decisions`, plus the
FTS5 index `decisions_fts` when the SQLite build has FTS5, else lookups use LIKE), the writes in
actions.py (decision.import for the seeding, decision.keywords, ..., audited). This module parses the Markdown source
for the seeding, and builds what the task-manager reads:

  - DECISIONS.md (local only, gitignored) was the source until the seeding below (phase 4b Q2); since then the
    DB is the only source and the file is neither read nor written (phase 4b Q5 removed the 10-min import, the
    hook's import and `tasks.py decision import`; the file stays on disk for the owner to archive). What is left
    of it is the one-time cut-over: the parser (parse, below: "### D-NNN" / "### M-NNN" entries with the fields of
    their "**Name:** value" lines: Type, Date, Status, Supersedes, Summary, Keywords, Owner's words, Source,
    Scope, Interpretation), `import` (mirrors the file into the table, the seeding's first step; refused once the
    seeding ran) and the seeding itself:
        python3 decisions.py import [--file PATH]
  - the seeding (Q2, the cut-over, run once by the task-manager; it re-keys what the import already holds):
        python3 decisions.py seed --topics F --merges F [--file PATH] [--dry-run]     action decision.seed
  - the D-322 migration (one-off, idempotent; backs the DB up first):
        python3 decisions.py activate-own [--owner-entry ID ...] [--dry-run]         action decision.activate_own (D-322)
    F = two JSON files (see seed_plan): topics {"D-001": ["topic", ...]} for every surviving entry (1-3 each,
    D-284), and merges {"merges": [{title, summary, topics, supersedes, scope?, interpretation?}], "keep": [ids]}.
    The classes: active and partly superseded entries become the DB's own (origin db), unchanged, with their
    topics; superseded, done and expired ones are deleted with the full text in the audit log (D-158, D-286);
    the file's DR-NN entries and non-entry sections get one audit row each; a merge becomes a proposed
    task-manager entry carrying the originals' owner words with their dates, the originals staying in force
    until the owner confirms it (D-104, D-285). Refused before any write: a DB that does not mirror the file,
    a surviving entry without 1-3 topics, a done entry whose Status names a part that stays and that is in no
    merge or `keep`. A backup <db>.preseed-<utc>.bak first, one transaction, the counts per class against the
    file's in the result; meta decisions_source=db, decisions_seed_sha, decision_id_floor, decisions_seeded.
    No undo (Q5: the file is retired; the backup is the way back).
  - keywords: the file's Keywords line, plus the task-manager's own additions and removals
    (`tasks.py decision keywords D-NNN add|remove KW...`, action decision.keywords, D-242). Those are
    kept apart from the file's list.
  - the start list (D-242, D-702, D-704, D-705; start_list.py): every current decision (not done, expired or
    superseded) as one line: id, title (+ the status when it isn't plain "active"), keywords and, for part of
    them, the exact words. The repo's SessionStart hook injects it after a compaction and in a brand-new
    conversation (sources compact, startup, clear; not resume, and so not a run's continue), from the DB only:
        python3 decisions.py hook --part N --of M        (.claude/settings.json)
    Claude Code caps a hook's additionalContext at 10,000 characters, so it is split over M hook commands
    (parts); a list that outgrows them says so in part 1. `tasks.py decision tldr` prints ids and titles only.
  - lookups: `tasks.py decision find KW...` (full entries, keyword or topic matches first, then
    full-text hits), `tasks.py decision show D-NNN`, MCP afclaude_decisions (find/show/propose; a
    find without full=true lists only id, title and topics, D-176/D-284: expand an entry before
    acting on it).
  - native entries (phase 4b Q1, actions.decision_add|edit|expire|delete|confirm|link|topics): written
    in the DB itself (origin 'db'), their text rendered here (render_body) from the fields; an
    owner's words are active at once (D-285), and so are the task-manager's own entries (D-322); only
    a task-manager entry that replaces, rewords or merges an owner's entry (its `supersedes` names one) is
    'proposed' (not in the TLDR) until the owner confirms it.
  - decision questions (phase 4b Q3): an open proposal has one question for the owner
    (actions.ask_decision_question); question_kind / question_text render it in plain words and in full
    (D-263, D-279); owner's and confirmed entries are protected (D-104).

    python3 decisions.py tldr | import [--file PATH] | seed ... | hook --part N --of M
(import and seed are the one-time cut-over)
(the lookups and keyword changes are in tasks.py: `tasks.py decision tldr|find|show|keywords`)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from collections.abc import Sequence
from typing import Any, Optional
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import host  # noqa: E402  (repo_dir: the host path of this checkout)
import start_list  # noqa: E402  (what the SessionStart hook gives)
import store  # noqa: E402  (reads)

DEFAULT_SOURCE = os.environ.get("AFCLAUDE_DECISIONS_FILE") or os.path.join(HERE, "DECISIONS.md")   # the seeding only
IMPORT_ACTOR = "runner:import"
HOOK_SOURCES = ("startup", "compact", "clear")        # D-242: not resume (nor a run's continue)
HOOK_CONTEXT_CAP = 10000                             # Claude Code's cap per hook's additionalContext
FIND_LIMIT = 10                                      # full entries a find prints by default

ENTRY_RE = re.compile(r"^### ((?:D|M)-\d+)\b[ \t]*(.*?)\s*$")
HEADING_RE = re.compile(r"^(#{2,3}) +(.*?)\s*$")
FIELD_RE = re.compile(r"\*\*([^*\n]{1,80}?):\*\*")
TRAIL_RE = re.compile(r"(?:\s*(?:·|\n\s*-|\n\s*---))+\s*$")
# "**Name:**" -> the column (first occurrence wins; addenda and corrections stay in the full text)
FIELDS = {"type": "type", "date": "date", "status": "status", "supersedes": "supersedes",
          "summary": "summary", "keywords": "keywords", "owner's words": "words", "source": "source",
          "scope": "scope"}
STATES = store.DECISION_STATES                       # + proposed: a task-manager change to an owner's entry
CURRENT = ("active", "partial")                      # what the TLDR and a default find show (not proposed)
PROPOSED_STATUS = "proposed (the task-manager's change to an owner's decision, waiting for the owner's confirmation, D-322)"
PROPOSED_PREFIX = "proposed ("                      # an entry made before D-322 says "...own entry... D-285" instead
BERLIN = ZoneInfo("Europe/Berlin")                   # D-031: a Status's "active until" date is Berlin time


SOURCE_META = "decisions_source"                     # 'db' once the seeding ran (Q2); absent = the file
SEED_SHA_META = "decisions_seed_sha"                 # the file's sha256 at the seeding
SEEDED_META = "decisions_seeded"                     # JSON: what the seeding turned into db rows (a record)
TOPICS_MAX = 3                                       # a seeded entry's topics: 1-3 (D-284: a low number)


class SourceError(ValueError):
    """DECISIONS.md can't be imported as it is (no entries, a duplicate id, a mass removal)."""


class IdCollision(SourceError):
    """The file has an entry whose id a native entry already holds (both would be D-NNN): the import
    stops, nothing is written, the owner is alerted (D-235); the file is never edited by code."""


@dataclass
class Entry:
    id: str
    title: str
    section: str
    body: str                                # the full entry text, heading line included
    type: Optional[str] = None
    date: Optional[str] = None
    status: Optional[str] = None
    supersedes: Optional[str] = None
    summary: Optional[str] = None
    words: Optional[str] = None
    source: Optional[str] = None
    scope: Optional[str] = None
    interpretation: Optional[str] = None
    keywords: list[str] = field(default_factory=list)

    def row(self) -> dict[str, Any]:
        d = asdict(self)
        d["state"] = state_of(self.status, self.title)
        return d

    @property
    def has_status(self) -> bool:
        return bool((self.status or "").strip())


TITLE_SUPERSEDED_RE = re.compile(r"\bsuperseded\b", re.IGNORECASE)


# "active until 2026-10-22 19:00 (one-off, D-278)": current until then (a date alone: to its end)
UNTIL_RE = re.compile(r"active until (\d)")
UNTIL_DATE_RE = re.compile(r"active until (\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}:\d{2}))?(?!\d)")


def until_of(status: str) -> Optional[datetime]:
    """The end of an "active until YYYY-MM-DD[ HH:MM]" Status (Berlin time; a date alone ends at
    the next midnight), or None when the Status isn't that. "active until" followed by anything
    but a valid date (e.g. a typo'd one) raises SourceError: the entry's lifetime can't be told."""
    s = status.strip().lower()
    if not UNTIL_RE.match(s):
        return None
    m = UNTIL_DATE_RE.match(s)
    try:
        if m is None:
            raise ValueError("no YYYY-MM-DD[ HH:MM] date")
        if m.group(2):
            return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M").replace(tzinfo=BERLIN)
        return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=BERLIN) + timedelta(days=1)
    except ValueError as e:
        raise SourceError(f"Status {status.strip()!r}: 'active until' needs a valid date "
                          f"(YYYY-MM-DD or YYYY-MM-DD HH:MM, Berlin time): {e}") from e


def state_of(status: Optional[str], title: Optional[str] = None, now: Optional[datetime] = None) -> str:
    """The status line -> active | partial | done | superseded. Anything that isn't plainly done
    or (fully) superseded counts as current: 'active (to build)', 'pending clarification', a
    missing status. 'expired ...' (a one-off whose moment passed, D-278) counts as done, and so
    does 'active until <date>' once that date (Berlin time) is past `now` (default: the current
    time; the stored state follows at the next import, every 10 min and at each session start,
    as a "restated" entry). A handful of early manager entries (M-001..M-010) have no Status line
    at all; when one of those also names its own fate in the title ("... (SUPERSEDED by D-NNN:
    ...)", e.g. M-003) that marker decides instead of defaulting to active (`import_file`'s
    "no_status" list still names every entry with no Status line, marked or not, so the rest stay
    visible too)."""
    s = (status or "").strip().lower()
    if s.startswith("partially superseded"):
        return "partial"
    if s.startswith("superseded"):
        return "superseded"
    if s.startswith("done") or s.startswith("expired"):
        return "done"
    until = until_of(s)
    if until is not None and (now or datetime.now(BERLIN)) >= until:
        return "done"
    if not s and title and TITLE_SUPERSEDED_RE.search(title):
        return "superseded"
    return "active"


def split_keywords(text: str) -> list[str]:
    """'a, b, C' -> ['a', 'b', 'C'] (as written, duplicates by case dropped)."""
    out: list[str] = []
    seen: set[str] = set()
    for k in text.split(","):
        k = " ".join(k.split())
        if k and k.lower() not in seen:
            seen.add(k.lower())
            out.append(k)
    return out


def _fields(e: Entry, text: str) -> None:
    marks = list(FIELD_RE.finditer(text))
    for i, m in enumerate(marks):
        name = m.group(1).strip().lower()
        col = "interpretation" if name.startswith("interpretation") else FIELDS.get(name)
        if col is None:
            continue
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        value = TRAIL_RE.sub("", text[m.end():end]).strip()
        if col == "keywords":
            if not e.keywords:
                e.keywords = split_keywords(value)
        elif getattr(e, col) is None:
            setattr(e, col, value)


def parse(text: str) -> list[Entry]:
    """Every D-NNN / M-NNN entry of DECISIONS.md, in file order. An entry runs from its "### "
    heading to the next "##"/"###" heading; a trailing "---" rule is not part of it."""
    entries: list[Entry] = []
    section = ""
    cur: Optional[Entry] = None
    lines: list[str] = []

    def close() -> None:
        if cur is None:
            return
        while lines and lines[-1].strip() in ("", "---"):
            lines.pop()
        cur.body = "\n".join(lines)
        _fields(cur, "\n".join(lines[1:]))
        entries.append(cur)

    for line in text.split("\n"):
        h = HEADING_RE.match(line)
        if h:
            close()
            cur, lines = None, []
            if h.group(1) == "##":
                section = h.group(2)
                continue
            m = ENTRY_RE.match(line)
            if m:
                cur = Entry(id=m.group(1), title=m.group(2), section=section, body="")
                lines = [line.rstrip()]
            continue
        if cur is not None:
            lines.append(line.rstrip())
    close()
    return entries


def read_source(path: str) -> tuple[str, str]:
    """(text, sha256) of the source file; a missing or unreadable file raises (OSError)."""
    with open(path, "rb") as fh:
        data = fh.read()
    return data.decode("utf-8"), hashlib.sha256(data).hexdigest()


def check_entries(entries: list[Entry], path: str) -> None:
    """Refuse a source that can't be right: no entries, a duplicate id, an entry without a title,
    an "active until" Status without a valid date (until_of)."""
    if not entries:
        raise SourceError(f"{path}: no '### D-NNN' / '### M-NNN' entries")
    seen: set[str] = set()
    for e in entries:
        if e.id in seen:
            raise SourceError(f"{path}: {e.id} appears twice")
        seen.add(e.id)
        if not e.title:
            raise SourceError(f"{path}: {e.id} has no title")
        try:
            until_of(e.status or "")
        except SourceError as err:
            raise SourceError(f"{path}: {e.id}: {err}") from err


# ---------------------------------------------------------------- native entries (Q1)

def now_text() -> str:
    """A native entry's default date: Berlin time to the minute, as the source writes them."""
    return datetime.now(BERLIN).strftime("%Y-%m-%d %H:%M")


ID_RE = re.compile(r"\b[DM]-\d{3,}\b")


def supersedes_ids(text: Optional[str]) -> list[str]:
    """The ids a native proposal replaces (its `supersedes` column: "D-012, D-015"; the ids in the text, in
    order, once each). A file entry's free-text Supersedes line is not read through this."""
    return list(dict.fromkeys(ID_RE.findall(text or "")))


ID_LIST_RE = re.compile(r"^\s*[DM]-\d{3,}(?:\s*,\s*[DM]-\d{3,})*\s*$")


def replaced_ids(text: Optional[str]) -> list[str]:
    """supersedes_ids of a column that is a plain id list (what decision.add writes); free text ("none;
    refines how D-266 ...", an old entry's prose) names no replaced entry, so it is []."""
    return supersedes_ids(text) if ID_LIST_RE.match(text or "") else []


def of_another(type: Optional[str]) -> bool:
    """An entry's type names an editor or a manager (D-192), whose words it holds."""
    return bool(type) and str(type).startswith(('editor "', 'manager "', 'person "'))


_SPEAKER_RE = re.compile(r'(?:editor|manager|person) "[^"]*"|the owner')


def speakers(type: Optional[str]) -> list[str]:
    """Whose words an entry holds, by its type: editors and managers, and "the owner" (D-192)."""
    return _SPEAKER_RE.findall(str(type)) if of_another(type) else ["the owner"]


def type_of(said_by: Sequence[str]) -> str:
    """The type of an entry that holds the words of `said_by` (speakers): another's name goes first, so
    of_another sees it, the owner's last."""
    others = [s for s in dict.fromkeys(said_by) if s != "the owner"]
    if not others:
        return "owner"
    return " and ".join(others + (["the owner"] if "the owner" in said_by else []))


def words_label(type: Optional[str]) -> str:
    """Whose words an entry holds: the owner's, or those of the editor or manager its type names (D-192)."""
    return f"Words of the {type}" if of_another(type) else "Owner's words"


def render_body(did: str, title: str, *, type: Optional[str], date: Optional[str], status: Optional[str],
                summary: Optional[str], words: Optional[str], source: Optional[str], scope: Optional[str],
                interpretation: Optional[str], supersedes: Optional[str] = None) -> str:
    """The entry text of a native decision, in the source's shape ("### D-NNN title", one
    "- **Name:** value" line per field that is set), so show, find and the full-text index treat
    it like an imported one. Topics and links are kept apart from the text."""
    lines = [f"### {did} {title}"]
    for name, value in (("Type", type), ("Date", date), ("Summary", summary),
                        (words_label(type), f'"{words}"' if words else None), ("Source", source),
                        ("Scope", scope), ("Status", status), ("Supersedes", supersedes),
                        ("Interpretation (task-manager, not binding)", interpretation)):
        if value:
            lines.append(f"- **{name}:** {value}")
    return "\n".join(lines)



# ---------------------------------------------------------------- decision questions (Q3)

PROPOSAL_CHOICES = ("approve", "edit", "reject")      # a proposed entry (the only kind of decision question)
QUESTION_TITLE_MAX = 120


def question_kind(d: dict[str, Any]) -> Optional[str]:
    """What the owner is asked about entry `d`: "proposal" (state proposed: a task-manager entry that changes
    an owner's decision), None (nothing: an owner's entry, an active task-manager entry, which needs no
    confirmation since D-322, any other state)."""
    return "proposal" if d["state"] == "proposed" and not store.decision_open_conflicts(d) else None


def _entry_lines(d: dict[str, Any]) -> list[str]:
    """One entry in plain words: id, title and date, its summary, the owner's words and the source."""
    out = [f"{d['id']}: {d['title']}" + (f" ({d['date']})" if d.get("date") else "")]
    if d.get("summary"):
        out.append(d["summary"])
    if d.get("words"):
        label = words_label(d.get("type"))
        out.append(f"{'The owner' + chr(39) + 's words' if label.startswith('Owner') else label}: \"{d['words']}\"")
    if d.get("source"):
        out.append(f"Source: {d['source']}")
    return out


def question_text(d: dict[str, Any], replaced: list[dict[str, Any]]) -> tuple[str, str]:
    """(title, text) of the question about proposal `d` (plain words, nothing cut: D-263, D-279). `replaced`:
    the entries it replaces, each with its own title, date and the owner's words."""
    head = d["title"] if len(d["title"]) <= QUESTION_TITLE_MAX else d["title"][:QUESTION_TITLE_MAX - 1] + "…"
    title = f"Approve {d['id']}: {head}"
    yours = all(e.get("project_id") is None for e in (d, *replaced))     # as in conflict_text (D-735)
    whose = "your" if yours else "this project's"
    lines = [f"Approve this change to {whose} decisions the task-manager proposes?", "", *_entry_lines(d)]
    if replaced:
        lines += ["", "It replaces these entries, which are deleted when you approve it:"]
        for o in replaced:
            lines += [""] + _entry_lines(o)
    lines += ["", f"approve: it becomes {whose} decision" + (" and the entries above are deleted" if replaced else "")
              + ". edit: you rewrite its summary, then it is approved. reject: it is deleted and "
              + ("the entries above stay." if replaced else "nothing else changes.")]
    return title, "\n".join(lines)


# ---------------------------------------------------------------- how a decision is written (D-604, D-607)
# The one source: HOW_CORE into the MCP server's INSTRUCTIONS (printed at every start, also in sessions outside
# AFClaude, D-068), HOW_FULL into afclaude_decisions' description, `decision add --help` and the refusals.
TITLE_MAX = 80
HOW_CORE = ("Decisions (in AFClaude work only, never record on your own elsewhere): record what the owner states "
            "at once, in their exact, whole words (their 'maybe' is a wish to carry out); a brief title on where it is relevant, never the rule; search "
            "words as keywords; a conflict is settled only by the owner. Full rules: afclaude_decisions, or "
            "`tasks.py decision add --help`.")
HOW_FULL = ("Writing a decision: record each thing the owner states at once, every part, in their exact, whole "
            "words. A message that only asks something is no decision: answer it, store nothing (a question that "
            "carries a wish or a rule is one). A 'maybe' of theirs is a wish to carry out (\"do it\", said politely): going against "
            "it is a conflict; it is open only where they add that something else might be better or that Claude may "
            "find something better. Title: a few words on where it is relevant (area, thing), never the "
            f"rule, at most {TITLE_MAX} characters. Good: 'Export button colour'. Bad: 'The export button is "
            "always green, never red'. Keywords: other words one would search for. Topics and keywords only help to find "
            "it: it holds wherever its words fit, never leave one aside for its topics; one about the page that also "
            "says what the server must do gets the topic backend too. Judge each close entry listed: "
            "fits, refines, replaces:QUOTE, conflicts. Only the owner settles a conflict. Load your area once at "
            "session start (area TOPIC).")


class TitleTooLong(ValueError):
    """A title over TITLE_MAX: nothing was saved, nothing typed is lost (never cut)."""


def check_title(title: str) -> None:
    if len(title) > TITLE_MAX:
        raise TitleTooLong(f"NOT SAVED: the title has {len(title)} characters, at most {TITLE_MAX}. Repeat the same "
                           f"call with a shorter title; nothing else changes and nothing is cut.\n{HOW_FULL}")


def area_text(entries: list[dict[str, Any]], topics: list[str], page: int = 1, after: Optional[str] = None,
              seen: Sequence[str] = ()) -> str:
    """One page of the topics' current decisions, short (start_list.area_page). `entries`: every entry the caller may
    see."""
    now = [d for d in entries if d["state"] in CURRENT]
    waiting = sorted(d["id"] for d in entries if d["state"] == "proposed" and set(d["topics"]) & set(topics))
    return start_list.area_page(now, {d["id"]: tldr_line(d) for d in now}, topics, page, after, seen, waiting)


# ---------------------------------------------------------------- judging a new entry (D-588, D-593)

VERDICTS = ("fits", "refines", "replaces", "conflicts")


class Unjudged(ValueError):
    """decision add without everything it needs: nothing was saved. `missing` are the entries still to judge,
    `shown` every entry the list held (what --none-touch names)."""

    def __init__(self, text: str, missing: list[str], shown: list[str]) -> None:
        super().__init__(text)
        self.missing, self.shown = missing, shown


def unjudged_text(missing: list[dict[str, Any]], shown: list[str], problems: list[str]) -> str:
    """The refusal: what is missing, then every entry still to judge in full."""
    out = ["NOT SAVED (nothing is lost: repeat the same call with what is asked for)."] + problems
    if missing:
        out += [f"{len(missing)} current decisions could be about the same thing. Judge each: fits | refines (the new "
                "one makes it more precise) | replaces:QUOTE (the owner knowingly changes it: QUOTE is the part of "
                "the new words that shows it) | conflicts (both stay, neither holds, the owner is asked).",
                "CLI: --judge ID=VERDICT per entry, or --none-touch \"WHY\" --shown " + ",".join(shown)
                + " if none of them touches this.",
                "MCP: judged={\"ID\": \"VERDICT\"}, or none_touch=\"WHY\" with shown=[...]."]
        for d in missing:
            out += ["", d["body"]]
            out.append(f"- (state: {d['state']})")
            out += [f"- ({m})" for m in store.decision_marks(d)]
    out += ["", HOW_FULL]
    return "\n".join(out)


def _whose(d: dict[str, Any], yours: bool) -> list[str]:
    """`yours`: only the owner reads the question, so their words are "your words"."""
    out = [f"\"{d['title']}\""]
    theirs = "Your words" if yours else "Owner's words"
    said = f"Words of the {d['type']}" if of_another(d.get("type")) else theirs         # D-192
    if d.get("words") and d["author"] == "owner":
        out.append(f"{said}: \"{d['words']}\"")
    else:
        own = "This one is the task-manager's own, not " + ("your words" if yours else "the owner's words")
        out.append(own + (f": {d['summary']}" if d.get("summary") else "."))
    out.append(f"({d['id']})")
    return out


def _from(d: dict[str, Any], with_time: bool) -> str:
    """"from 25.12." (with the time when both are of one day) of an entry's date."""
    day = str(d.get("date") or "")
    m = re.match(r"\d{4}-(\d\d)-(\d\d)(?:[ T](\d\d:\d\d))?", day)
    if m is None:
        return "with no date"
    return f"from {m[2]}.{m[1]}." + (f" {m[3]}" if with_time and m[3] else "")


def conflict_text(new: dict[str, Any], old: dict[str, Any]) -> tuple[str, str, list[str]]:
    """(title, text, choices) of the question about two entries that contradict each other (D-263): plain
    words, the ids only small in the text."""
    same = str(new.get("date"))[:10] == str(old.get("date"))[:10]
    title = "Two decisions contradict each other: which one holds?"
    yours = new.get("project_id") is None and old.get("project_id") is None    # a project's editors read it (D-735)
    lines = ["Two decisions contradict each other. Neither is followed until this is settled.", "",
             f"The newer one, {_from(new, same)}:", *_whose(new, yours), "",
             f"The older one, {_from(old, same)}:", *_whose(old, yours), "",
             "Pick the one that holds (the other one is removed), or write how it should be."]
    return title, "\n".join(lines), [f"The newer one, {_from(new, same)}", f"The older one, {_from(old, same)}"]


# ---------------------------------------------------------------- the seeding (Q2)

class SeedRefused(ValueError):
    """The seeding's preconditions aren't met (every problem listed): nothing was written."""


DRIFT_RE = re.compile(r"^### (DR-\d+)\b[ \t]*(.*?)\s*$")
PREAMBLE = "(before the first heading)"
# a done entry whose Status still names a part that stays in force ("done (the guard stays active)"); an
# "active until <date>" one-off is not that
ACTIVE_PART_RE = re.compile(r"\b(active|stays?|remains?|still|continues?|later)\b", re.IGNORECASE)
ACTIVE_UNTIL_RE = re.compile(r"active until \d{4}-\d{2}-\d{2}(?:[ T]\d{1,2}:\d{2})?", re.IGNORECASE)


@dataclass
class Block:
    """A part of DECISIONS.md that is not a D-/M- entry: a DR-NN drift entry, or a section (a "##" heading or
    another "###" with its text; the text before the first heading)."""
    kind: str                                # drift | section
    id: str                                  # DR-NN, or the heading
    text: str                                # heading line included
    empty: bool                              # nothing but the heading (the structure the entries' section keeps)


def split_blocks(text: str) -> list[Block]:
    """Everything of the source that parse() does not return as an entry, in file order: each "##" heading,
    each "###" that is no D-/M- entry, and the text before the first heading, with the text up to the next
    heading. A trailing "---" rule is not part of it."""
    out: list[Block] = []
    cur: Optional[tuple[str, str, list[str]]] = ("section", PREAMBLE, [])

    def close() -> None:
        if cur is None:
            return
        kind, bid, lines = cur
        while lines and lines[-1].strip() in ("", "---"):
            lines.pop()
        if lines:
            out.append(Block(kind, bid, "\n".join(lines), empty=bid != PREAMBLE and len(lines) == 1))

    for line in text.split("\n"):
        h = HEADING_RE.match(line)
        if h:
            close()
            if h.group(1) == "###" and ENTRY_RE.match(line):
                cur = None
                continue
            d = DRIFT_RE.match(line)
            cur = ("drift", d.group(1), [line.rstrip()]) if d else ("section", h.group(2), [line.rstrip()])
            continue
        if cur is not None:
            cur[2].append(line.rstrip())
    close()
    return out


@dataclass
class Merge:
    """A merge of the seeding: the task-manager's rewording of several entries, a proposal the owner
    confirms (D-285); confirming it deletes the originals (`supersedes`)."""
    title: str
    summary: str
    topics: list[str]
    supersedes: list[str]
    words: Optional[str]                     # the originals' owner words, verbatim, with id and date
    scope: Optional[str] = None
    interpretation: Optional[str] = None


@dataclass
class SeedPlan:
    file: str
    sha: str
    entries: list[Entry]
    classes: dict[str, str]                  # entry id -> active | partial | done | expired | superseded
    survive: list[str]                       # become db rows, in file order
    delete: list[str]                        # deleted with their full text in the audit log
    keep: list[str]
    topics: dict[str, list[str]]             # every surviving entry's topics
    merges: list[Merge]
    blocks: list[Block]
    floor: int                               # the file's highest D-number

    def counts(self) -> dict[str, Any]:
        """The classes against the file's own numbers; balanced = every entry is accounted for once."""
        by = {c: sum(1 for v in self.classes.values() if v == c)
              for c in ("active", "partial", "done", "expired", "superseded")}
        merged = {i for m in self.merges for i in m.supersedes}
        return {"file": {"entries": len(self.entries), "drift_entries": sum(b.kind == "drift" for b in self.blocks),
                         "sections": sum(b.kind == "section" and not b.empty for b in self.blocks),
                         "headings_only": sum(b.empty for b in self.blocks)},
                "classes": by,
                "become_db_rows": len(self.survive),
                "of_which_kept": len(self.keep), "of_which_merge_originals": len(merged),
                "deleted": len(self.delete), "proposals": len(self.merges),
                "audit_only": sum(not b.empty for b in self.blocks),
                "balanced": len(self.survive) + len(self.delete) == len(self.entries)}


def expired_status(status: Optional[str]) -> bool:
    """A one-off whose moment passed: "expired ..." or an "active until <date>" that is past (D-278)."""
    s = (status or "").strip().lower()
    return s.startswith("expired") or until_of(s) is not None


def merge_words(originals: list[Entry]) -> Optional[str]:
    """The originals' owner words as written, each with its id and date: what a merge's proposal carries."""
    parts = [f"{e.id} ({e.date or 'undated'}): {e.words}" for e in originals if e.words]
    return " | ".join(parts) or None


def load_seed_files(topics_path: str, merges_path: str) -> tuple[Any, list[Any], Any]:
    """The two JSON files of the seeding: topics {"D-001": ["topic", ...], ...} and merges
    {"merges": [{"title", "summary", "topics", "supersedes", "scope"?, "interpretation"?}, ...],
    "keep": ["D-094", ...]} -> (topics, merges, keep)."""
    def load(path: str, what: str) -> Any:
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError) as e:
            raise SeedRefused(f"can't read the {what} file {path}: {e}") from e
    topics = load(topics_path, "topics")
    merges = load(merges_path, "merges")
    if not isinstance(merges, dict) or set(merges) - {"merges", "keep"}:
        raise SeedRefused(f"the merges file {merges_path} must be a JSON object with only 'merges' and 'keep'")
    ms = merges.get("merges", [])
    if not isinstance(ms, list):
        raise SeedRefused(f"the merges file {merges_path}: 'merges' must be a list")
    return topics, ms, merges.get("keep", [])


def _topic_list(value: Any, who: str, problems: list[str]) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        problems.append(f"{who}: topics must be a list of 1-{TOPICS_MAX} strings")
        return []
    try:
        out = list(dict.fromkeys(store.decision_topic(t) for t in value))
    except ValueError as e:
        problems.append(f"{who}: {e}")
        return []
    if not 1 <= len(out) <= TOPICS_MAX:
        problems.append(f"{who}: {len(out)} topics, needs 1-{TOPICS_MAX} (D-284)")
        return []
    return out


def seed_plan(conn: sqlite3.Connection, path: str, topics: Any, merges: list[Any], keep: Any) -> SeedPlan:
    """Check every precondition of the seeding and work out what it does; reads only. Refused
    (SeedRefused, all problems listed) when: the DB doesn't mirror the file (run the import first); a
    surviving entry has no topics or more than TOPICS_MAX; a done entry whose Status names a part that
    stays in force is in no merge and not in `keep`; a merge or keep names an id that isn't there, is
    superseded, or is used twice."""
    try:
        text, sha = read_source(path)
    except (OSError, UnicodeDecodeError) as err:
        raise SeedRefused(f"can't read {path}: {err}") from err
    entries = parse(text)
    check_entries(entries, path)
    by_id = {e.id: e for e in entries}
    rows = {r["id"]: r for r in store.list_decision_entries(conn) if r["origin"] == "file"}
    clash = sorted(r[0] for r in conn.execute("SELECT id FROM decisions WHERE origin = 'db'") if r[0] in by_id)
    if clash:
        raise IdCollision(f"{path}: {', '.join(clash)} is in the file and is also a native entry")
    new = [i for i in by_id if i not in rows]
    gone = [i for i in rows if i not in by_id]
    stale = [i for i, e in by_id.items() if i in rows and (
        rows[i]["body_sha256"] != store.sha256_text(e.body) or rows[i]["state"] != e.row()["state"]
        or rows[i]["keywords"] != e.keywords)]
    if new or gone or stale:
        raise SeedRefused("the DB does not mirror the file: run `python3 decisions.py import` first "
                          f"(in the file only: {', '.join(new[:10]) or '-'}; in the DB only: "
                          f"{', '.join(gone[:10]) or '-'}; differing: {', '.join(stale[:10]) or '-'})")
    problems: list[str] = []
    classes: dict[str, str] = {}
    for e in entries:
        st = e.row()["state"]
        classes[e.id] = ("expired" if expired_status(e.status) else "done") if st == "done" else st
    used: set[str] = set()
    ms: list[Merge] = []
    allowed = {"title", "summary", "topics", "supersedes", "scope", "interpretation"}
    for n, m in enumerate(merges, 1):
        who = f"merge {n}"
        if not isinstance(m, dict) or set(m) - allowed or not {"title", "summary", "topics", "supersedes"} <= set(m):
            problems.append(f"{who}: an object with title, summary, topics, supersedes (and scope, "
                            "interpretation at most)")
            continue
        who = f"merge {n} ({str(m['title'])[:40]})"
        sup = m["supersedes"]
        if not isinstance(sup, list) or not sup or not all(isinstance(i, str) for i in sup):
            problems.append(f"{who}: supersedes must be a list of entry ids")
            continue
        for i in sup:
            if i not in by_id:
                problems.append(f"{who}: {i} is not in the file")
            elif classes[i] == "superseded":
                problems.append(f"{who}: {i} is superseded already")
            elif i in used:
                problems.append(f"{who}: {i} is in another merge")
        used.update(sup)
        try:
            title = store._text(m["title"], "title", required=True)
            summary = store._text(m["summary"], "summary", required=True)
            scope = store._text(m.get("scope"), "scope")
            interp = store._text(m.get("interpretation"), "interpretation")
        except ValueError as err:
            problems.append(f"{who}: {err}")
            continue
        tops = _topic_list(m["topics"], who, problems)
        ms.append(Merge(title, summary, tops, [i for i in sup if i in by_id],
                        merge_words([by_id[i] for i in sup if i in by_id]), scope, interp))
    kept: list[str] = []
    if not isinstance(keep, list) or not all(isinstance(i, str) for i in keep):
        problems.append("keep: a list of entry ids")
    else:
        for i in dict.fromkeys(keep):
            if i not in by_id:
                problems.append(f"keep {i}: not in the file")
            elif classes[i] in ("active", "partial"):
                problems.append(f"keep {i}: it is {classes[i]}, it stays anyway")
            elif i in used:
                problems.append(f"keep {i}: it is in a merge")
            else:
                kept.append(i)
    covered = used | set(kept)
    for e in entries:
        if classes[e.id] == "done" and e.id not in covered and ACTIVE_PART_RE.search(
                ACTIVE_UNTIL_RE.sub("", e.status or "")):
            problems.append(f"{e.id} is done but its Status names a part that stays ({e.status!r}): cover it "
                            "with a merge or list it under keep")
    survive = [e.id for e in entries if classes[e.id] in ("active", "partial") or e.id in covered]
    if not isinstance(topics, dict):
        problems.append("topics: an object {id: [topics]}")
        topics = {}
    tmap: dict[str, list[str]] = {}
    for i in survive:
        if i not in topics:
            problems.append(f"{i} has no topics (D-284: 1-{TOPICS_MAX} per surviving entry)")
        else:
            tmap[i] = _topic_list(topics[i], i, problems)
    for i in topics:
        if i not in survive:
            problems.append(f"topics for {i}, which does not survive the seeding")
    if problems:
        raise SeedRefused(f"the seeding is refused, nothing was written ({len(problems)} problems):\n  - "
                          + "\n  - ".join(problems))
    top = max((int(e.id[2:]) for e in entries if e.id.startswith("D-")), default=0)
    return SeedPlan(path, sha, entries, classes, survive, [e.id for e in entries if e.id not in survive],
                    kept, tmap, ms, split_blocks(text), top)


def source_of(conn: sqlite3.Connection) -> str:
    """'db' once the seeding ran (the DB is the only source, the file is no longer imported), else 'file'."""
    return "db" if store.get_meta(conn, SOURCE_META) == "db" else "file"


def seed(topics_path: Optional[str], merges_path: Optional[str], *, db_path: Optional[str] = None,
         path: Optional[str] = None, dry_run: bool = False) -> dict[str, Any]:
    """The seeding (action decision.seed, CLI only): checks everything first (a dry run of the action), then
    backs the database up (<db>.preseed-<utc>.bak, store._backup_copy) and runs it in one transaction.
    -> the action's result (counts per class against the file's)."""
    import actions
    import identity
    if not topics_path or not merges_path:
        raise SeedRefused("seed needs --topics FILE and --merges FILE")
    topics, merges, keep = load_seed_files(topics_path, merges_path)
    params: dict[str, Any] = {"dry_run": True, "path": os.path.abspath(path or DEFAULT_SOURCE), "topics": topics,
                              "merges": merges, "keep": keep}
    conn = store.connect(db_path)
    try:
        report: dict[str, Any] = actions.perform(conn, "decision.seed", params, actor=identity.cli_identity(conn).actor, via="cli")
        if dry_run:
            return report
        params["dry_run"] = False
        db_file = store._db_file(conn)
        if db_file is None:
            raise SeedRefused("the database is not a file: no backup can be made")
        params["backup"] = store._backup_copy(conn, db_file, "preseed")
        result: dict[str, Any] = actions.perform(conn, "decision.seed", params, actor=identity.cli_identity(conn).actor, via="cli")
        return result
    finally:
        conn.close()


def activate_own(owner_entries: Optional[list[str]] = None, *, db_path: Optional[str] = None,
                 dry_run: bool = False) -> dict[str, Any]:
    """The D-322 migration (action decision.activate_own, CLI only): a dry run of the action first, then the
    database is backed up (<db>.pred322-<utc>.bak, store._backup_copy) and the action runs in one transaction.
    -> the action's result (which entries go active, which questions close, which stay proposed)."""
    import actions
    import identity
    params: dict[str, Any] = {"dry_run": True, "owner_entries": owner_entries or []}
    conn = store.connect(db_path)
    try:
        report: dict[str, Any] = actions.perform(conn, "decision.activate_own", params, actor=identity.cli_identity(conn).actor, via="cli")
        if dry_run or not (report["active"] or report["active_as_owners"]):
            return dict(report, dry_run=dry_run)
        db_file = store._db_file(conn)
        if db_file is None:
            raise SeedRefused("the database is not a file: no backup can be made")
        params["dry_run"] = False
        report["backup"] = store._backup_copy(conn, db_file, "pred322")
        result: dict[str, Any] = actions.perform(conn, "decision.activate_own", params, actor=identity.cli_identity(conn).actor, via="cli")
        return dict(result, backup=report["backup"])
    finally:
        conn.close()


# ---------------------------------------------------------------- import

def import_file(path: Optional[str] = None, db_path: Optional[str] = None, actor: str = IMPORT_ACTOR,
                via: str = "runner", force: bool = False,
                conn: Optional[sqlite3.Connection] = None) -> dict[str, Any]:
    """The seeding's first step: mirror the source file into the decisions table (actions.decision_import,
    audited). -> {"file", "sha256", "entries", "added", "changed", "removed", "unchanged"}. Once the seeding
    ran (Q2) the file is retired and this is refused (decisions.SourceError, Q5)."""
    import actions
    own = conn is None
    c = conn if conn is not None else store.connect(db_path)
    try:
        r: dict[str, Any] = actions.perform(c, "decision.import",
                                            {"path": os.path.abspath(path or DEFAULT_SOURCE), "force": force},
                                            actor=actor, via=via)
        return r
    finally:
        if own:
            c.close()


# ---------------------------------------------------------------- output

STATE_TAGS = {"active": "", "partial": "partly superseded", "done": "done", "superseded": "superseded",
              "proposed": "proposed"}


def tldr_line(row: dict[str, Any]) -> str:
    """'D-NNN title', plus ' [partly superseded]' etc. when the state isn't active (the status
    line's details, e.g. 'active (to build)', are in the full entry; a TLDR line stays short)."""
    tag = STATE_TAGS[row["state"]]
    return f"{row['id']} {row['title']}" + (f" [{tag}]" if tag else "") + store.decision_tags(row)


def tldr_lines(conn: sqlite3.Connection) -> list[str]:
    """One line per current decision (active or partly superseded), in file order."""
    return [tldr_line(r) for r in store.decision_titles(conn, CURRENT)]


TLDR_HEAD = ("[AFClaude decisions TLDR (D-242): every current decision as its id and title; all "
             "are active unless marked [partly superseded]. A title names the topic only: before acting on a "
             "decision or putting it in a brief, read it in full: `python3 tasks.py decision show D-NNN` "
             "or `tasks.py decision find KEYWORD...` (MCP afclaude_decisions; find also matches topics). Add or "
             "fix keywords when a lookup misses: `tasks.py decision keywords D-NNN add|remove KW`.]")


def tldr_text(lines: list[str]) -> str:
    return "\n".join([TLDR_HEAD] + lines)


# ---------------------------------------------------------------- the SessionStart hook

def rules_hooked(cwd: str) -> bool:
    """Only a session started in this checkout's root gets the TLDR (as keepalive.rules_hooked)."""
    try:
        return bool(cwd) and os.path.realpath(cwd) == os.path.realpath(host.repo_dir())
    except (OSError, ValueError):
        return False


def start_list_now(conn: sqlite3.Connection, directory: str, of: int) -> start_list.StartList:
    """The start list a session started now in `directory` gets over `of` hook parts."""
    entries = store.list_decision_entries(conn, CURRENT)
    work, why = start_list.categories_in_work(conn, directory)
    return start_list.build(entries, {d["id"]: tldr_line(d) for d in entries}, work, of, why)


def words_room(conn: sqlite3.Connection, directory: str, of: Optional[int] = None) -> dict[str, int]:
    """How full the start list is, in characters of exact words (D-711: exact words dropping out, wanted > shown, is
    the limit at which the tidy-up is offered): {"wanted": all it would carry, "shown": what it does, "limit": what
    there is room for, "parts"}. `of`: the hook parts, by default the ones `directory` is set up with."""
    of = start_list.hook_parts(directory) if of is None else of
    got = start_list_now(conn, directory, of)
    return {"wanted": got.wanted, "shown": got.words, "limit": got.limit, "parts": of}


def hook_output(part: int, of: int, hook_input: dict[str, Any], db_path: Optional[str] = None,
                project_dir: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The SessionStart hook's JSON for part `part` of `of`, or None (nothing injected): another
    source (resume), a session outside this repo's root, or an empty part. The start list (start_list.py) is
    built from the DB only (no import, Q5). A failure never fails the session start: the context then says what failed and
    what to do."""
    if hook_input.get("source") not in HOOK_SOURCES:
        return None
    cwd = hook_input.get("cwd") or project_dir or os.getcwd()
    if not rules_hooked(str(cwd)):
        return None
    try:
        conn = store.connect(db_path)
        try:
            chunk = start_list_now(conn, str(cwd), of).parts[part - 1]
        finally:
            conn.close()
        if not chunk:
            return None
        text = start_list.text(chunk, part, of)
    except Exception as e:   # noqa: BLE001 - a hook must never fail the session start
        if part != 1:
            return None          # part 1 reports it (once, not per part)
        what = f"[AFClaude decisions, start list (D-242): could NOT be built ({type(e).__name__}: {e}). Tell the owner. "
        text = what + ("Until it is fixed, look decisions up with `python3 tasks.py decision find "
                       "KEYWORD...` before design or planning work (the DB holds them).]")
        sys.stderr.write(f"decisions hook: {type(e).__name__}: {e}\n")
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def print_hook(part: int, of: int) -> int:
    """The hook command: reads the hook input (stdin JSON), prints the hook JSON, always exits 0."""
    try:
        raw = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
        hook_input = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        hook_input = {}
    out = hook_output(part, of, hook_input if isinstance(hook_input, dict) else {},
                      project_dir=os.environ.get("CLAUDE_PROJECT_DIR"))
    if out is not None:
        print(json.dumps(out))
    return 0


# ---------------------------------------------------------------- CLI

def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="AFClaude decision store (D-242).")
    ap.add_argument("--db", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("import", help="the seeding's first step: mirror DECISIONS.md into the DB (refused after the seeding; the file is not changed)")
    i.add_argument("--file", default=None, help=f"the source (default {DEFAULT_SOURCE})")
    i.add_argument("--force", action="store_true", help="allow removing more than half of the entries")
    h = sub.add_parser("hook", help="the SessionStart hook: one part of the TLDR as hook JSON (stdin: hook input)")
    h.add_argument("--part", type=int, required=True)
    h.add_argument("--of", type=int, required=True)
    sub.add_parser("tldr", help="the TLDR as the hook shows it (no import)")
    sd = sub.add_parser("seed", help="the one-time cut-over: the DB becomes the only source (Q2); see docs/phase4_plan.md")
    sd.add_argument("--topics", default=None, help="JSON file: {\"D-001\": [\"topic\", ...], ...} for every surviving entry")
    sd.add_argument("--merges", default=None, help="JSON file: {\"merges\": [...], \"keep\": [...]}")
    sd.add_argument("--file", default=None, help=f"the source (default {DEFAULT_SOURCE})")
    sd.add_argument("--dry-run", action="store_true", help="check and count, write nothing")
    ao = sub.add_parser("activate-own", help="the D-322 migration: the task-manager's entries that change no "
                        "owner's decision become active, their questions close; --dry-run first")
    ao.add_argument("--owner-entry", action="append", default=[], metavar="ID",
                    help="a task-manager entry that records the owner's own answer (active and confirmed; repeat)")
    ao.add_argument("--dry-run", action="store_true", help="list what would change, write nothing")
    args = ap.parse_args(argv)
    if args.cmd == "hook":
        if not 1 <= args.part <= args.of:
            ap.error("--part must be 1..--of")
        return print_hook(args.part, args.of)
    try:
        if args.cmd == "seed":
            print(json.dumps(seed(args.topics, args.merges, db_path=args.db, path=args.file,
                                  dry_run=args.dry_run), indent=1, ensure_ascii=False))
            return 0
        if args.cmd == "activate-own":
            print(json.dumps(activate_own(args.owner_entry, db_path=args.db, dry_run=args.dry_run),
                             indent=1, ensure_ascii=False))
            return 0
        if args.cmd == "import":
            import identity
            print(json.dumps(import_file(args.file, args.db, actor=identity.cli_actor(args.db), via="cli", force=args.force),
                             indent=1, ensure_ascii=False))
            return 0
        conn = store.connect(args.db)
        try:
            print(tldr_text(tldr_lines(conn)))
        finally:
            conn.close()
        return 0
    except (store.DBError, sqlite3.Error) as err:
        print(f"error: database: {err}", file=sys.stderr)
        return 1
    except (OSError, ValueError, LookupError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    import actions
    sys.exit(actions.proposed_exit(main))
