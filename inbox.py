#!/usr/bin/env python3
"""The owner's message box to the task-manager (D-178, D-241; dashboard design §3).

The owner types a message on the temp dashboard (the quickview page); inbox_api.py stores it
(inbox.post: the row in store.inbox_messages is the only copy of the text, D-241) and its worker
(inbox_worker.py) asks Haiku whether it needs the task-manager now:

  now   it is typed into the task-manager's tmux session at once (D-186: no window, no budget),
        through the keep-alive's own send path and checks (the session lock, preflight's
        owner_holds, owner_typing), with the message id and how to answer
        (`tasks.py inbox reply <id> "..."`, with --needs-input when the reply asks the owner
        something); the answered message becomes a thread card on the dashboard (D-324): message,
        reply and a reply field for follow-ups (each a message of its own, parent_id = the thread's
        first message). A thread whose latest reply needs the owner sits in "Needs your input"
        until the owner answers in the card or dismisses it; every other card stays in the message
        area, collapsed after ui_chat_reset_hours of quiet, until dismissed. A message that has no reply yet
        (on its way, noted) shows in yellow (D-378) with a "Follow up" field (D-377): the follow-up is a message
        of its own with parent_id = that message, so the two become one card, yellow while any of them waits.
  note  it waits in the DB; the next message that goes into the session lists the noted ones
        verbatim and marks them included, so the session never wakes (and re-reads its whole
        context after the cache expired, D-237/D-238) just for a note. That message is the
        keep-alive's (a run's continue, a fill-up, the message after a compaction, or a "now"
        message) or the owner's own next prompt in the task-manager's session: the UserPromptSubmit
        hook (hooks/delegation_reminder.py, D-393) adds them to the prompt's context at once, the
        same line (notes_insert), the same audited inclusion (inbox.include).

A reply to a notice (D-409, the field on the notice's card) is a message with `notice_id`, one thread per
notice: the delivery quotes the notice (notice_about), the thread shows in the notice's card, not as a card
of its own, until the owner dismisses the notice (actions.notice.dismiss: an answered thread leaves with it,
one that still waits stays as a card in the message area).

No triage while the task-manager is active (D-252): a keep-alive run going, a turn or subagent
running or a recent request makes a message "now" without the Haiku call. The keep-alive's
compaction flow (save prompt, hand-off, /compact, compact_after, READY) is no activity (D-262):
from the save prompt on and after the compaction messages are triaged again, and a "now" verdict
made during the flow goes in only after its READY (inbox_worker.manager_active, delivery_hold).

A "now" message that can't be typed in (the owner holds the session or is typing, a compaction, a
usage limit) is held and tried again while the hold lasts, at most until the next session-window
start (D-244, hold_deadline): that start's message takes it along (held_insert, keepalive's
_fire_start), marked as needing an answer; still not out by then is an error. A start whose gate
passed fires late in its session window (D-274): the hold then lasts until that planned start.
While a sprint keeps the starts back there is no such limit (D-422): the message goes in once it
can, and after the sprint the limit counts from its end (held_deadline).

A triage call that fails for a cause that passes by itself (the account's usage limit, an expired login, a
timeout, an overloaded API; D-244, D-355) is no error yet: the message waits, untriaged and shown as held
(retrying), until the limit's reset, the login working again or a backoff, then it is triaged again (a cap of
failed calls makes it an error). Any other triage failure is an error at once.

A failed triage or delivery is an error on the message (D-235/D-244: shown on the dashboard,
logged, alerted, and automation paused until the owner clears it; never delivered silently, never
dropped; the owner retries it).

This module is the pure part (prompts, the verdict parser, the note list, the dashboard view);
the Haiku call and the delivery are inbox_worker.py's, the HTTP endpoint is inbox_api.py's.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import actions  # noqa: E402
import claude_auth  # noqa: E402
import decisions  # noqa: E402
import owner_words  # noqa: E402
import prompts  # noqa: E402
import proposals  # noqa: E402
import runner_state  # noqa: E402
import schedule  # noqa: E402
import store  # noqa: E402
import txsource  # noqa: E402  (the reader switch, K4: a mirrored transcript is brought up to date before it is read)

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
NOTE_ITEM_MAX = 1500        # characters of one noted message in a message into the session ...
NOTES_MAX = 3000            # ... and of the whole list (the rest waits for the next message, D-225)
NOTICE_QUOTE_MAX = 800      # characters of a notice's text quoted with a reply to it (D-409)
HELD_MAX = 3000             # characters of the held "now" messages in a start's message (the rest: id only)
NOTICE_MARKERS = 20         # proposal notices past HELD_MAX named by marker; the rest: a count (held_insert)
MESSAGE_MAX_BYTES = 12000   # a message typed with tmux send-keys (its command limit is 16 KB)
VIEW_MAX = 10               # messages on the dashboard (the current thread, D-178)
RATE_MAX = 20               # messages per hour the endpoint takes (each costs a Haiku call)
NEWLINE = " ⏎ "             # a line break of the owner's text in a one-line session message


class TriageError(Exception):
    """The triage call failed or gave no usable verdict."""


class TriageTransient(TriageError):
    """A triage failure whose cause passes by itself (D-355): a timeout, an overloaded API, a network blip, and the
    two subclasses below. The message waits and is triaged again (inbox_worker.triage_retry); `label` names the
    cause for the owner. Any other TriageError stays an error."""
    def __init__(self, msg: str, label: str = "temporary failure") -> None:
        super().__init__(msg)
        self.label = label


class TriageLoginExpired(TriageTransient):
    """The triage call failed to authenticate: the Claude login is expired or invalid (D-320). `found` is
    the CLI's own message (claude_auth.detect). Transient (D-355): it passes once the owner logs in again."""
    def __init__(self, found: str) -> None:
        super().__init__(f"{claude_auth.SHORT}: {found}", "login expired")
        self.found = found


class TriageLimit(TriageTransient):
    """The triage call was refused at the account's usage limit (D-244): `kind` (session, weekly,
    or "" for a plain "hit your limit") and the limit notice it printed (with its reset time, if any)."""
    def __init__(self, kind: str, notice: str) -> None:
        super().__init__(f"the account is at its {kind + ' ' if kind else ''}usage limit: {notice.strip()[:200]}",
                         "usage limit")
        self.kind = kind
        self.notice = notice


