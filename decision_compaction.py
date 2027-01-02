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

An entry that another one entirely contains goes without asking the owner (D-713, D-715), with Undo on the page:
proven by the code (exact_duplicate: the same message; contained_by_words: another message), which removes it
itself (actions.decision_compact_duplicates, also first thing in compact_add), or a `remove` proposal with a
`contained` proof (check_proof), which the project's task-manager confirms in a second call of its own. Until
then it is not shown to the owner; declined, it is an ordinary proposal.

A shortening, merge or category change whose card says none of the owner's words are dropped is approved by the
code too (ask_why, D-728), with Undo on the page; never one that was rejected or undone.
"""
from __future__ import annotations

import difflib
import functools
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

import decisions
import store

KINDS = ("remove", "merge", "shorten", "categories")
TEXT_FIELDS = ("title", "words", "interpretation", "summary")
MEANING = TEXT_FIELDS + ("state", "status", "supersedes", "type", "project_id")
CATEGORY_FIELDS = ("topics", "keywords")
UNDO_DAYS, UNDO_MAX = 7, 30             # the page shows with Undo: a week; of the owner's approvals at most 30
PORTION_CHARS = 30000
ID_RE = re.compile(r"\b[DM]-\d{3,}\b")
WORD_RE, APOSTROPHE_RE = re.compile(r"\w+"), re.compile("['\u2019]")
PIECE_RE = re.compile(r'"?\s\.\.\.\s"?')
GLOBAL_NOTE = "It applies to every project."
SENTENCE_MAX = 160                      # a proposal's reason is the one sentence the owner reads (D-722, D-723)
NUMBER_RE = re.compile(r"\b[DM]-\d+\b")
ITSELF_SENTENCE = "An entry that another one already says in full was removed."
MOVED_RUN = 3                           # fewer words in a row found elsewhere prove nothing (D-722)
CONTEXT_UNDER, CONTEXT = 5, 4           # a dropped stretch of fewer words stands with this many around it
PASSAGE_WHOLE = 200                     # words of a holder this long or shorter stand whole (D-726)
PASSAGE_MIN = 60                        # a shorter passage takes a neighbour, to be understood
PASSAGE_WORDS = 30                      # a stretch with no punctuation is cut into this many words
HELD_WORDS = 5                          # fewer dropped words found in another entry prove no holder
COMMON = frozenset("a about all also an and any are as at be been but by can do does for from get has have i if in "
                   "into is it its just like me my no not of on one only or our should so some than that the "
                   "them then there these they this to up was we what when where which will with would you your".split())
DUPLICATE_BY = "AFClaude"               # who removes a contained entry (D-713, D-715): never an owner's click
ALONE_WORDS = 8                         # words of another message prove nothing when shorter (D-715)
# a quote that starts like this answers or continues something: its meaning hangs on its own question
ANSWER_STARTS = frozenset("yes yeah yep ok okay no nope sure fine b c d both either neither same that thats this "
                          "these those it its and but or also then so exactly correct agreed".split())
# what a covering quote of the owner's words must not lose: numbers, a negation, and these (D-715)
NEGATIONS = frozenset("not never no nor none nothing without dont cant cannot wont doesnt didnt isnt arent "
                      "shouldnt mustnt neednt".split())
LIMITERS = frozenset("only except unless".split())
POINTER_RE = re.compile(r"\(same message as D-\d+\)")      # a recorder's note inside the words, nothing of the owner's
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


def check_sentence(text: object) -> str:
    """A proposal's reason: the one plain sentence its card shows (D-722, D-723) -> it, or ValueError."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("a proposal needs a plain reason: one short sentence for the owner")
    text = " ".join(text.split())
    if len(text) > SENTENCE_MAX:
        raise ValueError(f"the reason is one short sentence of at most {SENTENCE_MAX} characters, not {len(text)}")
    if NUMBER_RE.search(text):
        raise ValueError("the reason is read without the other entry: no decision numbers in it")
    return text


def check_by(conn: sqlite3.Connection, value: Any, own: str) -> list[str]:
    """The entries a shortening names as replacing what it cuts (D-726): each current and not `own`."""
    found = list(dict.fromkeys(store.decision_id(i) for i in _clean_list(value, "by")))
    if not found:
        raise ValueError("by: a list of the decisions that replace what is cut")
    for i in found:
        if i == own:
            raise ValueError("an entry can't replace itself")
        _entry(conn, i)
    return found


def validate(conn: sqlite3.Connection, raw: Mapping[str, Any]) -> dict[str, Any]:
    """An agent's proposal -> {kind, entries: {id: version}, before: {id: view}, after, reason}, or ValueError.
    raw: {"kind", "reason", "ids": [...], and by kind: remove "by" | "over": true; merge "into" + "after";
    shorten / categories "after"}; "longer_because" when the new text is longer."""
    unknown = sorted(set(raw) - {"kind", "ids", "reason", "by", "over", "into", "after", "longer_because",
                                 "contained"})
    if unknown:
        raise ValueError(f"unknown field(s) {', '.join(unknown)}")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {'|'.join(KINDS)}")
    reason = check_sentence(raw.get("reason"))
    ids = [store.decision_id(i) for i in _clean_list(raw.get("ids"), "ids")]
    if not ids or (kind == "merge" and len(ids) < 2) or (kind in ("shorten", "categories") and len(ids) != 1):
        raise ValueError("merge takes two or more ids, shorten and categories exactly one, remove one or more")
    rows = {i: _entry(conn, i) for i in ids}
    proof = raw.get("contained")
    if proof is not None and (kind != "remove" or len(ids) != 1 or not raw.get("by") or raw.get("over")):
        raise ValueError("a contained proof belongs to remove, with exactly one id and by")
    taken = _open_ids(conn)
    replaces = _replaceable(conn, ids[0], store.decision_id(raw["by"])) if proof is not None else None
    for i in ids:
        if i in taken and replaces is None:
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
    if kind not in ("remove", "shorten") and raw.get("by") is not None:
        raise ValueError("by belongs to remove and shorten")
    if kind != "remove" and raw.get("over"):
        raise ValueError("over belongs to remove")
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
                if proof is None and str(newer["date"] or "")[:10] < str(d["date"] or "")[:10]:
                    raise ValueError(f"{by} is older than {d['id']}: only a later entry overtakes one")
                if newer["project_id"] not in (None, d["project_id"]):
                    raise ValueError(f"{by} is another project's: it can't overtake {d['id']}")
            if proof is not None:
                after["contained"] = check_proof(conn, rows[ids[0]], newer, proof)
                if replaces is not None:
                    after["replaces"] = replaces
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
        if raw.get("by") is not None:                   # only named on the card, an approval doesn't use it
            after["replaced_by"] = check_by(conn, raw["by"], ids[0])
    before = {i: view(d) for i, d in rows.items()}
    p = {"kind": kind, "entries": {i: before[i]["version"] for i in before}, "before": before, "after": after,
         "reason": reason}
    if kind in ("shorten", "merge"):
        _no_lost_ids(p)
        if chars_saved(p) < 0:
            longer = raw.get("longer_because")
            if not isinstance(longer, str) or not longer.strip():
                raise ValueError("the new text is longer than the old: give longer_because")
            p["reason"] = f"{p['reason']} Longer because: {longer.strip()}"
    return p


