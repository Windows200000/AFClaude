#!/usr/bin/env python3
"""
decision_compaction.py: tidying the decision store, one proposal at a time (D-706, D-707, D-709, D-710).

An agent (prompts/decision_compaction.md) reads the current entries in portions and adds proposals; the
owner approves or rejects each one on the dashboard, and an approval is in effect at once. This module holds
the rules (what a proposal may be, when it is stale, what an approval writes); the writes go through
actions.py (decision.compact_add|close|approve|reject|undo: one transaction, audited), the tables are
store.py's (decision_compactions, decision_proposals, decision_replaced).

Kinds: remove (entries that are fully overtaken, by `by`, or over), merge (several into `into`, which keeps
its number), shorten (title, words, interpretation, summary of one), categories (topics and keywords of one).
A removed or merged number is never given out again and leads to what took its place (store.decision_successor).

Exact duplicates (exact_duplicate, D-713) are no proposal the owner decides: the code removes them itself
(actions.decision_compact_duplicates, also first thing in compact_add), with Undo on the page.
"""
from __future__ import annotations

import difflib
import functools
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

import decisions
import store

KINDS = ("remove", "merge", "shorten", "categories")
TEXT_FIELDS = ("title", "words", "interpretation", "summary")
MEANING = TEXT_FIELDS + ("state", "status", "supersedes", "type", "project_id")
CATEGORY_FIELDS = ("topics", "keywords")
UNDO_DAYS, UNDO_MAX = 7, 30             # approved proposals the page still shows with Undo
PORTION_CHARS = 30000
ID_RE = re.compile(r"\b[DM]-\d{3,}\b")
WORD_RE, APOSTROPHE_RE = re.compile(r"\w+"), re.compile("['\u2019]")
PIECE_RE = re.compile(r'"?\s\.\.\.\s"?')
GLOBAL_NOTE = "This decision holds for all projects: it uses context in every project."
DUPLICATE_BY = "AFClaude"               # who removes an exact duplicate (D-713): never an owner's click
LABELS = {"title": "Title", "words": "Your words", "interpretation": "Claude's reading", "summary": "Summary",
          "topics": "Topics", "keywords": "Search words"}
HEADINGS = {"remove": "Remove", "merge": "Merge", "shorten": "Shorten", "categories": "Better categories"}


def view(d: Mapping[str, Any]) -> dict[str, Any]:
    """An entry as a proposal holds it (`before`): what it says, its categories and its version."""
    keys = ("id", "author", "date", "scope", "source", "body", "version", "confirmed_at") + MEANING
    out = {k: d.get(k) for k in keys}
    out["topics"] = list(d["topics"])
    out["keywords"] = list(d["effective_keywords"])
    return out


def _text_of(d: Mapping[str, Any]) -> str:
    return "".join(str(d.get(f) or "") for f in TEXT_FIELDS)


def changed_ids(p: Mapping[str, Any]) -> list[str]:
    """The entries a proposal changes (`by` is only named, not changed)."""
    return [i for i in p["before"] if i != p["after"].get("by")]


def chars_saved(p: Mapping[str, Any]) -> int:
    """How much shorter the entries' text gets: before minus after."""
    if p["kind"] == "categories":
        return 0
    before = sum(len(_text_of(p["before"][i])) for i in changed_ids(p))
    if p["kind"] == "remove":
        return before
    kept = p["before"][p["after"].get("into") or next(iter(p["before"]))]
    return before - len(_text_of({**kept, **p["after"]}))


def _open_ids(conn: sqlite3.Connection) -> dict[str, int]:
    return {i: p["id"] for p in store.decision_proposals(conn, ("open",)) for i in changed_ids(p)}