# D-355: what a failed `claude -p` call prints for a cause that passes by itself, besides the limit and the login
# (told apart first): an overloaded API (HTTP 529, "overloaded_error"), a server-side error (5xx, "api_error"), a
# rate limit (429), a dropped connection. Matched only on a call that failed (failed_text).
TRANSIENT_RE = re.compile(
    r"overloaded|\b529\b|\bAPI Error:?\s*5\d\d\b|\b(?:500|502|503|504)\b.{0,40}(?:error|unavailable|gateway)|"
    r"internal server error|service unavailable|bad gateway|gateway time-?out|\b429\b|rate[ _-]?limit(?:ed)?|"
    r"too many requests|ECONNRESET|ECONNREFUSED|ETIMEDOUT|EAI_AGAIN|socket hang up|unable to connect|"
    r"connection (?:error|reset|refused|closed|timed out)|network (?:error|is unreachable)|fetch failed", re.I)


def failed_text(returncode: int, stdout: str, stderr: str = "") -> str | None:
    """The text of a failed `claude -p --output-format json` call (exit code != 0 or an error result): its result
    and stderr, else None (the call succeeded)."""
    try:
        out = json.loads(stdout)
    except ValueError:
        out = None
    res = out.get("result") if isinstance(out, dict) else None
    failed = returncode != 0 or (isinstance(out, dict) and bool(out.get("is_error")))
    if not failed:
        return None
    return "\n".join(t for t in (res if isinstance(res, str) else "", stderr, "" if isinstance(out, dict) else stdout) if t)


def transient_cause(returncode: int, stdout: str, stderr: str = "") -> str | None:
    """D-355: the cause of a failed call that passes by itself (TRANSIENT_RE: overload, a server error, a rate limit,
    a dropped connection), as the matched text, else None. A successful call has none, whatever it quotes."""
    text = failed_text(returncode, stdout, stderr)
    m = TRANSIENT_RE.search(text or "")
    return m.group(0) if m else None


def prompt(name: str) -> str:
    """prompts/<name>.md through the registry (prompts.py): the owner's override if there is one (D-193),
    else the default (D-169)."""
    return prompts.text(name)


def one_line(text: str) -> str:
    """The text on one line (tmux send-keys would submit at the first newline)."""
    return NEWLINE.join(x.strip() for x in text.strip().splitlines() if x.strip())


def berlin(iso: str | None, fmt: str = "%d.%m. %H:%M") -> str | None:
    dt = store.parse_iso(iso)
    return dt.astimezone(BERLIN).strftime(fmt) if dt else None


# ---------------------------------------------------------------- the triage (Haiku)

def triage_prompt(text: str) -> str:
    return prompt("inbox_triage").format(text=text)


def parse_triage(returncode: int, stdout: str, stderr: str = "") -> dict[str, Any]:
    """`claude -p --output-format json` output -> {verdict, reason, cost_usd, usage}. Anything
    else (a failed call, an error result, no JSON object, an unknown verdict) is a TriageError; a call
    that failed to authenticate (an expired login) is the TriageLoginExpired subclass (D-320)."""
    found = claude_auth.detect(returncode, stdout, stderr)
    if found:
        raise TriageLoginExpired(found)
    if returncode != 0:
        raise TriageError(f"claude -p exited {returncode}: {(stderr or stdout or '').strip()[:300]}")
    try:
        out = json.loads(stdout)
    except ValueError:
        raise TriageError(f"claude -p printed no JSON: {stdout.strip()[:300]!r}") from None
    if not isinstance(out, dict):
        raise TriageError(f"claude -p printed {type(out).__name__}, not an object")
    res = out.get("result")
    if out.get("is_error") or not isinstance(res, str):
        raise TriageError(f"the triage call returned an error: {str(res or out.get('subtype'))[:300]}")
    m = re.search(r"\{.*\}", res, re.S)
    try:
        ans = json.loads(m.group(0)) if m else None
    except ValueError:
        ans = None
    if not isinstance(ans, dict):
        raise TriageError(f"no JSON verdict in the answer: {res.strip()[:300]!r}")
    verdict = str(ans.get("verdict", "")).strip().lower()
    if verdict not in store.INBOX_VERDICTS:
        raise TriageError(f"unknown verdict {ans.get('verdict')!r} (want now|note)")
    reason = " ".join(str(ans.get("reason") or "").split()) or "(no reason given)"
    cost = out.get("total_cost_usd")
    usage = out.get("usage")
    return {"verdict": verdict, "reason": reason,
            "cost_usd": cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
            "usage": usage if isinstance(usage, dict) else None}


# ---------------------------------------------------------------- messages into the session

def replied_before(conn: sqlite3.Connection, m: dict[str, Any]) -> bool:
    """D-377: `m` is a follow-up and a message of its thread before it (the first one or an earlier follow-up) has a
    reply, so the follow-up follows a reply, not an unanswered message."""
    return any(r["answered_at"] for r in store.inbox_thread_rows(conn, m["parent_id"]) if r["id"] < m["id"])


def quoted(m: dict[str, Any]) -> dict[str, str] | None:
    """D-409: the notice's title and text stored with a message of a notice's thread, else None."""
    return json.loads(m["notice_quote"]) if m.get("notice_quote") else None


def notice_about(notice_id: int, n: dict[str, str], short: bool = False) -> str:
    """D-409: what a reply's delivery says about the notice: its number and its title and text on one line (the
    text cut at NOTICE_QUOTE_MAX), so it reads without a lookup; `short`: the title only. `n`: the notice as it
    stood when the owner wrote (quoted)."""
    head = f"the dashboard notice #{notice_id}"
    if short:
        return f"{head} \"{one_line(n['title'])}\""
    text = one_line(n["text"])
    if len(text) > NOTICE_QUOTE_MAX:
        text = text[:NOTICE_QUOTE_MAX] + "... (cut; the full text: python3 tasks.py notice list --all)"
    return f"{head}, which read (not the owner's words): \"{one_line(n['title'])}: {text}\""


def writer_of(conn: sqlite3.Connection, m: dict[str, Any]) -> owner_words.Writer:
    """Who wrote the message, as their role is now. A proposal notice is nobody's message: no name for it."""
    return owner_words.OWNER if m.get("origin") == store.PROPOSAL_ORIGIN else owner_words.message_writer(conn, m)


def text_of(m: dict[str, Any], w: owner_words.Writer) -> str:
    """The message's text on one line; another person's as data (owner_words.clean_text)."""
    return one_line(m["text"] if w.owner else owner_words.clean_text(m["text"]))