def waiting_confirmation(p: Mapping[str, Any]) -> bool:
    """A proposal with a contained proof nobody has confirmed or declined yet (D-715): not the owner's to decide."""
    return isinstance(p["after"].get("contained"), list) and p["decided_by"] != DUPLICATE_BY


def _replaceable(conn: sqlite3.Connection, goes: str, stays: str) -> int | None:
    """The open remove or merge proposal about exactly this pair, which a proof may stand beside (its number)."""
    found = [p for p in store.decision_proposals(conn, ("open",)) if goes in changed_ids(p)]
    if len(found) == 1 and found[0]["kind"] in ("remove", "merge") and not waiting_confirmation(found[0]) \
            and set(changed_ids(found[0])) <= {goes, stays}:
        return int(found[0]["id"])
    return None


def _limits(text: str) -> set[str]:
    words = _flat(text).split()
    return {"not" if w in NEGATIONS else w for w in words
            if w in NEGATIONS or w in LIMITERS or any(c.isdigit() for c in w)}


def check_proof(conn: sqlite3.Connection, goes: Mapping[str, Any], stays: Mapping[str, Any],
                proof: Any) -> list[dict[str, str]]:
    """Whether a `contained` proof is complete (D-715) -> its pairs, or ValueError. Every sentence of the words,
    summary, interpretation and scope of `goes` is listed with the quote of `stays` that covers it. The owner's
    words are only covered by the owner's words; an interpretation of `stays` binds nobody (D-176), so it covers
    nothing but an interpretation."""
    gone, kept = goes["id"], stays["id"]
    goes = {**goes, "words": POINTER_RE.sub("", str(goes["words"] or "")).strip() or None}
    if goes["project_id"] != stays["project_id"] and stays["project_id"] is not None:
        raise ValueError(f"{kept} holds for fewer projects than {gone}")
    if goes["author"] == "owner" and stays["author"] != "owner":
        raise ValueError(f"{gone} is the owner's: only an owner's entry can contain it")
    if goes["state"] != "active" or stays["state"] != "active":
        raise ValueError(f"{gone} and {kept} must both be fully active")
    if gone in _left_alone(conn):
        raise ValueError(f"{gone} stays: the owner kept it, a change that waits names it, or a conflict is open")
    replaced = _own(goes["supersedes"])           # "none (sharpens D-139)" replaces nothing
    if replaced and not replaced.lower().startswith("none") and replaced != stays["supersedes"]:
        raise ValueError(f"{gone} replaces something {kept} doesn't")
    if not isinstance(proof, list) or not proof or not all(
            isinstance(x, dict) and set(x) == {"text", "quote"}
            and all(isinstance(v, str) and v.strip() for v in x.values()) for x in proof):
        raise ValueError('contained must be a list of {"text": ..., "quote": ...}')
    fields = ("words", "summary", "interpretation", "scope")
    covered: dict[str, list[str]] = {f: [] for f in fields}
    for x in proof:
        text, quote = x["text"].strip(), x["quote"].strip()
        home = [f for f in fields if _own(goes[f]) and words_within(text, goes[f])]
        if not home:
            raise ValueError(f"contained: {gone} doesn't say {text!r}")
        if not any(_own(stays[f]) and words_within(quote, stays[f]) for f in fields):
            raise ValueError(f"contained: the quote {quote!r} doesn't stand in {kept}")
        lost = _limits(text) - _limits(quote)
        if lost and "words" in home:
            raise ValueError(f"contained: the quote for {text!r} loses {', '.join(sorted(lost))}")
        for f in home:
            may = ("words",) if f == "words" and goes["author"] == "owner" else \
                fields if f == "interpretation" else ("words", "summary", "scope")
            if any(_own(stays[g]) and words_within(quote, stays[g]) for g in may):
                covered[f].append(text)
    for f in fields:
        for sentence in (_sentences(str(goes[f])) if _own(goes[f]) else []):
            said = "".join(sentence).strip()
            if _flat(said).strip() and not any(words_within(said, t) for t in covered[f]):
                raise ValueError(f"contained: no quote of {kept} is given that may cover this of {gone}'s {f}: "
                                 f"{said!r}")
    return [{"text": x["text"].strip(), "quote": x["quote"].strip()} for x in proof]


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


