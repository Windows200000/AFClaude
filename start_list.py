#!/usr/bin/env python3
"""
start_list.py: what a cleared session gets of the owner's decisions at its start (D-702, D-704, D-705), and the
reminder when the task-manager touches a category it has not loaded.

The start list (decisions.hook_output gives it to the SessionStart hook's parts, .claude/settings.json): one line
per current decision, `D-NNN title | keywords | "the exact words"`. The words come in two steps, always whole:
  1. every decision of the categories in work, which the last hand-off of this directory's project names
     (its field `categories`); they are then loaded, no `decision area` needed;
  2. the others that are not about the dashboard's pages (PAGE_TOPICS), the shortest first, as long as all words
     together stay within WORDS_MAX characters and the hook's parts have room.
A line without its words ends in TITLE_ONLY: the title says where a decision is relevant, never the rule (D-176).
If the parts can't hold the words of every category in work, whole categories are left out and named as not loaded.

Loaded, and told (category_note): read from the session's own transcript, since its last compaction: the start
list's line LOADED_HERE, the first line of `decision area` (decisions.area_text) and the note itself. Nothing is
stored, so a /clear starts anew by itself, and a category is loaded and named once (D-619).
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional

import store

WORDS_MAX = 40_000       # characters of exact words, about 20% on top of the rest (1.1.2027: 2.76 characters a token)
PAGE_TOPICS = frozenset({"dashboard", "ui"})     # their words come with their category only
TITLE_ONLY = "(title only)"
PART_MAX = 9_950         # characters of one hook part, its header included (Claude Code's cap is 10,000)
SHOW = "python3 tasks.py decision show D-NNN"
AREA = "python3 tasks.py decision area"
HEAD = ("[AFClaude decisions, start list (D-242){part}: every current decision as `number title | keywords | \"the "
        "owner's exact words\"`; all are active unless marked. " + TITLE_ONLY + " = its words are not here: the title "
        "only says where it is relevant, never the rule. Read it in full before acting on it or putting it in a "
        "brief: `" + SHOW + "`, or search with `python3 tasks.py decision find KEYWORD...` (MCP afclaude_decisions). "
        "Keywords missing or wrong? Correct them as soon as you see it: `python3 tasks.py decision keywords D-NNN "
        "add|remove KW...`.]")
HEAD_NEXT = "[AFClaude decisions, start list{part}]"
LOADED_HERE = "Categories loaded here in full: "
NO_CATEGORY = ("NO CATEGORY IS LOADED ({why}). Before you start on anything, load at least one, the one you will work "
               "in: `" + AREA + " TOPIC` (`python3 tasks.py decision topics` lists them).")
LEFT_OUT = ("Categories in work that did NOT fit here: {names}. Load them now: `" + AREA + " {args}`, and add hook "
            "parts in .claude/settings.json.")
PARTS_FULL = ("START LIST FULL: {n} more decisions would bring their exact words if the hook had more parts "
              "(.claude/settings.json).")


@dataclass
class StartList:
    parts: list[list[str]]                                    # the lines of each hook part, without its header
    loaded: list[str] = field(default_factory=list)           # the categories in work, all their words here
    left_out: list[str] = field(default_factory=list)         # the ones whose words did not fit
    words: int = 0                                            # characters of exact words
    cut: int = 0                                              # decisions with no line at all: the parts are too few


def words_of(d: Mapping[str, Any]) -> str:
    """The exact words on one line, '' when the entry has none (then its text is the rule: read it)."""
    return " ".join(str(d.get("words") or "").split()).strip('"')


def line(d: Mapping[str, Any], head: str, with_words: bool) -> str:
    """`head` = decisions.tldr_line(d): number, title, state."""
    words = words_of(d) if with_words else ""
    return f"{head} | {', '.join(d['effective_keywords'])} | " + (f'"{words}"' if words else TITLE_ONLY)


def _pack(lines: Sequence[str], first: str, of: int) -> Optional[list[list[str]]]:
    """The lines over `of` parts in order, None when they don't fit. `first`: what part 1 says besides them."""
    out: list[list[str]] = [[]]
    size = len(HEAD) + 20 + len(first)
    for x in lines:
        if size + len(x) + 1 > PART_MAX:
            if len(out) == of:
                return None
            out.append([])
            size = len(HEAD_NEXT) + 20
            if size + len(x) + 1 > PART_MAX:
                return None
        out[-1].append(x)
        size += len(x) + 1
    return out + [[] for _ in range(of - len(out))]