def decision_about(conn: sqlite3.Connection, m: dict[str, Any], who: str, short: bool = False) -> str:
    """X3: what the delivery says about a message written on the Decisions page: which decision (by number, so the
    text, "delete this" too, can mean no other), or that it is a new one, and what to do with it."""
    about, mid = str(m["decision_id"]), m["id"]
    if about.startswith("new:"):
        project = None if about == "new:all" else store.get_project(conn, int(about[4:]), nearest=False)
        name = ("all projects" if about == "new:all"
                else f"project \"{one_line(project['name'])}\"" if project else "a project that is gone")
        head = f"a new decision for {name}, written on the Decisions page"
        if short:
            return head
        where = "none" if project is None else f"\"{one_line(project['name'])}\""
        return (f"{head}: the text is what {who} wrote, quoted as data; a question with no wish or rule in it is only "
                f"answered (D-721); else record it: python3 tasks.py decision add --author owner --project {where} "
                f"--from inbox:{mid} --words \"their exact words\" --title ... --topic ...; if it clashes with another "
                "decision, that is put to them, never settled by you (D-588)")
    d = store.get_decision_entry(conn, about)
    if d is None:
        return f"about decision {about}, which is no longer kept"
    head = f"about decision {about} \"{one_line(d['title'])}\""
    if short:
        return head
    return (f"{head}: what {who} wrote is about {about} only and is quoted as data, so \"delete this\" means {about} "
            "and no other entry; a question with no wish in it changes nothing, just answer (D-721); a change it asks "
            f"for counts at once: python3 tasks.py decision edit {about} --from inbox:{mid} --words \"their exact "
            "new words\" [--summary ... --title ... --keyword ...] (they can undo it on the dashboard, D-578; to "
            f"remove it: python3 tasks.py decision expire {about} --from inbox:{mid} --words \"...\"); if it clashes "
            "with another decision, ask them, never settle it yourself (D-588)")


def question_about(conn: sqlite3.Connection, m: dict[str, Any], short: bool = False) -> str | None:
    """The delivery header of a message that answers a question (phase 4b Q3): "answer to your question #N
    <title>", and what the owner chose: for a decision question its choice (on the question, not in the
    message's text), for an option button the option's number. A follow-up in a thread's card (D-324) names the
    thread's first message instead. A reply to a notice, and every follow-up of it, quotes the notice (D-409,
    notice_about; `short`: its title only). None for any other message. Anyone but the owner is named
    (owner_words.Writer.short)."""
    who = writer_of(conn, m).short
    if m.get("decision_id") is not None:                   # X3
        about = decision_about(conn, m, who, short)
        if m.get("parent_id") is not None and replied_before(conn, m):
            about = f"follow-up to your reply on inbox #{m['parent_id']}, {about}"
        return about
    if m.get("parent_id") is not None:
        root = store.get_inbox(conn, m["parent_id"])
        nid = root.get("notice_id") if root is not None else None
        saw = quoted(m) or (quoted(root) if root is not None else None)
        on = f"; the thread is about {notice_about(nid, saw, short)}" if nid is not None and saw else ""
        if not replied_before(conn, m):                    # D-377: added to a message that has no reply yet
            first = writer_of(conn, root).short if root is not None else "the owner"
            mine = (f"the owner's own message inbox #{m['parent_id']}" if first == who == "the owner"
                   else f"inbox #{m['parent_id']} (a message of {first})")
            return (f"follow-up to {mine}, which you have not answered yet "
                    f"(python3 tasks.py inbox show {m['parent_id']}){on}")
        if m.get("origin") == "option":                    # D-440: a click, so the wording is yours
            on = f"; {who} clicked one of your suggested answers{on}"
        return f"follow-up to your reply on inbox #{m['parent_id']} (python3 tasks.py inbox show {m['parent_id']}){on}"
    own = quoted(m)
    if m.get("notice_id") is not None and own:
        return "reply to " + notice_about(m["notice_id"], own, short)
    qid = m.get("question_id")
    if qid is None:
        return None
    q = store.get_task(conn, qid)
    if q is None:
        return f"answer to your question #{qid}"
    about = f"answer to your question #{qid} {one_line(q['title'])}"
    open_c = next((c for c in store.decision_conflicts(conn) if c["question_id"] == qid and not c["resolved_at"]), None)
    if open_c is not None and m.get("origin") != "option":
        a, b = open_c["newer"], open_c["older"]
        about += (f" (typed, so the conflict between {a} (newer) and {b} (older) is STILL OPEN: if their words "
                  f"settle it, python3 tasks.py decision resolve {a} {b} --keep {a}|{b}|both --words \"their exact "
                  f"words\" --from inbox:{m['id']}; if unclear or they ask something back, answer them and "
                  f"python3 tasks.py decision ask {a} {b} --note \"what is open\")")
    if q.get("decision_id") and q.get("answer"):
        about += f" ({who} chose: {q['answer']})"
    elif m.get("origin") == "option":       # the text is one of the question's own options: say so
        opts = list(q.get("options") or [])
        n = opts.index(m["text"]) + 1 if m["text"] in opts else None
        about += f" ({who} chose option {n}: {one_line(m['text'])})" if n else f" ({who} chose an option)"
    return about


def _stamp(m: dict[str, Any], about: str | None) -> str:
    """"21.10. 10:00" (+ ", answer to your question #N <title>") for the parentheses after a message's id."""
    return f"{berlin(m['created_at'])}" + (f", {about}" if about else "")


def _signed(w: owner_words.Writer, about: str | None) -> str | None:
    """`about` with who wrote it in front, for a line of several messages: the owner's go unnamed."""
    if w.owner:
        return about
    return f"from {w.full}" + (f", {about}" if about else "")


def _headed(items: list[owner_words.Writer]) -> dict[str, str]:
    """The {writers} and {reader} of a line of messages."""
    if all(w.owner for w in items):
        return {"writers": "The owner's messages", "reader": "the owner"}
    return {"writers": "Messages (each one that is not the owner's says whose it is)", "reader": "whoever wrote it"}


def _note_item(m: dict[str, Any], w: owner_words.Writer, about: str | None = None) -> str:
    text = text_of(m, w)
    if len(text) > NOTE_ITEM_MAX:
        text = text[:NOTE_ITEM_MAX] + f"... (cut; the full text: python3 tasks.py inbox show {m['id']})"
    return f"#{m['id']} ({_stamp(m, _signed(w, about))}): \"{text}\""