def ask_why(conn: sqlite3.Connection, p: Mapping[str, Any]) -> str | None:
    """Why the owner is still asked about an open, up to date proposal; None: its card says none of their words
    are dropped and the code may approve it itself (D-728). Never a removal. An error in here is for the caller:
    what can't be computed is asked."""
    after, before = p["after"], p["before"]
    if p["kind"] == "remove":
        return "it removes an entry"
    if _dropped(p):
        return "words of yours are dropped"
    ids = changed_ids(p)
    kept = before[after.get("into") or ids[0]]
    olds = [_norm(_said(before[i], "words")) for i in ids]
    if "words" in after and dropped_pieces(_said(after, "words"), [w for w in olds if w]):
        return "its new words of yours hold words that stood in none of the old ones"
    stays = _norm(_said({**kept, **after}, "words"))
    if any(dropped_pieces(_said(before[i], "words"), [stays]) for i in ids):
        return "your words would not all stay among your words"
    if kept["project_id"] is None and any(before[i]["project_id"] is not None for i in ids):
        return "it would hold for more projects than before"
    if referenced(conn) & set(ids) or any(not c["resolved_at"] and {c["newer"], c["older"]} & set(ids)
                                          for c in store.decision_conflicts(conn)):
        return "a conflict or a change that waits for you names it"
    if any(a["action"] == "decision.compact_undo" for a in store.audit_log(conn, 20, "decision", p["id"])) or any(
            x["kind"] == p["kind"] and x["decided_by"] != DUPLICATE_BY and set(changed_ids(x)) & set(ids)
            for x in store.decision_proposals(conn, ("rejected",))):
        return "you rejected or undid this before"
    return None


# ---------------------------------------------------------------- contained, proven by the code (D-713, D-715)

@functools.lru_cache(maxsize=4096)
def message_of(source: object) -> str | None:
    """Which message of the owner a source names (without what a tidy-up appended); None: none."""
    return re.sub(r"; (merged from |words shortened with ).*$", "", str(source or "")).strip() or None


def _flat(text: str) -> str:
    """The words alone: case, spaces and punctuation aside, padded so that only whole words match."""
    return f" {' '.join(WORD_RE.findall(APOSTROPHE_RE.sub('', text.lower())))} "


def _pieces(text: object) -> tuple[str, ...]:
    """The excerpts of a quote (pieces joined by " ... "), each flat."""
    return _flat_pieces(str(text or ""))


@functools.lru_cache(maxsize=8192)
def _flat_pieces(text: str) -> tuple[str, ...]:
    return tuple(f for f in map(_flat, PIECE_RE.split(text)) if f.strip())


def words_within(words: object, other: object) -> bool:
    """Every piece of `words` stands completely in one piece of `other`."""
    mine, theirs = _pieces(words), _pieces(other)
    return bool(mine) and all(any(p in t for t in theirs) for p in mine)


def _own(value: object) -> str | None:
    text = str(value or "").strip()
    return None if text.rstrip(".").lower() in ("", "none") else text