def _clean_list(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise ValueError(f"{what} must be a list of texts")
    return list(dict.fromkeys(x.strip() for x in value))


def _changes(raw: Mapping[str, Any], allowed: Sequence[str]) -> dict[str, Any]:
    unknown = sorted(set(raw) - set(allowed))
    if unknown:
        raise ValueError(f"after: unknown field(s) {', '.join(unknown)}")
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k in CATEGORY_FIELDS:
            out[k] = _clean_list(v, k)
            if k == "topics":
                out[k] = list(dict.fromkeys(store.decision_topic(t) for t in out[k]))
                if not out[k]:
                    raise ValueError("an entry keeps at least one topic (D-284)")
        elif v is not None and (not isinstance(v, str) or not v.strip()):
            raise ValueError(f"after.{k} must be a text or null")
        else:
            out[k] = None if v is None else v.strip()
    if "title" in out:
        if not out["title"]:
            raise ValueError("a title can't be empty")
        decisions.check_title(out["title"])
    return out


def _entry(conn: sqlite3.Connection, did: str) -> store.Row:
    d = store.get_decision_entry(conn, did)
    if d is None:
        raise ValueError(f"unknown decision {did}")
    if d["state"] not in decisions.CURRENT:
        raise ValueError(f"{did} is {d['state']}: only current entries are tidied up (a proposed one waits "
                         "for the owner)")
    return d


def referenced(conn: sqlite3.Connection) -> set[str]:
    """Ids a waiting proposal (D-322) replaces: removing one would break its confirmation."""
    return {i for d in store.list_decision_entries(conn, ("proposed",))
            for i in decisions.supersedes_ids(d["supersedes"])}


def validate(conn: sqlite3.Connection, raw: Mapping[str, Any]) -> dict[str, Any]:
    """An agent's proposal -> {kind, entries: {id: version}, before: {id: view}, after, reason}, or ValueError.
    raw: {"kind", "reason", "ids": [...], and by kind: remove "by" | "over": true; merge "into" + "after";
    shorten / categories "after"}; "longer_because" when the new text is longer."""
    unknown = sorted(set(raw) - {"kind", "ids", "reason", "by", "over", "into", "after", "longer_because"})
    if unknown:
        raise ValueError(f"unknown field(s) {', '.join(unknown)}")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {'|'.join(KINDS)}")
    reason = raw.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a proposal needs a plain reason")
    ids = [store.decision_id(i) for i in _clean_list(raw.get("ids"), "ids")]
    if not ids or (kind == "merge" and len(ids) < 2) or (kind in ("shorten", "categories") and len(ids) != 1):
        raise ValueError("merge takes two or more ids, shorten and categories exactly one, remove one or more")
    rows = {i: _entry(conn, i) for i in ids}
    taken = _open_ids(conn)
    for i in ids:
        if i in taken:
            raise ValueError(f"{i} is already in open proposal #{taken[i]}: one entry, one open proposal")
    if kind in ("remove", "merge"):
        held = referenced(conn) & set(ids)
        if held:
            raise ValueError(f"{', '.join(sorted(held))}: named by a change that waits for the owner, leave it")
    after_raw = raw.get("after") or {}
    if not isinstance(after_raw, dict):
        raise ValueError("after must be an object")
    if kind != "merge" and raw.get("into") is not None:
        raise ValueError("into belongs to merge")
    if kind != "remove" and (raw.get("by") is not None or raw.get("over")):
        raise ValueError("by and over belong to remove")
    after: dict[str, Any] = {}
    if kind == "remove":
        if after_raw:
            raise ValueError("remove has no after")
        by = raw.get("by")
        if (by is None) == (raw.get("over") is not True):
            raise ValueError("remove names what overtook the entries (by), or says over: true for one-offs "
                             "that are over")
        if by is not None:
            by = store.decision_id(by)
            if by in ids:
                raise ValueError("an entry can't overtake itself")
            newer = _entry(conn, by)
            for d in rows.values():
                if str(newer["date"] or "")[:10] < str(d["date"] or "")[:10]:
                    raise ValueError(f"{by} is older than {d['id']}: only a later entry overtakes one")
                if newer["project_id"] not in (None, d["project_id"]):
                    raise ValueError(f"{by} is another project's: it can't overtake {d['id']}")
            rows[by] = newer
            after["by"] = by
    elif kind == "merge":
        after = _changes(after_raw, TEXT_FIELDS + CATEGORY_FIELDS)
        into = store.decision_id(raw.get("into"))
        if into not in ids:
            raise ValueError("into must be one of the merged ids (it keeps its number)")
        if len({d["project_id"] for d in rows.values()}) > 1:
            raise ValueError("entries of different projects are not merged")
        owners = [d for d in rows.values() if d["author"] == "owner" or d.get("confirmed_at")]
        if owners and rows[into] not in owners:
            raise ValueError("into must be an owner's entry when one of the merged entries is")
        if not set(after) & set(TEXT_FIELDS):
            raise ValueError("merge: after gives the merged entry's title, words or interpretation")
        if any(d["words"] for d in rows.values()) and not after.get("words"):
            raise ValueError("merge: after.words holds the owner's words of all merged entries, shortened")
        after["into"] = into
    else:
        cur = view(rows[ids[0]])
        after = _changes(after_raw, CATEGORY_FIELDS if kind == "categories" else TEXT_FIELDS)
        after = {k: v for k, v in after.items() if v != cur[k]}
        if not after:
            raise ValueError("nothing changes")
        if cur["words"] and "words" in after and not after["words"]:
            raise ValueError("the owner's words are shortened, never dropped")
    before = {i: view(d) for i, d in rows.items()}
    p = {"kind": kind, "entries": {i: before[i]["version"] for i in before}, "before": before, "after": after,
         "reason": reason.strip()}
    if kind in ("shorten", "merge"):
        _no_lost_ids(p)
        if chars_saved(p) < 0:
            longer = raw.get("longer_because")
            if not isinstance(longer, str) or not longer.strip():
                raise ValueError("the new text is longer than the old: give longer_because")
            p["reason"] = f"{p['reason']} Longer because: {longer.strip()}"
    return p


def _no_lost_ids(p: Mapping[str, Any]) -> None:
    """Every D-number the old texts name stays named (the merged entries' own numbers aside)."""
    named = {m for v in p["before"].values() for m in ID_RE.findall(_text_of(v))} - set(p["before"])
    kept = p["before"][p["after"].get("into") or next(iter(p["before"]))]
    lost = named - set(ID_RE.findall(_text_of({**kept, **p["after"]})))
    if lost:
        raise ValueError(f"the new text loses the reference(s) to {', '.join(sorted(lost))}")


def stale_why(conn: sqlite3.Connection, p: Mapping[str, Any], named: set[str] | None = None) -> str | None:
    """Why a proposal can't be approved any more: an entry is gone or says something else than it did.
    `named`: referenced(conn), from a caller that checks many (it reads every decision)."""
    for i, old in p["before"].items():
        d = store.get_decision_entry(conn, i)
        if d is None:
            return f"{i} is gone"
        now = view(d)
        fields = MEANING + tuple(f for f in CATEGORY_FIELDS if f in p["after"])   # other search words make no text wrong
        if any(now.get(f) != old.get(f) for f in fields):
            return f"{i} has changed since this was proposed"
    if p["kind"] in ("remove", "merge") and (referenced(conn) if named is None else named) & set(changed_ids(p)):
        return "a change that waits for the owner now names one of these entries"
    return None


# ---------------------------------------------------------------- exact duplicates (D-713)

@functools.lru_cache(maxsize=4096)
def message_of(source: object) -> str | None:
    """Which message of the owner a source names (without what a tidy-up appended); None: none."""
    return re.sub(r"; (merged from |words shortened with ).*$", "", str(source or "")).strip() or None


def _flat(text: str) -> str:
    """The words alone: case, spaces and punctuation aside, padded so that only whole words match."""
    return f" {' '.join(WORD_RE.findall(APOSTROPHE_RE.sub('', text.lower())))} "


def _pieces(text: object) -> list[str]:
    """The excerpts of a quote (pieces joined by " ... "), each flat."""
    return [f for f in map(_flat, PIECE_RE.split(str(text or ""))) if f.strip()]


def words_within(words: object, other: object) -> bool:
    """Every piece of `words` stands completely in one piece of `other`."""
    mine, theirs = _pieces(words), _pieces(other)
    return bool(mine) and all(any(p in t for t in theirs) for p in mine)


def _own(value: object) -> str | None:
    text = str(value or "").strip()
    return None if text.rstrip(".").lower() in ("", "none") else text


def exact_duplicate(d: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether `d` is an exact duplicate of `other` (D-713): both the owner's, from the same message, every word of
    d's in other's, and d has no reading, summary, scope or supersedes with something of its own."""
    if d["id"] == other["id"] or d["author"] != "owner" or other["author"] != "owner":
        return False
    if d["state"] != "active" or other["state"] != "active":
        return False
    said = message_of(d["source"])
    if said is None or said != message_of(other["source"]) or not words_within(d["words"], other["words"]):
        return False
    theirs = [t for t in (other[f] for f in ("words", "summary", "interpretation", "scope")) if _own(t)]
    for f in ("summary", "interpretation", "scope"):
        if _own(d[f]) and not any(words_within(d[f], t) for t in theirs):
            return False
    return not _own(d["supersedes"]) or d["supersedes"] == other["supersedes"]


def _says_more(d: Mapping[str, Any]) -> tuple[bool, bool, bool, int]:
    """Of two identical entries the greatest stays: reading, summary, all projects, then the older number."""
    return (bool(_own(d["interpretation"])), bool(_own(d["summary"])), d["project_id"] is None,
            -int(str(d["id"])[2:]))


def _left_alone(conn: sqlite3.Connection) -> set[str]:
    """Entries the code never removes: the owner said no (rejected, or undone), a waiting change names them, or a
    conflict is open."""
    out = referenced(conn)
    for p in store.decision_proposals(conn, ("rejected",)):
        if p["kind"] in ("remove", "merge") and p["decided_by"] != DUPLICATE_BY:
            out |= set(changed_ids(p))
    for c in store.decision_conflicts(conn):
        if not c["resolved_at"]:
            out |= {c["newer"], c["older"]}
    return out


def duplicates(conn: sqlite3.Connection) -> list[tuple[store.Row, store.Row]]:
    """[(goes, stays)] of every exact duplicate among the current entries. One that holds for a project only stays
    for a global one only by becoming global (nothing gets narrower); between two projects neither goes."""
    rows = store.list_decision_entries(conn, decisions.CURRENT)
    skip = _left_alone(conn)
    better: dict[str, list[store.Row]] = {}
    said: dict[str | None, list[store.Row]] = {}
    for d in rows:
        said.setdefault(message_of(d["source"]), []).append(d)
    for d in rows:
        if d["id"] in skip:
            continue
        found = [o for o in said[message_of(d["source"])] if exact_duplicate(d, o)
                 and not (exact_duplicate(o, d) and _says_more(o) < _says_more(d))
                 and (d["project_id"] is None or o["project_id"] in (None, d["project_id"]))]
        if found:
            better[d["id"]] = found
    out = []
    for d in rows:
        stays = [o for o in better.get(d["id"], []) if o["id"] not in better]
        if stays:
            out.append((d, max(stays, key=_says_more)))
    return out


# ---------------------------------------------------------------- what the reviewing agent reads

def _block(d: Mapping[str, Any]) -> str:
    where = "all projects" if d["project_id"] is None else f"project {d['project_id']}"
    out = [f"## {d['id']} ({d['date'] or ''}, {d['author']}, {where}) {d['title']}",
           f"topics: {', '.join(d['topics'])} | keywords: {', '.join(d['effective_keywords'])}"]
    out += [f"{f}: {d[f]}" for f in ("words", "summary", "status", "interpretation") if d.get(f)]
    if d["links"]:
        out.append("links: " + ", ".join(store.link_text(x) for x in d["links"]))
    return "\n".join(out)


def portions(conn: sqlite3.Connection, size: int = PORTION_CHARS) -> list[str]:
    """Every current entry not already in an open proposal, grouped by first topic (what may belong together
    stands together), in portions of about `size` characters."""
    taken = _open_ids(conn)
    rows = [d for d in store.list_decision_entries(conn, decisions.CURRENT) if d["id"] not in taken]
    rows.sort(key=lambda d: (d["topics"][:1], d["id"]))
    out: list[str] = []
    cur = ""
    for d in rows:
        block = _block(d) + "\n\n"
        if cur and len(cur) + len(block) > size:
            out.append(cur)
            cur = ""
        cur += block
    return out + [cur] if cur else out


def summary(conn: sqlite3.Connection, run: int | None = None) -> dict[str, Any]:
    """Counts per kind and status, and the characters saved (approved) and still to be saved (open)."""
    rows = store.decision_proposals(conn, run=run)
    out: dict[str, Any] = {"proposals": len(rows), "by_kind": {}, "by_status": {}, "saved": 0, "saveable": 0}
    for p in rows:
        out["by_kind"][p["kind"]] = out["by_kind"].get(p["kind"], 0) + 1
        out["by_status"][p["status"]] = out["by_status"].get(p["status"], 0) + 1
        if p["status"] in ("approved", "open"):
            out["saved" if p["status"] == "approved" else "saveable"] += chars_saved(p)
    return out


# ---------------------------------------------------------------- what the owner sees (the dashboard)

def diff(old: str, new: str) -> tuple[list[list[Any]], list[list[Any]]]:
    """Word-wise differences: ([[changed, text]] of the old, the same of the new)."""
    a, b = re.findall(r"\s+|[^\s]+", old), re.findall(r"\s+|[^\s]+", new)
    left: list[list[Any]] = []
    right: list[list[Any]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if i2 > i1:
            left.append([tag != "equal", "".join(a[i1:i2])])
        if j2 > j1:
            right.append([tag != "equal", "".join(b[j1:j2])])
    return left, right


def _shown(v: Any) -> str:
    return ", ".join(v) if isinstance(v, list) else str(v or "")


def card(p: Mapping[str, Any]) -> dict[str, Any]:
    """One proposal for the page: plain words, before and after with the differences marked."""
    after, before = p["after"], p["before"]
    ids = changed_ids(p)
    if after.get("duplicate"):
        what = f"{ids[0]} goes away: {after['by']} says all of it. Exact duplicate, removed without asking."
    elif p["kind"] == "remove":
        what = f"{', '.join(ids)} goes away: " + (f"{after['by']} says what holds now." if after.get("by")
                                                   else "it was a one-off that is over.")
    elif p["kind"] == "merge":
        what = f"{', '.join(ids)} become one entry, {after['into']}."
    else:
        what = f"{ids[0]}: {'shorter text' if p['kind'] == 'shorten' else 'other topics or search words'}."
    rows: list[dict[str, Any]] = []
    if p["kind"] != "remove":
        kept = before[after.get("into") or ids[0]]
        for f in (*TEXT_FIELDS, *CATEGORY_FIELDS):
            if f not in after:
                continue
            old = _shown(kept[f])
            if p["kind"] == "merge" and f in ("words", "interpretation"):
                old = "\n".join(f"{i}: {v[f]}" for i, v in before.items() if v[f])
            left, right = diff(old, _shown(after[f]))
            rows.append({"label": LABELS[f], "before": left, "after": right})
    heading = "Exact duplicate" if after.get("duplicate") else HEADINGS[p["kind"]]
    return {"id": p["id"], "kind": p["kind"], "heading": heading, "what": what, "reason": p["reason"],
            "global_note": GLOBAL_NOTE if any(before[i]["project_id"] is None for i in ids) else None,
            "fields": rows, "saved": chars_saved(p), "status": p["status"], "stale_why": p["stale_why"],
            "entries": [{"id": i, "title": v["title"], "full": v["body"], "overtakes": i == after.get("by")}
                        for i, v in before.items()]}


def page(conn: sqlite3.Connection) -> dict[str, Any]:
    """The dashboard's "Tidy up decisions": the open proposals (a stale one says so and can only be
    rejected), the approved ones of the last week, newest first (undo), and the progress."""
    rows = [p for p in store.decision_proposals(conn)          # a withdrawn one is never shown
            if not (p["status"] == "rejected" and p["decided_by"] == DUPLICATE_BY)]
    waiting, done, recent = [], [], []
    by_code = 0
    named = referenced(conn)
    week_ago = (datetime.now(timezone.utc) - timedelta(days=UNDO_DAYS)).isoformat()
    for p in rows:
        if p["status"] == "open":
            why = stale_why(conn, p, named)               # a read: the write paths record it (recheck)
            waiting.append(card({**p, "status": "stale" if why else "open", "stale_why": why}))
        elif p["status"] == "stale":
            waiting.append(card(p))
        elif p["status"] == "approved":
            done.append(chars_saved(p))
            by_code += p["decided_by"] == DUPLICATE_BY      # no decision of the owner's: not in "N of M decided"
            if str(p["decided_at"]) >= week_ago:
                recent.append(p)
    recent.sort(key=lambda p: str(p["decided_at"]), reverse=True)
    rejected = sum(p["status"] == "rejected" for p in rows)
    return {"open": waiting, "approved": [card(p) for p in recent[:UNDO_MAX]], "done": len(done) - by_code + rejected,
            "total": len(rows) - by_code, "saved": sum(done)}


# ---------------------------------------------------------------- an approval's writes (inside its transaction)

def move_links(conn: sqlite3.Connection, old: str, new: str | None, going: set[str], by: str) -> None:
    """The links of `old` (which goes away) move to `new`; `going`: all the entries that go."""
    entry = store.get_decision_entry(conn, old)
    assert entry is not None
    for link in entry["links"]:
        other, kind = link["id"], link["kind"]
        a, b = (old, other) if link["direction"] == "out" else (other, old)
        store.set_decision_link(conn, a, b, kind, False, by)
        if new is None:
            continue
        a, b = (new if x == old or x in going else x for x in (a, b))
        if a != b:
            store.set_decision_link(conn, a, b, kind, True, by)


def shortened_source(source: str | None, number: int, date: str, merged: Sequence[str]) -> str:
    what = f"merged from {', '.join(merged)}; " if merged else ""
    note = f"{what}words shortened with the owner's approval {date} (tidy-up #{number})"
    return f"{source}; {note}" if source else note


def rewrite(conn: sqlite3.Connection, did: str, changes: Mapping[str, Any], by: str) -> None:
    """Write `changes` (text fields, source, topics, keywords) into one entry and render its text again."""
    cur = store.get_decision_entry(conn, did)
    assert cur is not None
    fields: dict[str, Any] = {k: v for k, v in changes.items() if k in TEXT_FIELDS or k == "source"}
    if fields:
        new = {**cur, **fields}
        fields["body"] = decisions.render_body(
            did, new["title"], type=cur["type"], date=cur["date"], status=cur["status"], summary=new["summary"],
            words=new["words"], source=new["source"], scope=cur["scope"], interpretation=new["interpretation"],
            supersedes=cur["supersedes"])
        store.update_decision_entry(conn, did, fields, by)
    if "topics" in changes:
        have = {t.lower(): t for t in cur["topics"]}
        want = [t.lower() for t in changes["topics"]]
        store.set_decision_topics(conn, did, [t for t in want if t not in have],
                                  [t for k, t in have.items() if k not in want], by)
    if "keywords" in changes:
        want_kw = {k.lower() for k in changes["keywords"]}
        base = {k.lower() for k in cur["keywords"]}
        added = [k for k in changes["keywords"] if k.lower() not in base]
        store.set_decision_keywords(conn, did, added, sorted(base - want_kw), by)