def _most(n: int, fits: Callable[[int], bool]) -> int:
    """The largest k in 0..n with fits(k) (fits is true up to some k), -1 when not even 0 fits."""
    lo, hi = -1, n
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def build(entries: Sequence[Mapping[str, Any]], heads: Mapping[str, str], categories: Sequence[str], of: int,
          why: str = "the last hand-off names none") -> StartList:
    """The start list of the current `entries` over `of` hook parts (the module doc). `heads`: id -> its
    decisions.tldr_line. `why`: said when `categories` is empty."""
    categories = [c for c in categories if any(c in d["topics"] for d in entries)]
    work = list(categories)
    while True:
        known = work
        left = [c for c in categories if c not in known]
        fixed = {d["id"] for d in entries if set(d["topics"]) & set(known)}
        room = WORDS_MAX - sum(len(words_of(d)) for d in entries if d["id"] in fixed)
        more: list[str] = []
        for d in sorted(entries, key=lambda d: len(words_of(d))):
            n = len(words_of(d))
            if n and d["id"] not in fixed and not set(d["topics"]) & PAGE_TOPICS and n <= room:
                more.append(d["id"])
                room -= n
        notes = [LOADED_HERE + ", ".join(known) + "."] if known else []
        if left:
            notes.append(LEFT_OUT.format(names=", ".join(left), args=" ".join(left)))
        elif not known:
            notes.append(NO_CATEGORY.format(why=why))

        def pack(k: int) -> Optional[list[list[str]]]:
            shown = fixed | set(more[:k])
            said = notes + ([PARTS_FULL.format(n=len(more) - k)] if k < len(more) else [])
            packed = _pack([line(d, heads[d["id"]], d["id"] in shown) for d in entries], "\n".join(said), of)
            return None if packed is None else [said + packed[0], *packed[1:]]
        k = _most(len(more), lambda k: pack(k) is not None)
        if k >= 0:
            got = pack(k)
            assert got is not None
            shown = fixed | set(more[:k])
            return StartList(got, known, left, sum(len(words_of(d)) for d in entries if d["id"] in shown))
        if not known:
            break
        sizes = {c: sum(len(words_of(d)) for d in entries if c in d["topics"]) for c in known}
        work = [c for c in known if c != max(known, key=lambda c: sizes[c])]
    return _titles_cut(entries, heads, notes, of)


def _titles_cut(entries: Sequence[Mapping[str, Any]], heads: Mapping[str, str], notes: list[str], of: int) -> StartList:
    """Not even the titles and keywords fit: as many lines as do, and what is missing is named first."""
    lines = [line(d, heads[d["id"]], False) for d in entries]

    def said(k: int) -> list[str]:
        ids = [str(d["id"]) for d in entries[k:]]
        return [f"START LIST CUT: {len(ids)} more decisions ({ids[0]} .. {ids[-1]}) did not fit the {of} hook parts: run "
                "`python3 tasks.py decision tldr` now, and add parts in .claude/settings.json.", *notes]
    k = _most(len(lines) - 1, lambda k: _pack(lines[:k], "\n".join(said(k)), of) is not None)
    got = _pack(lines[:max(k, 0)], "\n".join(said(max(k, 0))), of)
    if got is None:
        raise ValueError(f"the start list's notes do not fit one hook part ({len(chr(10).join(said(0)))} characters)")
    return StartList([said(k) + got[0], *got[1:]], cut=len(lines) - k)


def text(lines: Sequence[str], part: int, of: int) -> str:
    """One hook part with its header."""
    return "\n".join([(HEAD if part == 1 else HEAD_NEXT).format(part=f", part {part} of {of}"), *lines])