def _all_said(d: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Both the owner's and active, every word of d's in other's, and d has no reading, summary, scope or
    supersedes with something of its own."""
    if d["id"] == other["id"] or d["author"] != "owner" or other["author"] != "owner":
        return False
    if d["state"] != "active" or other["state"] != "active" or not words_within(d["words"], other["words"]):
        return False
    theirs = [t for t in (other[f] for f in ("words", "summary", "interpretation", "scope")) if _own(t)]
    for f in ("summary", "interpretation", "scope"):
        if _own(d[f]) and not any(words_within(d[f], t) for t in theirs):
            return False
    return not _own(d["supersedes"]) or d["supersedes"] == other["supersedes"]


def same_message(d: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    said = message_of(d["source"])
    return said is not None and said == message_of(other["source"])


def stands_alone(words: object) -> bool:
    """Whether a quote says something without the question it may answer: no bare answer, no short fragment."""
    pieces = _pieces(words)
    return bool(pieces) and all(len(p.split()) >= ALONE_WORDS and p.split()[0] not in ANSWER_STARTS
                                and not p.split()[0].isdigit() for p in pieces)


def exact_duplicate(d: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether `d` is an exact duplicate of `other` (D-713): from the same message, and all of it said there."""
    return same_message(d, other) and _all_said(d, other)


def contained(d: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether the code can prove that `other` entirely contains `d` (D-715): an exact duplicate, or all of it
    said in another message's entry that holds for at least the same projects, by words that stand alone."""
    if same_message(d, other):
        return _all_said(d, other)
    return (bool(d["source"]) and bool(other["source"]) and stands_alone(d["words"])
            and other["project_id"] in (None, d["project_id"]) and _all_said(d, other))


def _says_more(d: Mapping[str, Any]) -> tuple[bool, bool, bool, int]:
    """Of two identical entries the greatest stays: reading, summary, all projects, then the older number."""
    return (bool(_own(d["interpretation"])), bool(_own(d["summary"])), d["project_id"] is None,
            -int(str(d["id"])[2:]))


def _left_alone(conn: sqlite3.Connection) -> set[str]:
    """Entries never removed without asking: the owner said no (rejected, or undone), a waiting change names them, or a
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
    """[(goes, stays)] of every entry among the current ones that the code proves another contains. One that holds
    for a project only stays for a global one of the same message only by becoming global (nothing gets narrower);
    between two projects neither goes."""
    rows = store.list_decision_entries(conn, decisions.CURRENT)
    skip = _left_alone(conn)
    better: dict[str, list[store.Row]] = {}
    for d in rows:
        if d["id"] in skip:
            continue
        found = [o for o in rows if contained(d, o)
                 and not (contained(o, d) and _says_more(o) < _says_more(d))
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

# What a card shows is worked out here, once, so that both dashboards say the same (D-714). Word matching
# ignores quote marks and list dashes; "Show both in full" has the exact texts.

FOLD_OVER, FOLD_KEEP = 24, 6            # an unchanged stretch of more words is folded, these stay around a change
_TOKEN = re.compile(r"(?:\s+|(?<!\S)[-•/](?=\s))*\S+")      # a "-" or "/" that stands alone only separates
_SENTENCE_END = re.compile(r'(?<=[.!?])(?=\s)|(?<=[.!?]["”’)])(?=\s)|(?=\n)|(?= / )')
_QUOTES = '"“”„«»'


def _sentences(text: str) -> list[list[str]]:
    """The text as sentences of words, each word with the space before it."""
    return [t for t in (_TOKEN.findall(x) for x in _SENTENCE_END.split(text)) if t]


def _key(token: str) -> str:
    bare = re.sub(r"^(?:\s|[-•/](?=\s))+", "", token)
    return re.sub(r'\\(?=["\'])', "", bare).strip(_QUOTES)      # a quote written with a backslash is a quote


def _word(token: str) -> str:
    """The bare word, for "is it still there": no punctuation, no capitals."""
    return re.sub(r"^\W+|\W+$", "", _key(token)).casefold() or _key(token)


def _pairs(a: list[list[str]], b: list[list[str]]) -> list[tuple[int, int, int, int]]:
    """Which sentences of the old became which of the new, in order and only when alike enough: (old from,
    old to, new from, new to). One may have become up to three, and the other way round."""
    def words(s: list[list[str]]) -> list[str]:
        return [_word(t) for x in s for t in x]

    score: dict[tuple[int, int, int, int], float] = {}
    for i in range(len(a)):
        for j in range(len(b)):
            for n, m in ((1, 1), (1, 2), (2, 1), (1, 3), (3, 1)):
                if i + n > len(a) or j + m > len(b):
                    continue
                x, y = words(a[i:i + n]), words(b[j:j + m])
                r = difflib.SequenceMatcher(a=x, b=y, autojunk=False).ratio()
                if r >= 0.4:                     # several only when that fits clearly better than one
                    score[i, i + n, j, j + m] = (r - 0.05 * (n + m - 2)) * (len(x) + len(y))
    best = [[0.0] * (len(b) + 1) for _ in range(len(a) + 1)]
    take: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    for i in range(len(a), -1, -1):
        for j in range(len(b), -1, -1):
            if i < len(a):
                best[i][j] = best[i + 1][j]
            if j < len(b):
                best[i][j] = max(best[i][j], best[i][j + 1])
            for n, m in ((1, 1), (1, 2), (2, 1), (1, 3), (3, 1)):
                k = (i, i + n, j, j + m)
                if k in score and score[k] + best[i + n][j + m] >= best[i][j]:
                    best[i][j] = score[k] + best[i + n][j + m]
                    take[i, j] = k
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        if (i, j) in take:
            out.append(take[i, j])
            i, j = take[i, j][1], take[i, j][3]
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return out


def _sentence_diff(a: list[str], b: list[str]) -> list[tuple[str, str]]:
    ops = difflib.SequenceMatcher(a=[_key(t) for t in a], b=[_key(t) for t in b], autojunk=False).get_opcodes()
    changed = [o for o in ops if o[0] != "equal"]
    size = sum(max(o[2] - o[1], o[4] - o[3]) for o in changed)
    if changed and (len(changed) >= 3 or 2 * size > max(len(a), len(b))):   # reads better replaced as a whole
        return [("del", "".join(a)), ("ins", "".join(b))]
    out: list[tuple[str, str]] = []
    for n, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal" and not (0 < n < len(ops) - 1 and i2 - i1 <= 2):
            out.append(("same", "".join(b[j1:j2])))
        else:                                   # a word or two between two changes goes with them
            out += [("del", "".join(a[i1:i2])), ("ins", "".join(b[j1:j2]))]
    return out


def diff(old: str, new: str) -> list[list[Any]]:
    """One text showing both: [[op, text]] with op same|del|ins, and [["fold", text, words]] for a long
    unchanged stretch. Sentences are matched first, then words inside a changed sentence."""
    a, b = _sentences(old), _sentences(new)
    raw: list[tuple[str, str]] = []
    i = j = 0
    for x, x2, y, y2 in _pairs(a, b) + [(len(a), len(a), len(b), len(b))]:
        raw += [("del", "".join(s)) for s in a[i:x]] + [("ins", "".join(s)) for s in b[j:y]]
        if x < len(a):
            raw += _sentence_diff([t for s in a[x:x2] for t in s], [t for s in b[y:y2] for t in s])
        i, j = x2, y2
    runs: list[list[str]] = []                  # [same, del, ins] per stretch: one crossed out, one new
    for op, text in raw:
        if not text:
            continue
        if op == "same":
            if not runs or runs[-1][1] or runs[-1][2]:
                runs.append(["", "", ""])
            runs[-1][0] += text
        else:
            if not runs:
                runs.append(["", "", ""])
            runs[-1][1 if op == "del" else 2] += text
    out: list[list[Any]] = []
    for n, (same, gone, added) in enumerate(runs):
        if same:
            out += _folded(same, before=n > 0 or bool(out), after=bool(gone or added) or n < len(runs) - 1)
        if gone:
            out.append(["del", gone])
        if added:
            out.append(["ins", added if not gone or added[:1].isspace() else " " + added])
    return out


def _folded(text: str, before: bool, after: bool) -> list[list[Any]]:
    """An unchanged stretch; `before` / `after`: a change stands before / behind it."""
    words = _TOKEN.findall(text)
    head = FOLD_KEEP if before else 0
    tail = FOLD_KEEP if after else 0
    if len(words) <= FOLD_OVER:
        return [["same", text]]
    middle = words[head:len(words) - tail]
    parts: list[list[Any]] = [["same", "".join(words[:head])], ["fold", "".join(middle), len(middle)],
             ["same", "".join(words[len(words) - tail:])]]
    return [p for p in parts if p[1]]


def _matched(src: list[str], dst: list[str]) -> dict[int, int]:
    """{position in src: position in dst} of the words that are still there, wherever they moved to. Three
    words in a row (or a whole short text) count anywhere; a single one only between its old neighbours,
    so that a stray "the" somewhere else never counts as kept."""
    found: dict[int, int] = {}
    used: set[int] = set()
    while True:
        a = [w if i not in found else f"\0a{i}" for i, w in enumerate(src)]
        b = [w if j not in used else f"\0b{j}" for j, w in enumerate(dst)]
        m = difflib.SequenceMatcher(a=a, b=b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
        if not m.size or m.size < min(3, len(src), len(dst)):
            break
        for k in range(m.size):
            found[m.a + k] = m.b + k
            used.add(m.b + k)
    i = 0
    while i < len(src):
        if i in found:
            i += 1
            continue
        end = i
        while end < len(src) and end not in found:
            end += 1
        lo = found[i - 1] + 1 if i else 0
        hi = found[end] if end < len(src) else len(dst)
        if hi > lo:
            for m in difflib.SequenceMatcher(a=src[i:end], b=dst[lo:hi], autojunk=False).get_matching_blocks():
                # a lone word counts only right beside words that stayed, never somewhere in a long gap
                beside = (m.a == 0 and m.b == 0) or (m.a + m.size == end - i and m.b + m.size == hi - lo)
                for k in range(m.size if m.size > 1 or beside else 0):
                    if lo + m.b + k not in used:
                        found[i + m.a + k] = lo + m.b + k
                        used.add(lo + m.b + k)
        i = end
    return found


def _tokens(text: str) -> list[str]:
    return [t for s in _sentences(text) for t in s]


def _stretches(tokens: list[str], keep: set[int]) -> list[str]:
    """The runs of the tokens that are not in `keep`, as texts."""
    out: list[str] = []
    for i, t in enumerate(tokens):
        if i in keep:
            continue
        if i and i - 1 not in keep and out:
            out[-1] += t
        else:
            out.append(t)
    return [x.strip() for x in out]


def _provenance(sources: Mapping[str, str], result: str) -> tuple[list[list[str]], dict[str, list[str]]]:
    """A merged text: ([[numbers it comes from | "new", text]], {number: the stretches of it that go})."""
    res = _tokens(result)
    dst = [_word(t) for t in res]
    came: list[list[str]] = [[] for _ in res]
    lost: dict[str, list[str]] = {}
    for did, text in sources.items():
        src = _tokens(text)
        found = _matched([_word(t) for t in src], dst)
        for j in found.values():
            came[j].append(did)
        gone = _stretches(src, set(found))
        if gone:
            lost[did] = gone
    pieces: list[list[str]] = []
    for t, ids in zip(res, came):
        mark = ", ".join(ids) or "new"
        if pieces and pieces[-1][0] == mark:
            pieces[-1][1] += t
        else:
            pieces.append([mark, t])
    return pieces, lost


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _words_line(before: Mapping[str, Mapping[str, Any]], ids: Sequence[str], new: str | None) -> str:
    """What happens to the owner's words, as the first thing a card says. new: the words after (None: kept as
    they are)."""
    olds = [str(before[i]["words"]) for i in ids if before[i]["words"]]
    if not olds and not new:
        return "No words of yours in it"
    if new is None or (len(ids) == 1 and olds == [new]):
        return "Your words stay exactly as they are"
    dst = [_word(t) for t in _tokens(new)]
    total = going = 0
    kept: set[int] = set()
    whole = 0                               # sentences that go entirely, -1 once a sentence goes only in part
    for text in olds:
        sentences = _sentences(text)
        src = [_word(t) for s in sentences for t in s]
        found = _matched(src, dst)
        kept.update(found.values())
        total += len(src)
        going += len(src) - len(found)
        at = 0
        for s in sentences:
            hit = sum(at + k in found for k in range(len(s)))
            at += len(s)
            if not hit and whole >= 0:
                whole += 1
            elif hit < len(s):
                whole = -1
    added = len(dst) - len(kept)
    if not going and not added:
        return "Your words: all stay, only punctuation, quote marks or their order change"
    if not added and whole > 0:
        return f"{_n(whole, 'sentence')} of yours {'goes' if whole == 1 else 'go'}"
    parts = [f"{going} of {total} go" if going else f"all {total} stay"]
    if added:
        parts.append(f"{added} new")
    return "Your words: " + ", ".join(parts)


def _list_change(old: Sequence[str], new: Sequence[str]) -> tuple[list[str], list[str]]:
    have, want = {x.lower() for x in old}, {x.lower() for x in new}
    return [x for x in new if x.lower() not in have], [x for x in old if x.lower() not in want]


def _gone(labels: str, texts: Mapping[str, str]) -> dict[str, Any]:
    size = sum(len(t) for t in texts.values())
    text = "\n\n".join(t if len(texts) == 1 else f"{i}: {t}" for i, t in texts.items())
    return {"type": "gone", "label": f"{labels} ({size} characters)", "text": text}


def _changes_of(p: Mapping[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """A shorten, merge or categories proposal: the card's lines after the owner's words, and its rows."""
    after, before = p["after"], p["before"]
    merge = p["kind"] == "merge"
    kept_id = after.get("into") or next(iter(before))
    kept = before[kept_id]
    lines: list[str] = []
    rows: list[dict[str, Any]] = []
    for f in (*TEXT_FIELDS, *CATEGORY_FIELDS):
        if f not in after:
            continue
        label = LABELS[f]
        if f in CATEGORY_FIELDS:
            added, removed = _list_change(kept[f], after[f])
            if added or removed:
                counts = [f"+{len(added)}"] * bool(added) + [f"-{len(removed)}"] * bool(removed)
                lines.append(f"{label}: {', '.join(counts)}")
                rows.append({"type": "list", "label": label, "added": added, "removed": removed})
            continue
        new = str(after[f] or "")
        olds = {i: str(v[f]) for i, v in before.items() if v[f]} if merge and f != "title" else \
            {kept_id: str(kept[f])} if kept[f] else {}
        if f == "interpretation":                   # "none." is no reading
            olds = {i: t for i, t in olds.items() if t.strip().rstrip(".").lower() != "none"}
        if list(olds.values()) == ([new] if new else []):
            continue
        if not new:
            name = "Claude's summaries" if f == "summary" and len(olds) > 1 else \
                   "Claude's summary" if f == "summary" else "Claude's reading" if f == "interpretation" else label
            rows.append(_gone(f"{name} {'go' if len(olds) > 1 else 'goes'}", olds))
            if f != "words":                # the words line already says it
                repeats = f == "summary" and re.search(r"repeats? your words", p["reason"], re.I)
                lines.append(f"{name} {'go' if len(olds) > 1 else 'goes'}" +
                             (", it repeats your words" if repeats else ""))
            continue
        if f == "title":
            lines.append("New title")
        elif f != "words":
            lines.append(f"{label} {'is new' if not olds else 'changes'}")
        if merge and f in ("words", "interpretation"):
            pieces, lost = _provenance(olds, new)
            rows.append({"type": "from", "label": f"{label}, merged", "pieces": pieces})
            rows += [{"type": "lost", "label": f"{label}: goes from {i}", "texts": texts} for i, texts in lost.items()]
            if f == "words" and not lost:
                rows.append({"type": "note", "text": "Nothing of your words is lost."})
        else:
            rows.append({"type": "diff", "label": label, "parts": diff("\n".join(olds.values()), new)})
    for f in ("title", "words", "summary", "interpretation") if merge else ():
        for i, v in before.items():             # D-716: all that is lost of an entry merged away stands open
            text = str(v[f] or "")
            lost_title = f == "title" and i != kept_id and text != str(after.get(f) or kept[f])
            unset = f != "title" and f not in after and i != kept_id and text not in ("", str(kept[f] or ""))
            if lost_title or unset and text.strip().rstrip(".").lower() != "none":
                rows.append({"type": "lost", "label": f"{LABELS[f] if f != 'words' else 'Your words'}: goes from {i}",
                             "texts": [text]})
    return lines, rows


def _entry_row(label: str, v: Mapping[str, Any], goes: bool = False) -> dict[str, Any]:
    """A removed entry, or the one that holds now: the owner's words (else what Claude wrote), whole; of an
    entry that goes, Claude's other texts too (D-716)."""
    field = next((f for f in ("words", "summary", "interpretation", "title") if v[f]), "title")
    names = {**LABELS, "summary": "Claude's summary"}
    also = [[names[f], str(v[f])] for f in ("summary", "interpretation")
            if goes and f != field and v[f] and str(v[f]).strip().rstrip(".").lower() != "none"]
    return {"type": "entry", "label": label, "title": v["title"],
            "what": names[field], "text": str(v[field]), "also": also}


def _new_body(p: Mapping[str, Any]) -> str:
    """The text the entry has after the approval."""
    after = p["after"]
    kept_id = after.get("into") or next(iter(p["before"]))
    new = {**p["before"][kept_id], **after}
    return decisions.render_body(
        kept_id, new["title"], type=new["type"], date=new["date"], status=new["status"], summary=new["summary"],
        words=new["words"], source=new["source"], scope=new["scope"], interpretation=new["interpretation"],
        supersedes=new["supersedes"])


def _norm(text: str) -> list[str]:
    """The words of a text for comparing: no case, no punctuation, no spaces."""
    return [w for t in _tokens(text) if (w := re.sub(r"\W+", "", t).casefold())]


def _stands(words: list[str], targets: Sequence[list[str]]) -> bool:
    n = len(words)
    return any(t[i:i + n] == words for t in targets for i in range(len(t) - n + 1))


def dropped_pieces(text: str, targets: Sequence[list[str]]) -> list[list[list[Any]]]:
    """What of `text` stands in none of `targets` (each the words of one text that stays): [[[text, gone]]], one
    list per piece. Words count as moved only as a run of MOVED_RUN in order, as a whole short sentence or as a
    whole unchanged text; anything else is shown. A short piece stands with the words around it."""
    tokens: list[str] = []
    word_at: list[int] = []                 # the token of each word
    words: list[str] = []
    sentences: list[tuple[int, int]] = []
    for sentence in _sentences(text):
        start = len(words)
        for t in sentence:
            w = re.sub(r"\W+", "", t).casefold()
            if w:
                word_at.append(len(tokens))
                words.append(w)
            tokens.append(t)
        sentences.append((start, len(words)))
    if not words or words in targets:
        return []
    moved: set[int] = set()
    for i in range(len(words) - MOVED_RUN + 1):
        if _stands(words[i:i + MOVED_RUN], targets):
            moved.update(range(i, i + MOVED_RUN))
    for a, b in sentences:
        if 2 <= b - a < MOVED_RUN and _stands(words[a:b], targets):
            moved.update(range(a, b))
    windows: list[list[int]] = []           # [first word, behind the last]
    i = 0
    while i < len(words):
        if i in moved:
            i += 1
            continue
        end = i
        while end < len(words) and end not in moved:
            end += 1
        around = CONTEXT if end - i < CONTEXT_UNDER else 0
        lo, hi = max(0, i - around), min(len(words), end + around)
        if windows and lo <= windows[-1][1]:
            windows[-1][1] = hi
        else:
            windows.append([lo, hi])
        i = end
    gone = {word_at[k] for k in range(len(words)) if k not in moved}
    out = []
    for lo, hi in windows:
        first = word_at[lo - 1] + 1 if lo else 0            # with the punctuation that stands alone
        last = word_at[hi] if hi < len(words) else len(tokens)
        parts: list[list[Any]] = []
        for k in range(first, last):
            struck = k in gone
            body = tokens[k].lstrip()
            space = tokens[k][:len(tokens[k]) - len(body)]
            if parts and parts[-1][1] == struck:
                parts[-1][0] += tokens[k]
                continue
            if parts and not parts[-1][1]:          # a space between the two is never struck through
                parts[-1][0] += space
                parts.append([body, struck])
            else:
                parts.append([body if struck else tokens[k], struck])
        parts[0][0], parts[-1][0] = parts[0][0].lstrip(), parts[-1][0].rstrip()
        out.append([x for x in parts if x[0]])
    return out


def _said(v: Mapping[str, Any], f: str) -> str:
    """A text field of an entry: "" for none, for a reading "none." and for a recorder's note in the words."""
    text = POINTER_RE.sub("", str(v.get(f) or "")).strip()
    return "" if f != "words" and text.rstrip(".").lower() == "none" else text


def _dropped(p: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The owner's words that are in the old entries and in no entry afterwards (D-722) -> [{"who": "yours",
    "pieces"}] or []. What Claude wrote is never listed, dropped or not (D-725)."""
    before, after = p["before"], p["after"]
    if p["kind"] == "categories":
        return []
    by = after.get("by")
    kept_id = by if p["kind"] == "remove" else after.get("into") or next(iter(before))
    kept: dict[str, Any] = {}
    if kept_id:
        kept = {**before[kept_id], **({} if by else after)}
    targets = [w for f in (*TEXT_FIELDS, "scope") if (w := _norm(_said(kept, f)))]
    pieces: list[list[list[Any]]] = []
    for i in changed_ids(p):
        pieces += [x for x in dropped_pieces(_said(before[i], "words"), targets) if x not in pieces]
    return [{"who": "yours", "pieces": pieces}] if pieces else []


def _chunks(text: str) -> list[str]:
    """The text cut into sentences, a long one at its commas, and what has none into runs of words."""
    out: list[str] = []
    for sentence in _sentences(text):
        parts = ["".join(sentence)]
        if len(parts[0]) > PASSAGE_WHOLE:
            parts = re.split(r"(?<=[,;:])(?=\s)", parts[0])
        for part in parts:
            if len(part) > PASSAGE_WHOLE:
                tokens = _TOKEN.findall(part)
                out += ["".join(tokens[i:i + PASSAGE_WORDS]) for i in range(0, len(tokens), PASSAGE_WORDS)]
            else:
                out.append(part)
    return out


def _passage(words: str, going: Sequence[str]) -> list[str]:
    """The stretches of a holder's words that take the place of the `going` texts (D-726): the whole of a short
    quote; else, for each sentence that goes, the one that shares most with it (words in a row, else two words
    that say something). Nothing shared: the words from their start, cut when long."""
    if len(words) <= PASSAGE_WHOLE:
        return [words] if words else []
    chunks = _chunks(words)
    norms = [_norm(c) for c in chunks]
    seen: dict[str, int] = {}
    for n in norms:
        for w in set(n):
            seen[w] = seen.get(w, 0) + 1
    chosen: set[int] = set()
    for text in going:
        for part in _chunks(text):
            mine = _norm(part)
            runs = {tuple(mine[i:i + MOVED_RUN]) for i in range(len(mine) - MOVED_RUN + 1)}
            scores = []
            for n in norms:
                run = sum(tuple(n[i:i + MOVED_RUN]) in runs for i in range(len(n) - MOVED_RUN + 1))
                shared = set(mine) & set(n) - COMMON
                score = run * 2 + sum(1 / seen[w] for w in shared)
                scores.append(score if run or len(shared) >= 2 else 0)
            if scores and max(scores) > 0:
                chosen.add(scores.index(max(scores)))
    if not chosen:
        tokens = _TOKEN.findall(words)
        while len("".join(tokens)) > PASSAGE_WHOLE and len(tokens) > 1:
            tokens.pop()
        cut = "".join(tokens).strip()
        return [cut if cut == words.strip() else cut + " ..."]
    for i in sorted(chosen):
        lo = hi = i
        while len("".join(chunks[lo:hi + 1]).strip()) < PASSAGE_MIN and (lo or hi < len(chunks) - 1):
            if lo:
                lo -= 1
            else:
                hi += 1
        chosen.update(range(lo, hi + 1))
    spans: list[list[int]] = []             # [first chunk, behind the last]
    for i in sorted(chosen):
        if spans and spans[-1][1] == i:
            spans[-1][1] = i + 1
        else:
            spans.append([i, i + 1])
    return [("... " if a else "") + "".join(chunks[a:b]).strip() + (" ..." if b < len(chunks) else "")
            for a, b in spans]


def _replaced_by(p: Mapping[str, Any], others: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What takes the place of what goes (D-726) -> [{"kind": "replaced"|"already", "title", "pieces"}]: `by`
    of a remove, the entry a merge leaves, and for a shortened entry the ones its proposal names (`by`), else
    every other current one (`others`) that holds the words it loses, all of them. No holder named or found:
    nothing, none is guessed."""
    before, after = p["before"], p["after"]
    if p["kind"] in ("remove", "merge"):
        hid = after.get("by") if p["kind"] == "remove" else after["into"]
        if not hid:
            return []
        holder = before[hid] if p["kind"] == "remove" else {**before[hid], **after}
        words = _said(holder, "words")
        olds = [before[i] for i in changed_ids(p) if i != hid]      # what comes to the holder from elsewhere
        going = [t for v in olds if (t := _said(v, "words"))] or \
                [t for v in olds for f in ("summary", "interpretation") if (t := _said(v, f))]
        there = [w for f in (("words",) if any(_said(v, "words") for v in olds) else TEXT_FIELDS)
                 if (w := _norm(_said(holder, f)))]
        same = bool(going) and not any(dropped_pieces(t, there) for t in going)
        return [{"kind": "already" if same else "replaced", "title": holder["title"],
                 "pieces": _passage(words, going)}]
    if p["kind"] != "shorten" or "words" not in after:
        return []
    (i, old), = before.items()
    stays = [_norm(str(after["words"] or ""))]
    lost = ["".join(t for t, struck in parts if struck)          # sentence by sentence: each has its own holder
            for s in _sentences(_said(old, "words")) for parts in dropped_pieces("".join(s), stays)]
    by_id = {o["id"]: o for o in others}
    if after.get("replaced_by"):                                # one that is no longer current gets no line
        return [{"kind": "replaced", "title": o["title"], "pieces": _passage(_said(o, "words"), lost)}
                for h in after["replaced_by"] if (o := by_id.get(h))]
    found: dict[str, list[str]] = {}
    for text in lost:
        mine = _norm(text)
        holders = [o for o in others if o["id"] != i and len(mine) >= HELD_WORDS
                   and (old["project_id"] == o["project_id"] or o["project_id"] is None)
                   and _stands(mine, [_norm(_said(o, "words"))])]
        if not holders:
            return []
        best = max(holders, key=lambda o: (str(o["date"] or ""), str(o["id"])))
        found.setdefault(best["id"], []).append(text)
    return [{"kind": "already", "title": by_id[h]["title"], "pieces": _passage(_said(by_id[h], "words"), texts)}
            for h, texts in found.items()]