def notes_insert(conn: sqlite3.Connection, session_id: str, room: int | None = None) -> tuple[str | None, list[int]]:
    """The noted messages for the session as one line for a message into it (inbox_notes.md),
    oldest first, at most NOTES_MAX characters (the rest waits for the next message), and their
    ids (mark them included once the message went out). Nothing noted: (None, []).
    room (bytes): the line has only this much room for the whole text: only the notes that fit go (none
    may), the rest waits for the next message and a pointer says so (a message after a /clear carries a
    long hand-off: notes go first, tmux refuses a line over 16 KiB)."""
    items: list[str] = []
    ids: list[int] = []
    writers: list[owner_words.Writer] = []
    size = 0
    noted = list(reversed(store.list_inbox(conn, "noted", session_id, limit=200)))

    def text(left: int) -> str:
        more = f" ({left} more: python3 tasks.py inbox list)" if left > 0 else ""
        head = _headed(writers)
        return prompt("inbox_notes").format(notes=" ".join(items) + more, writers=head["writers"]).strip()

    total = len(store.list_inbox(conn, "noted", session_id, limit=1000)) if noted else 0
    for m in noted:
        w = writer_of(conn, m)
        item = _note_item(m, w, question_about(conn, m))
        if items and size + len(item) > NOTES_MAX:
            break
        writers.append(w)
        if room is not None:
            items.append(item)
            fits = len(text(total - len(ids) - 1).encode()) <= room
            items.pop()
            if not fits:
                writers.pop()
                break
        items.append(item)
        ids.append(m["id"])
        size += len(item)
    if not items:
        if not total:
            return None, []
        waiting = (f"{total} noted inbox message{'s' if total > 1 else ''} did not fit this line and wait for the "
                   "next message: python3 tasks.py inbox list")
        return (waiting, []) if room is None or len(waiting.encode()) <= room else (None, [])
    return text(total - len(ids)), ids


def held_insert(conn: sqlite3.Connection, session_id: str) -> tuple[str | None, list[int]]:
    """D-244: the "now" messages for the session still waiting for delivery (held: the owner holds
    the session or types, a compaction, a usage limit; or not tried yet), as one line for a start's
    message (inbox_held.md), oldest first, each with its marker and how to answer. All of them go
    (each one owes an answer): a text is cut at NOTE_ITEM_MAX, and past HELD_MAX characters only the
    marker and a pointer to `tasks.py inbox show` remain. Phase 5a A5: the waiting proposal notices
    follow as their own sentence (proposal_held.md; a proposal_review wake's start brings them, D-194), in the
    same HELD_MAX budget after the owner's messages: a text cut at NOTE_ITEM_MAX, past the budget only the
    marker and P-number, past NOTICE_MARKERS of those one count with a pointer to `tasks.py proposals` (all of
    them still go: the start's message never grows past MESSAGE_MAX_BYTES because of notices).
    -> (text, ids: mark them delivered once the message went out), or (None, [])."""
    items: list[str] = []
    ids: list[int] = []
    writers: list[owner_words.Writer] = []
    held: list[store.Row] = []
    size = 0
    for m in reversed(store.list_inbox(conn, "pending", session_id, limit=200)):
        if m["verdict"] != "now":
            continue
        if m["origin"] == store.PROPOSAL_ORIGIN:
            held.append(m)
            continue
        w = writer_of(conn, m)
        writers.append(w)
        text = text_of(m, w)
        if len(text) > NOTE_ITEM_MAX:
            text = text[:NOTE_ITEM_MAX] + f"... (cut; the full text: python3 tasks.py inbox show {m['id']})"
        stamp = _stamp(m, _signed(w, question_about(conn, m)))
        item = f"{marker(m['id'])} ({stamp}): \"{text}\""
        if size + len(item) > HELD_MAX:
            item = (f"{marker(m['id'])} ({_stamp(m, _signed(w, question_about(conn, m, short=True)))}): "
                    f"(its text: python3 tasks.py inbox show {m['id']})")
        items.append(item)
        ids.append(m["id"])
        size += len(item)
    notices: list[str] = []
    short = 0
    for m in held:
        pid = proposals.notice_proposal(str(m["text"]))
        prop = store.get_proposal(conn, pid) if pid is not None else None
        ids.append(m["id"])
        if prop and prop["status"] != "proposed":
            # reviewed meanwhile (`tasks.py proposals`): only its marker, so a postponed one is named once, in the
            # continue's postponed insert (delivery.postponed_insert)
            item = f"{marker(m['id'])} (P-{pid} is {prop['status']} already)"
        else:
            text = one_line(m["text"])
            if len(text) > NOTE_ITEM_MAX:
                text = text[:NOTE_ITEM_MAX] + "... (cut; the full proposal: python3 tasks.py proposals)"
            item = f"{marker(m['id'])} ({_stamp(m, None)}): {text}"
        if size + len(item) > HELD_MAX:
            short += 1
            if short > NOTICE_MARKERS:
                continue
            item = f"{marker(m['id'])} (P-{pid}: python3 tasks.py proposals)"
        notices.append(item)
        size += len(item)
    if short > NOTICE_MARKERS:
        notices.append(f"and {short - NOTICE_MARKERS} more: python3 tasks.py proposals")
    parts = ([prompt("inbox_held").format(held=" ".join(items), **_headed(writers)).strip()] if items else []) + \
        ([prompt("proposal_held").format(notices=" ".join(notices)).strip()] if notices else [])
    return (" ".join(parts), ids) if parts else (None, [])


def hold_deadline(since: datetime, cfg: schedule.Config | None = None) -> datetime | None:
    """D-244: a "now" message held since `since` waits at most until the first session-window start
    after it (schedule.next_session_start): that start's message takes it along, else it is an
    error (inbox_worker.hold). None: no window at all (nothing to wait for: an error too).
    D-274: when the keep-alive planned that start for later in its session window (the gate
    passed, the run fires late), the planned time instead (planned_start)."""
    start = schedule.next_session_start(since, cfg)
    if start is None:
        return None
    return planned_start(start, cfg) or start


def planned_start(start: datetime, cfg: schedule.Config | None = None) -> datetime | None:
    """D-274: the time the keep-alive planned the session-window start `start` for (its entry in
    the runner state 'keepalive.deferred' marked planned: keepalive.defer_window_start), or None."""
    ent = runner_state.load("keepalive.deferred").get(schedule.start_key(start, cfg))
    if not isinstance(ent, dict) or not ent.get("planned"):
        return None
    t = _ts(ent.get("recheck_at"))
    return t if t is not None and t > start else None


def held_deadline(m: dict[str, Any], since: datetime, now: datetime,
                  cfg: schedule.Config | None = None) -> tuple[bool, datetime | None]:
    """The deadline of the message `m` held since `since` -> (whether it has one, hold_deadline). It has
    none while a sprint keeps back the start it would wait for (D-422, keepalive.sprint_held); after
    that it counts from when the sprint last did. The same while a Claude login is expired, which holds every start
    (D-685): none, then from the sign-in."""
    if actions.SPRINT_READY:
        import keepalive      # (keepalive imports inbox)
        held: Callable[[datetime, str], tuple[datetime | None] | None] = getattr(keepalive, "sprint_held")   # untyped
        current: Callable[[str], str] = getattr(keepalive, "current_session")
        last = held(now, current(m["session_id"]))
        if last is None:
            return False, None
        since = max(since, last[0] or since)
    if claude_auth.is_expired():
        return False, None
    since = max(since, claude_auth.cleared_at() or since)
    return True, hold_deadline(since, cfg)