def categories_in_work(conn: sqlite3.Connection, directory: str) -> tuple[list[str], str]:
    """(the categories the newest hand-off of the project at `directory` names, why there are none)."""
    p = store.get_project(conn, directory)
    if p is None:
        return [], "no project in this folder"
    r = conn.execute("SELECT id FROM handoffs WHERE project_id=? ORDER BY id DESC LIMIT 1", (p["id"],)).fetchone()
    h = store.get_handoff(conn, r["id"]) if r else None
    if h is None:
        return [], "there is no hand-off"
    return [str(c) for c in h["body"].get("categories") or []], f"hand-off #{h['id']} names none"


# ---------------------------------------------------------------- a category the task-manager touches (D-705)

NOT_LOADED = "Categories not loaded in this session: "
NAMES = r"([^.\\\n\"]{1,400})"
LOADED_RE = re.compile((rf"{LOADED_HERE}{NAMES}\.|Area ([^:\\\n\"]{{1,400}}): \d+ current decisions, \d+ characters").encode())
TOLD_RE = re.compile(f"{NOT_LOADED}{NAMES}\\.".encode())
COMPACTED_RE = re.compile(rb'"subtype":\s*"compact_boundary"')
DECISION_RE = re.compile(r"\bD-\d{3,}\b")


def _transcript(conn: sqlite3.Connection, session: str) -> bytes:
    import keepalive
    fn: Callable[[str, sqlite3.Connection], Optional[str]] = getattr(keepalive, "transcript_path")
    path = fn(session, conn)
    if path is None:
        raise LookupError(f"no transcript of the session {session[:8]}")
    with open(path, "rb") as f:
        return f.read()


def _names(found: Iterable[tuple[bytes, ...] | bytes]) -> set[str]:
    return {n.strip() for m in found for g in ((m,) if isinstance(m, bytes) else m) for n in g.decode().split(",") if n.strip()}


def loaded(conn: sqlite3.Connection, session: str) -> tuple[set[str], set[str]]:
    """(the categories loaded, the ones already named as not loaded) in the session's context now."""
    raw = _transcript(conn, session)
    last = None
    for last in COMPACTED_RE.finditer(raw):
        pass
    raw = raw[last.end():] if last else raw
    return _names(LOADED_RE.findall(raw)), _names(TOLD_RE.findall(raw))


def category_note(conn: sqlite3.Connection, session: Optional[str], agent: Optional[str],
                  decisions: Iterable[Mapping[str, Any]] = (), topics: Iterable[str] = ()) -> Optional[str]:
    """The line a tool adds when a task-manager works in a category it has not loaded in this session, else None:
    for each of `topics` (a decision it writes), and for a decision it reads or names none of whose categories is
    loaded, its first one. Each category is named once per session; never a block (D-619). A worker or another
    session gets none. A failed check is said, the tool's own result stands."""
    if not session or agent or store.session_project(conn, session) is None:
        return None
    try:
        have, told = loaded(conn, session)
    except Exception as e:   # noqa: BLE001 - the decision was written or shown already: said, not raised
        return f"Could not check which decision categories this session has loaded: {type(e).__name__}: {e}"
    known = have | told
    new = [t for t in topics if t not in known]
    new += [d["topics"][0] for d in decisions if d["topics"] and not known & set(d["topics"])]
    names = list(dict.fromkeys(new))
    if not names:
        return None
    return (f"{NOT_LOADED}{', '.join(names)}. You are touching them now: load each once before you go on, "
            f"`{AREA} {' '.join(names)}` (D-705).")


def note_for_text(conn: sqlite3.Connection, session: Optional[str], agent: Optional[str], words: str) -> Optional[str]:
    """category_note for the decisions a text names (a brief, a merge, a change manifest)."""
    ids = list(dict.fromkeys(DECISION_RE.findall(words)))
    found = [d for d in (store.get_decision_entry(conn, i) for i in ids) if d is not None]
    return category_note(conn, session, agent, decisions=found) if found else None