def card(p: Mapping[str, Any], others: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """One proposal for the page: `sentence`, the owner's words `dropped` and what they are `replaced_by` are
    all that stands open (D-722, D-725, D-726); `lines`, `rows` and `full` are the closed rest. `others`: the
    current entries, among which a shortened entry's lost words are looked for. `repeats` is always empty
    (the preview reads it)."""
    after, before = p["after"], p["before"]
    ids = changed_ids(p)
    by = after.get("by")
    rows: list[dict[str, Any]] = []
    itself = p["status"] == "approved" and p["decided_by"] == DUPLICATE_BY and p["kind"] == "remove"
    if p["kind"] == "remove":
        what = f"{ids[0]} goes away: {by} says all of it. " + (
            "Exact duplicate, removed without asking." if after.get("duplicate") else
            f"Contained in {by}, removed without asking.") if itself else f"{', '.join(ids)} goes away: " + (f"{by} says what holds now." if by
                                                   else "it was a one-off that is over.")
        count = sum(len(_tokens(str(before[i]["words"] or ""))) for i in ids)
        mine = [_word(t) for i in ids for t in _tokens(str(before[i]["words"] or ""))]
        there = [_word(t) for t in _tokens(str(before[by]["words"] or ""))] if by else []
        if not count:
            lines = ["No words of yours go"]
        elif len(_matched(mine, there)) == len(mine):
            lines = [f"Your words: all {count} are also in {by}"]
        else:
            lines = [f"Your words: all {count} go with {'the entry' if len(ids) == 1 else 'the entries'}"]
        if not by:
            lines.append("A one-off that is over")
        rows = [_entry_row(f"{i} goes", before[i], goes=True) for i in ids]
        if by:
            rows.append(_entry_row(f"{by} holds now", before[by]))
    else:
        what = (f"{', '.join(ids)} become one entry, {after['into']}." if p["kind"] == "merge" else
                f"{ids[0]}: {'shorter text' if p['kind'] == 'shorten' else 'other topics or search words'}.")
        rest, rows = _changes_of(p)
        lines = [_words_line(before, ids, after.get("words") if "words" in after else None), *rest]
    full = [{"title": f"{i} {'holds now' if i == by else 'now'}", "text": v["body"]} for i, v in before.items()]
    if p["kind"] in ("merge", "shorten"):
        full.append({"title": f"{after.get('into') or ids[0]} after approval", "text": _new_body(p)})
    elif p["kind"] == "categories":
        full += [{"title": f"{LABELS[f]} after approval", "text": ", ".join(after[f])}
                 for f in CATEGORY_FIELDS if f in after]
    heading = "Exact duplicate" if after.get("duplicate") else f"Contained in {by}" if itself else HEADINGS[p["kind"]]
    sentence = ITSELF_SENTENCE if itself else \
        re.split(r" (?:Longer because|Not removed by itself):", p["reason"])[0]
    stands = None if p["kind"] == "remove" else before[after.get("into") or ids[0]]
    return {"id": p["id"], "kind": p["kind"], "heading": heading, "what": what, "lines": lines,
            "reason": p["reason"], "sentence": sentence, "dropped": _dropped(p), "repeats": [],
            "replaced_by": _replaced_by(p, others),
            "global_note": GLOBAL_NOTE if stands and stands["project_id"] is None else None,
            "rows": rows, "full": full, "saved": chars_saved(p), "status": p["status"], "stale_why": p["stale_why"]}


def page(conn: sqlite3.Connection, shown: Callable[[Mapping[str, Any]], bool] | None = None,
         others: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """The dashboard's "Tidy up decisions": the open proposals (a stale one says so and can only be
    rejected), the approved ones of the last week, newest first (undo), and the progress. `shown` and
    `others`: a reader who may see only some proposals and entries."""
    rows = [p for p in store.decision_proposals(conn)          # a withdrawn one is never shown
            if not (p["status"] == "rejected" and p["decided_by"] == DUPLICATE_BY)
            and (shown is None or shown(p))]
    waiting, done, recent = [], [], []
    by_code = 0
    named = referenced(conn)
    if others is None:
        others = store.list_decision_entries(conn, decisions.CURRENT)
    week_ago = (datetime.now(timezone.utc) - timedelta(days=UNDO_DAYS)).isoformat()
    rows = [p for p in rows if p["status"] == "approved" or not waiting_confirmation(p)]
    for p in rows:
        if p["status"] == "open":
            why = stale_why(conn, p, named)               # a read: the write paths record it (recheck)
            waiting.append(card({**p, "status": "stale" if why else "open", "stale_why": why}, others))
        elif p["status"] == "stale":
            waiting.append(card(p, others))
        elif p["status"] == "approved":
            done.append(chars_saved(p))
            by_code += p["decided_by"] == DUPLICATE_BY      # no decision of the owner's: not in "N of M decided"
            if str(p["decided_at"]) >= week_ago:
                recent.append(p)
    recent.sort(key=lambda p: str(p["decided_at"]), reverse=True)
    mine = [p for p in recent if p["decided_by"] != DUPLICATE_BY][UNDO_MAX:]     # the code's all keep their Undo
    recent = [p for p in recent if p not in mine]
    rejected = sum(p["status"] == "rejected" for p in rows)
    decided = [str(p["decided_at"]) for p in rows if p["status"] in ("approved", "rejected")]
    return {"open": waiting, "approved": [{**card(p, others), "decided_at": p["decided_at"],
                                           "by_code": p["decided_by"] == DUPLICATE_BY} for p in recent],
            "done": len(done) - by_code + rejected, "total": len(rows) - by_code, "saved": sum(done),
            "last": max(decided, default=None)}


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