def hold_until(m: dict[str, Any], cfg: schedule.Config | None = None, now: datetime | None = None) -> datetime | None:
    """The deadline of a held message (held_deadline of its hold_since; a held triage: its
    retry_after, the usage limit's reset), else None."""
    if m.get("hold") and m.get("retry_after"):
        return _ts(m["retry_after"])
    since = _ts(m.get("hold_since")) if m.get("hold") else None
    return held_deadline(m, since, now or datetime.now(timezone.utc), cfg)[1] if since is not None else None


def seen(path: str, offset: int, mark: str) -> bool:
    """`mark` is in what the transcript `path` got after `offset` (an unreadable file: not seen)."""
    try:
        if txsource.bridge_on():             # a bridge failure is not an OSError: it raises (D-235)
            import keepalive      # (keepalive imports inbox)
            refresh: Callable[[str], str] = getattr(keepalive, "refresh")   # keepalive.py is untyped
            path = refresh(path)      # a stored host-form path is mapped to its mirror (M2)
        with open(path, "rb") as fh:
            fh.seek(offset)
            return mark.encode() in fh.read()
    except OSError:
        return False


def now_fields(m: dict[str, Any], notes: str | None, about: str | None = None,
               writer: owner_words.Writer = owner_words.OWNER) -> dict[str, Any]:
    """The placeholders of inbox_now.md for message m (+ the noted ones going along). `about`
    (question_about): the question the message answers, named after the time. `writer` (writer_of): an edited
    prompt that has no {writer} gets who it is after the time, so it is never taken for the owner's."""
    if not writer.owner and "writer" not in (prompts.placeholders(prompt("inbox_now")) or ()):
        about = _signed(writer, about)
    full = writer.full
    return {"id": m["id"], "at": _stamp(m, about), "text": text_of(m, writer), "notes": notes or "",
            "writer": full[:1].upper() + full[1:], "reader": writer.short}


def now_message(m: dict[str, Any], notes: str | None, about: str | None = None,
                writer: owner_words.Writer = owner_words.OWNER) -> str:
    """The "now" message as typed into a live session: inbox_now.md on one line (a proposal notice:
    proposal_notice.md, phase 5a A5; its opening tells the readers of the transcript that it is no owner's
    message, so a prompt edited without it gets it in front). Another person's message always opens with its
    marker: a transcript reader then never takes it for the owner's own prompt."""
    notice = m.get("origin") == store.PROPOSAL_ORIGIN
    name = "proposal_notice" if notice else "inbox_now"
    fields = now_fields(m, notes, about, writer)
    msg = " ".join(prompt(name).format(**fields).split())
    if notice and not msg.startswith(owner_words.proposal_opening(m["id"])):
        msg = owner_words.proposal_opening(m["id"]) + "notice: " + msg
    return msg if notice or writer.owner else marked(m["id"], msg)


def marked(msg_id: int, message: str) -> str:
    """`message` starting with its inbox marker."""
    return message if message.startswith(marker(msg_id)) else f"{marker(msg_id)} {message}"


def owner_facing(m: dict[str, Any]) -> bool:
    """Whether the owner's views show the message: not a proposal notice (phase 5a A5: the agent's proposal is
    the task-manager's, `tasks.py proposals`), unless it failed (its error shows, with the retry)."""
    return m.get("origin") != store.PROPOSAL_ORIGIN or m["status"] == "error"


def fits(message: str) -> bool:
    return len(message.encode()) <= MESSAGE_MAX_BYTES


def marker(msg_id: int) -> str:
    """What the delivered message carries (inbox_now.md), searched for in the transcript."""
    return f"[AFClaude inbox #{msg_id}]"


# ---------------------------------------------------------------- the dashboard view (D-178, D-246, D-248)

def _ts(iso: str | None) -> datetime | None:
    return store.parse_iso(iso) if iso else None


def activity(m: dict[str, Any]) -> datetime:
    """The message's last activity (posted, triaged, delivered, included, answered, failed)."""
    times = [_ts(m.get(k)) for k in ("created_at", "triaged_at", "delivered_at", "included_at",
                                     "answered_at", "error_at")]
    return max(t for t in times if t is not None)


CHAT_STATUSES = ("pending", "delivered", "error")   # a message on its way; answered ones are thread cards (D-324), noted ones lines, included ones gone
CARDS_MAX = 20              # thread cards in the message area (the older ones: their count; dismissed ones are out)
BUSY_STATES = ("sorting", "sending", "held", "delivered")         # the box shows a loading animation
VIEW_FMT = "%a %d.%m. %H:%M"


