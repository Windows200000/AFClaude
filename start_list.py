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

An area (`tasks.py decision area TOPIC`, area_page) comes in pages the model can see whole, each naming the command for
the next, in a short form, and without what this session has read already.

Loaded, and told (category_note): read from the session's own transcript, since its last compaction: the start
list's line LOADED_HERE, every page of a `decision area` seen whole, and the note itself. Nothing is stored, so a /clear starts anew by itself, and a category is loaded and named once (D-619).
"""
from __future__ import annotations

import json
import os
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
HEAD_START = "[AFClaude decisions, start list"
HEAD = (HEAD_START + " (D-242){part}: every current decision as `number title | keywords | \"the "
        "owner's exact words\"`; all are active unless marked. " + TITLE_ONLY + " = its words are not here: the title "
        "only says where it is relevant, never the rule. Read it in full before acting on it or putting it in a "
        "brief: `" + SHOW + "`, or search with `python3 tasks.py decision find KEYWORD...` (MCP afclaude_decisions). "
        "Keywords missing or wrong? Correct them as soon as you see it: `python3 tasks.py decision keywords D-NNN "
        "add|remove KW...`.]")
HEAD_NEXT = HEAD_START + "{part}]"
LOADED_HERE = "Categories loaded here in full: "
NO_CATEGORY = ("NO CATEGORY IS LOADED ({why}). Before you start on anything, load at least one, the one you will work "
               "in: `" + AREA + " TOPIC` (`python3 tasks.py decision topics` lists them).")
LEFT_OUT = ("Categories in work that did NOT fit here: {names}. Load them now: `" + AREA + " {args}`, and add hook "
            "parts in .claude/settings.json.")
PARTS_FULL = ("START LIST FULL: {n} more decisions would bring their exact words if the hook had more parts "
              "(.claude/settings.json).")
# said while at most one part is spare, before words or titles drop out
NEARLY_FULL = "START LIST NEARLY FULL: at most one hook part is spare. Add parts in .claude/settings.json now."
HOOK_RE = re.compile(r"decisions\.py\"? hook --part (\d+) --of (\d+)")


@dataclass
class StartList:
    parts: list[list[str]]                                    # the lines of each hook part, without its header
    loaded: list[str] = field(default_factory=list)           # the categories in work, all their words here
    left_out: list[str] = field(default_factory=list)         # the ones whose words did not fit
    words: int = 0                                            # characters of exact words
    wanted: int = 0                                           # ... if nothing limited them
    limit: int = 0                                            # ... that there is room for: WORDS_MAX, or what the parts hold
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
        wanted = sum(len(words_of(d)) for d in entries
                     if set(d["topics"]) & set(categories) or not set(d["topics"]) & PAGE_TOPICS)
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
            rows = [line(d, heads[d["id"]], d["id"] in shown) for d in entries]
            packed = _pack(rows, "\n".join(said), of)
            if packed is not None and k == len(more) and not left and of > 1 and packed[-2]:
                said.append(NEARLY_FULL)
                packed = _pack(rows, "\n".join(said), of)
            return None if packed is None else [said + packed[0], *packed[1:]]
        k = _most(len(more), lambda k: pack(k) is not None)
        if k >= 0:
            got = pack(k)
            assert got is not None
            shown = fixed | set(more[:k])
            words = sum(len(words_of(d)) for d in entries if d["id"] in shown)
            return StartList(got, known, left, words, wanted, words if left or k < len(more) else max(WORDS_MAX, words))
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
    wanted = sum(len(words_of(d)) for d in entries if not set(d["topics"]) & PAGE_TOPICS)
    return StartList([said(k) + got[0], *got[1:]], wanted=wanted, cut=len(lines) - k)


def text(lines: Sequence[str], part: int, of: int) -> str:
    """One hook part with its header."""
    return "\n".join([(HEAD if part == 1 else HEAD_NEXT).format(part=f", part {part} of {of}"), *lines])


def hook_parts(root: str) -> int:
    """Over how many hook parts the sessions in `root` get the start list: the `--of N` of its
    .claude/settings.json. ValueError when it names none, or not every part of one N."""
    path = os.path.join(root, ".claude", "settings.json")
    with open(path, encoding="utf-8") as f:
        found = [(int(p), int(of)) for p, of in HOOK_RE.findall(f.read().replace('\\"', '"'))]
    of = found[0][1] if found else 0
    if not of or sorted(found) != [(p, of) for p in range(1, of + 1)]:
        raise ValueError(f"{path}: the start list's hooks are not the parts 1 to N of one N: {found}")
    return of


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


# ---------------------------------------------------------------- an area's decisions, page by page (D-619, D-705)

PAGE_MAX = 28_000        # characters of one `decision area` page: Claude Code shows a model only the first 2 KB of a
#                          command's output over 30,000 characters (`<persisted-output>`), and a little may be around it
PLAIN_RE = re.compile(r"active\.?", re.I)     # a status that says nothing beyond the state
AREA_LINE = "Area {names}, page {page} of {of}{after}: {n} current decisions, {size} characters follow."
AREA_NOTE = ("Each line: number title | the exact words. A status, summary and interpretation follow only where there are "
             "no words or the status says more than `active`; the full form is `" + SHOW + "`.")
AREA_HAVE = "In this session already, not repeated: "
AREA_END = "End of page {page} of {of} of area {names} (up to {last})."
AREA_NEXT = " NOT LOADED YET, read the next page: `" + AREA + " {args} --page {next} --after {last}` (MCP: page, after)."
AREA_DONE = " That was all of it."
AREA_RE = re.compile(r"^Area ([^\n:]{1,400}), page (\d+) of (\d+)(?:, after ([DM]-\d+))?: \d+ current decisions, (\d+) characters "
                     r"follow\.\n", re.M)
AREA_END_RE = re.compile(r"\nEnd of page (\d+) of (\d+) of area ([^\n]{1,400}) \(up to ([DM]-\d+)\)\.")


def plain(d: Mapping[str, Any]) -> bool:
    """The exact words alone say what holds: there are some, and the status limits nothing."""
    return bool(words_of(d)) and d["state"] == "active" and not store.decision_marks(d) \
        and (not d["status"] or PLAIN_RE.fullmatch(d["status"].strip()) is not None)


def block(d: Mapping[str, Any], head: str) -> str:
    """One entry of an area page. `head` = decisions.tldr_line(d)."""
    own = "" if d["type"] == "owner" else " (the task-manager's own)"
    out = [f"{head}{own}" + (f' | "{words_of(d)}"' if words_of(d) else "")]
    if not plain(d):
        out += [f"  {k}: {' '.join(str(d[k]).split())}" for k in ("status", "summary", "interpretation") if d[k]]
        out += [f"  {m}" for m in store.decision_marks(d)]
    return "\n".join(out)


def area_page(entries: Sequence[Mapping[str, Any]], heads: Mapping[str, str], topics: Sequence[str], page: int = 1,
              after: Optional[str] = None, seen: Sequence[str] = (), waiting: Sequence[str] = ()) -> str:
    """One page of the current `entries` of `topics`, at most PAGE_MAX characters. `heads`: id -> its
    decisions.tldr_line. `after`: the last entry of the page before (the next page starts behind it, whatever
    changed meanwhile). `seen`: what this session has read of the decisions (seen_texts): an entry that is in there is
    only named. `waiting`: the proposed ones, not in force. ValueError for a page without its `after`, and for an
    entry longer than a page."""
    if page < 1 or (page > 1) != (after is not None):
        raise ValueError("--page N (from 2 on) goes with --after D-NNN: take the command the page before ends with")
    of = sorted((d for d in entries if set(d["topics"]) & set(topics)), key=lambda d: str(d["id"]))
    rest = [d for d in of if after is None or str(d["id"]) > after]
    blocks = {d["id"]: block(d, heads[d["id"]]) for d in rest}
    read = set("\n".join(seen).split("\n"))
    lines = {i: b.split("\n") for i, b in blocks.items()}
    words = {x.split(" ", 1)[0]: x for t in seen if t.startswith(HEAD_START) for x in t.split("\n")}
    have = {d["id"] for d in rest if set(lines[d["id"]]) <= read
            or (plain(d) and words.get(d["id"], "").endswith(f' | "{words_of(d)}"'))}
    names = ", ".join(topics)
    room = PAGE_MAX - 700 - 4 * len(names) - len(AREA_NOTE) - 7 * len(waiting)
    pages: list[list[Mapping[str, Any]]] = [[]]
    size = 0
    for d in rest:
        n = len(d["id"]) + 2 if d["id"] in have else len(blocks[d["id"]]) + 1
        if n > room:
            raise ValueError(f"{d['id']} is too long for a page ({n} characters): shorten its summary or interpretation")
        if size + n > room:
            pages.append([])
            size = 0
        pages[-1].append(d)
        size += n
    now = pages[0]
    body = [AREA_NOTE]
    if waiting and page == 1:
        body.append(f"Not in force and not shown (proposed): {', '.join(waiting)}.")
    named = [str(d["id"]) for d in now if d["id"] in have]
    if named:
        body.append(AREA_HAVE + ", ".join(named) + ".")
    text = "\n".join(body + [blocks[d["id"]] for d in now if d["id"] not in have])
    total = page - 1 + len(pages)
    last = str(now[-1]["id"]) if now else str(after or "D-0")
    return (AREA_LINE.format(names=names, page=page, of=total, after=f", after {after}" if after else "", n=len(of),
                             size=len(text)) + "\n" + text + "\n"
            + AREA_END.format(page=page, of=total, names=names, last=last)
            + (AREA_NEXT.format(args=" ".join(topics), next=page + 1, last=last) if page < total else AREA_DONE))


def area_pages(text: str) -> list[tuple[str, int, int, str, str, str]]:
    """The area pages that stand whole in a command's output: (names, page, of, after, the last entry, the page's text).
    A page that was cut (a pipe into head, Claude Code's preview) or only quoted in part is none."""
    out = []
    for m in AREA_RE.finditer(text):
        stop = m.end() + int(m.group(5))
        end = AREA_END_RE.match(text, stop)
        if end and end.group(1, 2, 3) == m.group(2, 3, 1):
            out.append((m.group(1), int(m.group(2)), int(m.group(3)), m.group(4) or "", end.group(4), text[m.end():stop]))
    return out


# ---------------------------------------------------------------- a category the task-manager touches (D-705)

NOT_LOADED = "Categories not loaded in this session: "
NAMES = r"([^.\\\n\"]{1,400})"
LOADED_RE = re.compile(rf"^{LOADED_HERE}{NAMES}\.$", re.M)
TOLD_RE = re.compile(f"{NOT_LOADED}{NAMES}\\.")
COMPACTED_RE = re.compile(rb'"subtype":\s*"compact_boundary"')
DECISION_RE = re.compile(r"\bD-\d{3,}\b")
PERSISTED = "<persisted-output>"     # how the result starts of which the model saw a preview only
LINE_MARKS = (HEAD_START.encode(), b"End of page ", NOT_LOADED.encode())     # the transcript lines worth parsing


def _transcript(conn: sqlite3.Connection, session: str) -> bytes:
    import keepalive
    fn: Callable[[str, sqlite3.Connection], Optional[str]] = getattr(keepalive, "transcript_path")
    path = fn(session, conn)
    if path is None:
        raise LookupError(f"no transcript of the session {session[:8]}")
    with open(path, "rb") as f:
        return f.read()


def seen_texts(raw: bytes) -> list[str]:
    """What the model got since the transcript's last compaction and may hold decisions: the start list's parts
    (each starts with HEAD_START), other hook contexts, tool results. Not what it wrote, nor a result it saw only a
    preview of."""
    last = None
    for last in COMPACTED_RE.finditer(raw):
        pass
    out: list[str] = []
    for x in (raw[last.end():] if last else raw).split(b"\n"):
        if not any(m in x for m in LINE_MARKS):
            continue
        try:
            e = json.loads(x)
        except ValueError:
            continue                      # the rest of the compaction's own line, or a line still being written
        if not isinstance(e, dict) or e.get("isSidechain"):
            continue
        a, m = e.get("attachment"), e.get("message")
        got: list[object] = []
        if e.get("type") == "attachment" and isinstance(a, dict) and a.get("type") == "hook_additional_context":
            c = a.get("content")
            got = c if isinstance(c, list) else [c]
        elif e.get("type") == "user" and isinstance(m, dict) and isinstance(m.get("content"), list):
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    got += [y.get("text") for y in c if isinstance(y, dict)] if isinstance(c, list) else [c]
            # the start list counts where the hook gave it, not where a command printed it
            got = [t for t in got if isinstance(t, str) and not t.lstrip().startswith((PERSISTED, HEAD_START))]
        out += [t for t in got if isinstance(t, str)]
    return out


def _split(names: Iterable[str]) -> set[str]:
    return {n.strip() for x in names for n in x.split(",") if n.strip()}


def loaded(texts: Sequence[str]) -> tuple[set[str], set[str]]:
    """(the categories loaded, the ones already named as not loaded) in seen_texts. An area counts once every page
    was seen whole: from page 1 on, each starting behind the last entry of the one before, up to the last."""
    have = [x for t in texts if t.startswith(HEAD_START) for x in LOADED_RE.findall(t)]
    reached: dict[str, set[tuple[int, str]]] = {}        # names -> the (next page, its `after`) the pages seen lead to
    for names, page, of, after, last, _ in (p for t in texts for p in area_pages(t)):
        if page > 1 and (page, after) not in reached.get(names, set()):
            continue
        if page == of:
            have.append(names)
        reached.setdefault(names, set()).add((page + 1, last))
    return _split(have), _split(x for t in texts for x in TOLD_RE.findall(t))


def seen_by(conn: sqlite3.Connection, session: Optional[str], agent: Optional[str]) -> tuple[list[str], Optional[str]]:
    """(seen_texts of the calling task-manager's session, None), nothing for a worker or another session, whose
    context this transcript is not; ([], what went wrong) when the transcript can't be read: the area is then printed
    in full, and says so."""
    if not session or agent or store.session_project(conn, session) is None:
        return [], None
    try:
        return seen_texts(_transcript(conn, session)), None
    except Exception as e:   # noqa: BLE001 - said in the output, which is then the whole area
        return [], f"Could not check what this session has read already, so nothing is left out: {type(e).__name__}: {e}"


def category_note(conn: sqlite3.Connection, session: Optional[str], agent: Optional[str],
                  decisions: Iterable[Mapping[str, Any]] = (), topics: Iterable[str] = ()) -> Optional[str]:
    """The line a tool adds when a task-manager works in a category it has not loaded in this session, else None:
    for each of `topics` (a decision it records), and for a decision it changes, or names in a brief or a merge, none
    of whose categories is loaded, its first one. Looking one up is no work in its category. Each category is named
    once per session; never a block (D-619). A worker or another session gets none. A failed check is said, the tool's own result stands."""
    if not session or agent or store.session_project(conn, session) is None:
        return None
    try:
        have, told = loaded(seen_texts(_transcript(conn, session)))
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