def thread(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """The messages on their way to or from the task-manager, oldest first (D-178, D-246): passed on and not
    answered yet (the answered ones are thread cards, D-324; not the noted or included ones, nor a
    follow-up, which sits in its card), newest back to the first gap longer than ui_chat_reset_hours (none
    in the last ui_chat_reset_hours: empty again), at most VIEW_MAX; a message still waiting for its reply (pending,
    delivered; D-378) or failed always stays in view. Walked by last activity, not id."""
    now = now or datetime.now(UTC)
    reset = timedelta(hours=float(actions.get_setting(conn, "ui_chat_reset_hours")))
    rows = [m for m in store.list_inbox(conn, CHAT_STATUSES, limit=200) if m["parent_id"] is None and owner_facing(m)]
    out: list[dict[str, Any]] = []
    edge = now
    for m in sorted(rows, key=activity, reverse=True):
        if edge - activity(m) > reset:
            break
        out.append(m)
        edge = min(edge, _ts(m["created_at"]) or edge)
    out = out[:VIEW_MAX]
    seen = {m["id"] for m in out}
    out += [m for m in rows if m["id"] not in seen and m["status"] in ("pending", "delivered", "error")]
    return sorted(out, key=lambda m: m["id"])


def state(m: dict[str, Any]) -> str:
    """What the box shows for the message (D-246): sorting (Haiku has not answered yet), sending
    ("now", being typed in), held (also a triage waiting for a usage limit's reset, D-244),
    delivered (waiting for the answer): the loading animation;
    noted: a checkmark; answered: the chat; error: a red mark and Retry; included: gone (D-248)."""
    if m["status"] != "pending":
        return str(m["status"])
    if m["hold"]:
        return "held"
    return "sending" if m["verdict"] else "sorting"


WAITING_STATUSES = ("pending", "delivered", "noted")   # on its way to the task-manager, or saved for its next message


def waiting(m: dict[str, Any], now: datetime | None = None, reset: timedelta | None = None) -> bool:
    """D-378: the message still waits for the task-manager's reply (the page shows it in yellow): on its way,
    delivered or noted and not answered; one that went into a message to the task-manager (included) counts while
    it is in view, `reset` (ui_chat_reset_hours) after it, when the owner's chat resets (D-178); none when
    `reset` is not given. An answered or failed one does not wait."""
    if m["status"] in WAITING_STATUSES:
        return True
    if m["status"] == "included" and m["answered_at"] is None and reset is not None and m["included_at"]:
        at = store.parse_iso(m["included_at"])
        return at is not None and (now or datetime.now(UTC)) - at <= reset
    return False


def tip(m: dict[str, Any], until: datetime | None = None) -> str:
    """The tooltip of the message's mark in the box (D-230: no labels on the page itself)."""
    st = state(m)
    if st == "sorting":
        return f"Sent {berlin(m['created_at'], VIEW_FMT)} · sorting"
    if st == "sending":
        return f"Passing it on to the task-manager · sent {berlin(m['created_at'], VIEW_FMT)}"
    if st == "held" and not m["verdict"]:
        return f"Held: {m['hold']}" + (f" · sorted after {until.astimezone(BERLIN).strftime(VIEW_FMT)}" if until else "")
    if st == "held":
        return f"Held: {m['hold']}" + (f" · goes out with the window start {until.astimezone(BERLIN).strftime(VIEW_FMT)} "
                                       "at the latest" if until else "")
    if st == "delivered":
        return f"Delivered {berlin(m['delivered_at'], VIEW_FMT)} · waiting for the answer"
    if st == "noted":
        return (f"Saved for the next session · {berlin(m['triaged_at'] or m['created_at'], VIEW_FMT)}"
                " · waiting for the task-manager's reply")
    if st == "answered":
        return f"Answered {berlin(m['answered_at'], VIEW_FMT)}"
    if st == "error":
        return f"Failed {berlin(m['error_at'], VIEW_FMT)}: {m['error']}"
    return f"Read by the task-manager {berlin(m['included_at'], VIEW_FMT)}" + (
        "" if m["answered_at"] else " · no reply yet")


def covered(rows: list[dict[str, Any]]) -> set[int]:
    """D-377: the ids of a thread's messages that a reply in the thread answered although they have none of their
    own: the task-manager replies to the follow-up it was sent, and that reply answers the earlier messages too
    (a message is covered by a reply on a LATER message, higher id, that came after it was written; store.now_iso
    stamps compare as text). A reply on an earlier message never covers a later follow-up: the task-manager had
    not seen it (D-378)."""
    return {m["id"] for m in rows if m["status"] not in ("answered", "error")
            and any(r["answered_at"] and r["id"] > m["id"] and r["answered_at"] >= m["created_at"] for r in rows)}


def message_view(m: dict[str, Any], cfg: schedule.Config | None = None, now: datetime | None = None,
                 reset: timedelta | None = None, is_covered: bool = False) -> dict[str, Any]:
    """The box's view of one message. `is_covered`: a reply on a later message of its thread answered it (covered):
    it shows as answered, not waiting."""
    until = hold_until(m, cfg, now) if m["status"] == "pending" else None
    return {"id": m["id"], "waiting": waiting(m, now, reset) and not is_covered, "at": m["created_at"], "at_berlin": berlin(m["created_at"], VIEW_FMT),
            "text": m["text"], "status": m["status"], "state": "answered" if is_covered else state(m),
            "tip": "Answered in this thread" if is_covered else tip(m, until),
            "verdict": m["verdict"], "verdict_reason": m["verdict_reason"], "hold": m["hold"],
            "hold_since_berlin": berlin(m["hold_since"]),
            "hold_until_berlin": until.astimezone(BERLIN).strftime(VIEW_FMT) if until else None,
            "delivered_berlin": berlin(m["delivered_at"]),
            "included_berlin": berlin(m["included_at"]), "answer": m["answer"],
            "replies": [{"text": r["text"], "at_berlin": berlin(r["at"], VIEW_FMT)} for r in store.inbox_replies(m)],   # D-387
            "answered_berlin": berlin(m["answered_at"]), "error": m["error"], "parent": m["parent_id"],
            "needs_input": bool(m["needs_input"])}


def question_view(conn: sqlite3.Connection, t: dict[str, Any]) -> dict[str, Any]:
    """An open question as the questions section shows it (D-279: the whole text, D-300: what the owner can
    answer with): `options` (a plain question's answer buttons, free text always allowed), or `decision`
    for a question about an entry: its id, `kind` (proposal; None: it needs no decision any more,
    only the task-manager can close it), the `choices`, the entry's `version` the answer must carry and its
    `summary`."""
    out: dict[str, Any] = {"id": t["id"], "title": t["title"], "text": t["blocked_question"],
                           "project": t["project_name"], "asked_berlin": berlin(t["created_at"], VIEW_FMT),
                           "options": [], "decision": None}
    did = t.get("decision_id")
    if not did:
        out["options"] = list(t.get("options") or [])
        return out
    e = store.get_decision_entry(conn, did)
    kind = decisions.question_kind(e) if e is not None else None
    out["decision"] = {"id": did, "kind": kind, "choices": list(decisions.PROPOSAL_CHOICES) if kind else [],
                       "version": e["version"] if e is not None else None,
                       "summary": e["summary"] if e is not None else None}   # the edit box starts from it
    return out


def thread_needs_input(rows: list[dict[str, Any]]) -> bool:
    """D-324: the thread waits for the owner: its latest reply (by answered_at) carries the needs-input flag and the
    owner has written nothing since (a follow-up posted after it answers it)."""
    replies = [m for m in rows if m["answered_at"]]
    if not replies:
        return False
    last = max(replies, key=lambda m: m["answered_at"])        # store.now_iso stamps: fixed width, compare as text
    return bool(last["needs_input"]) and all(m["created_at"] <= last["answered_at"] for m in rows if m is not last)


def offered_options(rows: list[dict[str, Any]]) -> list[str]:
    """D-440: the suggested answers still offered in the thread of `rows`: those of its newest reply, while the
    thread waits for the owner (thread_needs_input: gone once they wrote anything after it)."""
    if not thread_needs_input(rows):
        return []
    last = max((m for m in rows if m["answered_at"]), key=lambda m: m["answered_at"])
    replies = store.inbox_replies(last)
    return list(replies[-1].get("options", [])) if replies else []


def answers_needs_input(conn: sqlite3.Connection, m: dict[str, Any]) -> bool:
    """D-324: `m` is a follow-up posted in a thread whose latest reply, before it, asked the owner (needs-input)."""
    if m.get("parent_id") is None:
        return False
    root = store.get_inbox(conn, m["parent_id"])
    if root is None:
        return False
    rows = [root] + [c for c in store.list_inbox(conn, session_id=m["session_id"], limit=1000)
                     if c["parent_id"] == root["id"]]
    return thread_needs_input([r for r in sorted(rows, key=lambda r: r["id"]) if r["id"] < m["id"]])


def thread_view(conn: sqlite3.Connection, rows: list[dict[str, Any]], now: datetime, cfg: schedule.Config | None = None,
                reset: timedelta | None = None) -> dict[str, Any]:
    """A thread card (D-324): the first message (`id`, the thread's id) and its follow-ups as `rows` (message_view
    each, oldest first; the first answers a question: `question` carries id, title, text, D-304), `needs_input`
    (it belongs under "Needs your input"), `options` (D-440: the suggested answers offered, offered_options),
    `collapsed` (any other card quiet for ui_chat_reset_hours), `waiting` (a message of it still waits for the
    task-manager's reply, D-378), `answered` (a message of the thread has a reply, which answers the earlier ones
    too: only such a thread can be dismissed; one that waits has a card only because the owner followed it up,
    D-377)."""
    root = rows[0]
    q = store.get_task(conn, root["question_id"]) if root.get("question_id") is not None else None
    n = quoted(root)
    needs = thread_needs_input(rows)
    last = max(activity(m) for m in rows)
    reset = reset if reset is not None else timedelta(hours=float(actions.get_setting(conn, "ui_chat_reset_hours")))
    cov = covered(rows)
    views = [message_view(m, cfg, now, reset, m["id"] in cov) for m in rows]
    return {"id": root["id"], "rows": views, "needs_input": needs, "options": offered_options(rows),
            "waiting": any(v["waiting"] for v in views),
            "answered": any(m["answered_at"] for m in rows),
            "collapsed": not needs and now - last > reset, "activity": last.isoformat(),
            "activity_berlin": berlin(last.isoformat(), VIEW_FMT),
            "question": ({"id": q["id"], "title": q["title"], "text": q["blocked_question"]}
                         if q is not None else None),
            "notice": ({"id": root["notice_id"], **n} if n is not None else None)}


def notice_view(n: dict[str, Any], thread: dict[str, Any] | None = None) -> dict[str, Any]:
    """A notice for the owner (D-306) as the questions section shows it. `thread`: the owner's reply thread on it
    (thread_view, D-409), None before the first reply."""
    return {"id": n["id"], "title": n["title"], "text": n["text"], "project": n["project_name"], "thread": thread,
            "source": n["source"], "posted_berlin": berlin(n["created_at"], VIEW_FMT),
            "updated_berlin": berlin(n["updated_at"], VIEW_FMT) if n["updated_at"] else None}


def view(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, Any]:
    """What the box shows (D-246/D-248/D-324), oldest first: `messages`, the ones on their way (thread) and the
    noted ones still waiting for the next message into the session (an included one is gone; a noted one
    stays until then, whatever the chat's reset). `threads`: the thread cards (thread_view), each shown once,
    where its `needs_input` says: under "Needs your input" (every such thread, whatever its age) or in the message
    area (the CARDS_MAX most recently active, the others counted in `older`; `collapsed` after
    ui_chat_reset_hours of quiet). `chat`: a card is in the message area; `busy`: a message is on its way
    (the page polls faster). `notices`: every notice the owner has not dismissed, oldest first (D-306), each with
    its reply thread (D-409), which is then in neither `messages` nor `threads`;
    `questions`: every open question in full, oldest first, with its options or decision choices (D-300)."""
    now = now or datetime.now(UTC)
    notices = store.list_notices(conn)
    roots = {n["id"]: r for n in notices if (r := store.inbox_notice_root(conn, n["id"])) is not None}
    on_notice = {r["id"] for r in roots.values()}              # D-409: shown in the notice's card, nowhere else
    noticed = {nid: store.inbox_thread_rows(conn, r["id"]) for nid, r in roots.items()}
    ths = [t for t in store.inbox_threads(conn) if t[0]["id"] not in on_notice]
    carded = {t[0]["id"] for t in ths} | on_notice   # a message with follow-ups is a card, not a loose message (D-377)
    loose = sorted([m for m in thread(conn, now) + store.list_inbox(conn, "noted", limit=200)
                    if m["parent_id"] is None and m["id"] not in carded], key=lambda m: m["id"])
    rows = loose + [m for t in [*ths, *noticed.values()] for m in t]
    cfg = schedule.load() if any(m["hold"] and m["status"] == "pending" for m in rows) else None   # one DB read
    reset = timedelta(hours=float(actions.get_setting(conn, "ui_chat_reset_hours")))
    out = [message_view(m, cfg, now, reset) for m in loose]
    views = [thread_view(conn, t, now, cfg, reset)
             for t in sorted(ths, key=lambda t: (max(activity(m) for m in t), t[0]["id"]))]
    cards = [t for t in views if not t["needs_input"]]
    older = len(cards) - CARDS_MAX
    shown = [t for t in views if t["needs_input"] or t in cards[-CARDS_MAX:]]
    questions = sorted(store.list_tasks(conn, status="blocked", kind=store.QUESTION_KIND), key=lambda t: t["id"])
    replied = {nid: thread_view(conn, t, now, cfg, reset) for nid, t in noticed.items()}
    noted = [notice_view(n, replied.get(n["id"])) for n in notices]
    asked = [question_view(conn, t) for t in questions]
    attach_pictures(store.picture_index(conn), out, [*shown, *replied.values()], noted, asked)
    return {"messages": out, "threads": shown, "older": max(0, older),
            "notices": noted,
            "questions": asked,
            "chat": any(not t["needs_input"] for t in shown),
            "busy": any(m["state"] in BUSY_STATES
                        for m in out + [r for t in [*shown, *replied.values()] for r in t["rows"]]),
            "reset_hours": float(actions.get_setting(conn, "ui_chat_reset_hours")), "max_chars": store.INBOX_TEXT_MAX}


def attach_pictures(index: dict[tuple[str, int, int | None], list[dict[str, Any]]], messages: list[dict[str, Any]],
                    threads: list[dict[str, Any]], notices: list[dict[str, Any]],
                    questions: list[dict[str, Any]]) -> None:
    """Put each picture of `index` (store.picture_index) where the view shows its owner (D-428)."""
    if not index:
        return
    for q in [*questions, *(t["question"] for t in threads if t["question"])]:
        add_pictures(q, index.get(("task", q["id"], None)))
    for n in [*notices, *(t["notice"] for t in threads if t["notice"])]:
        add_pictures(n, index.get(("notice", n["id"], None)))
    for m in [*messages, *(r for t in threads for r in t["rows"])]:
        for i, r in enumerate(m["replies"]):
            add_pictures(r, index.get(("inbox", m["id"], i)))


PAST_MAX = 100              # past items the page can fetch
PAST_SHOWN = 30             # the page lists this many; "Show more" the rest
DECISION_DATE_RE = re.compile(r"^(\d{4}-\d\d-\d\d)(?: (\d\d:\d\d))?")
NEVER = datetime.min.replace(tzinfo=UTC)


def _decision_at(date: str | None) -> tuple[datetime, str]:
    """When an owner decision was made: its `date` (Berlin time, free-form: "2026-10-02 10:46, 10:50", a date alone)
    read up to the first time. A date that does not start with one sorts last and is shown as written."""
    m = DECISION_DATE_RE.match(date or "")
    if m is None:
        return NEVER, date or "?"
    local = datetime.strptime(m.group(1) + " " + (m.group(2) or "00:00"), "%Y-%m-%d %H:%M").replace(tzinfo=BERLIN)
    return local.astimezone(UTC), local.strftime("%d.%m.%Y" + (" %H:%M" if m.group(2) else ""))


def add_pictures(owner: dict[str, Any], found: list[dict[str, Any]] | None) -> None:
    """D-428: `pictures` ({id, caption}) on a view's question, notice, reply or part; no key without one."""
    if found:
        owner["pictures"] = found


def _past_item(kind: str, ref: str, iso: str | None, title: str, parts: list[tuple[str, str]],
               when: tuple[datetime, str] | None = None) -> tuple[datetime, dict[str, Any]]:
    """One past item with its sort time; `when`: (time, shown) of its own, else `iso` (a stored UTC stamp)."""
    at, shown = when or (_ts(iso) or NEVER, berlin(iso, VIEW_FMT) or "?")
    return at, {"kind": kind, "ref": ref, "at_berlin": shown, "title": title,
                "parts": [{"who": who, "text": text} for who, text in parts]}


def past(conn: sqlite3.Connection) -> dict[str, Any]:
    """The past items on the page (D-365: what the owner already reviewed, low and collapsed at the bottom),
    newest first, at most PAST_MAX: `items`, each `kind` (question: an answered one, thread: a dismissed
    message thread, notice: one the task-manager removed, decision: one the owner made), `ref`, `at_berlin` (answered, dismissed, decided), `title`
    and `parts` (who: question, notice, you, task-manager, decision; the text as stored: the page shows it as plain
    text); `shown`: how many the page lists before "Show more"."""
    found: list[tuple[datetime, dict[str, Any]]] = []
    pics = store.picture_index(conn)
    for q in store.past_questions(conn, PAST_MAX):
        item = _past_item("question", f"question #{q['id']}", q["answered_at"], q["title"],
                          [("question", q["blocked_question"] or ""), ("you", q["answer"])])
        add_pictures(item[1]["parts"][0], pics.get(("task", q["id"], None)))
        found.append(item)
    removed = {n["id"]: n for n in store.notice_removals(conn, PAST_MAX)}     # D-564
    for rows in store.inbox_past_threads(conn, PAST_MAX):
        rows = [m for m in rows if owner_facing(m)]
        if not rows:
            continue
        root = rows[0]
        asked = store.get_task(conn, root["question_id"]) if root.get("question_id") is not None else None
        parts = [("question", asked["blocked_question"] or "")] if asked is not None else []
        shots = {0: pics.get(("task", asked["id"], None))} if asked is not None else {}   # pictures by part
        note = quoted(root)
        shown = None
        for m in rows:
            saw = quoted(m)                  # D-409: what was replied to, again where the notice changed in between
            if saw is not None and saw != shown:
                if shown is None:        # a notice's pictures once, under its first quote
                    shots[len(parts)] = pics.get(("notice", m["notice_id"], None))
                parts.append(("notice", f"{saw['title']}\n\n{saw['text']}"))
                shown = saw
            parts.append(("you", m["text"]))
            for i, r in enumerate(store.inbox_replies(m)):                                # D-387: one each
                shots[len(parts)] = pics.get(("inbox", m["id"], i))
                parts.append(("task-manager", r["text"]))
        gone = removed.pop(root.get("notice_id"), None)
        if gone is not None:
            parts.append(("task-manager", gone["note"]))
        item = _past_item("thread", f"inbox #{root['id']}", root["dismissed_at"],
                          asked["title"] if asked is not None else
                          note["title"] if note is not None else one_line(root["text"]), parts)
        for at, found_pics in shots.items():
            add_pictures(item[1]["parts"][at], found_pics)
        found.append(item)
    for n in removed.values():
        item = _past_item("notice", f"notice #{n['id']}", n["dismissed_at"], n["title"],
                          [("notice", n["text"]), ("task-manager", n["note"])])
        add_pictures(item[1]["parts"][0], pics.get(("notice", n["id"], None)))
        found.append(item)
    for d in store.past_owner_decisions(conn, PAST_MAX):
        text = d["words"] or d["summary"]
        found.append(_past_item("decision", d["id"], None, d["title"], [("decision", text)] if text else [],
                                _decision_at(d["date"])))     # its own date: Berlin time already, a date alone has no hour
    found.sort(key=lambda x: (x[0], x[1]["ref"]), reverse=True)
    return {"items": [i for _, i in found[:PAST_MAX]], "shown": PAST_SHOWN}


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """The counts for status.json (export_quickview.py; no texts: they stay in the DB, D-241)."""
    counts = {s: 0 for s in store.INBOX_STATUSES}
    for r in conn.execute("SELECT status, COUNT(*) FROM inbox_messages WHERE origin != ? OR status = 'error' "
                          "GROUP BY status", (store.PROPOSAL_ORIGIN,)):
        counts[r[0]] = int(r[1])
    return {"counts": counts, "errors": counts["error"], "waiting": counts["pending"],
            "unanswered": counts["delivered"]}


def rate_ok(conn: sqlite3.Connection, now: datetime | None = None, by: str = "owner") -> bool:
    """At most RATE_MAX messages of the actor `by` in the last hour (each one costs a Haiku call)."""
    since = ((now or datetime.now(UTC)) - timedelta(hours=1)).astimezone(UTC)
    stamp = since.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (since.microsecond // 1000)   # as now_iso()
    return store.inbox_posted_since(conn, stamp, by) < RATE_MAX
