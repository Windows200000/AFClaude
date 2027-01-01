#!/usr/bin/env python3
"""UserPromptSubmit hook: remind AFClaude manager sessions, on EVERY user message,
to delegate instead of doing the work themselves (user rule, 2026-09-29).

Registered in the user's ~/.claude/settings.json, so it runs for all sessions, but it
only adds context for AFClaude sessions:
  - the session's cwd is inside an AFClaude work dir (AFCLAUDE_DIRS), or
  - CLAUDE_GUARD_DISABLE=1 (set for every session AFClaude launches via ka_resume.sh).
Other sessions get no output. It never blocks a prompt.

Phase 5a A5 (docs/phase5a_plan.md §3.8): it also carries the one-line notice of finished agent runs not
delivered yet (delivery.notice_for_session), once, to the project's task-manager only. No run waiting is one
read-only query on the database (stdlib sqlite3, no repo import); the repo's modules load only when one waits.
A failure of that part is a line in the context and on stderr (D-235), the reminder itself still goes out.

D-393: the same hook also carries the owner's inbox messages noted for this session (triaged "note", not included
yet) to the project's task-manager as soon as the owner types a prompt: the same line as the keep-alive's insert
(inbox.notes_insert), marked included by the same audited action (inbox.include), so no later message repeats
them. A prompt that is itself an AFClaude message (the keep-alive's start, compaction or "now" message, which
carries the notes and marks them after it went out; owner_words.KEEPALIVE_PREFIXES) gets none, or the notes
would come twice (a long one arrives as a paste: unwrapped first); a slash command, "!" or "#" line gets none either
(it never reaches the model). If the sender marked them in between, inbox.include leaves them out and the hook adds
nothing; the sender's own include of ids the hook took is a no-op too. A failure is a line in the context, nothing is
marked, the prompt still goes through. Limits: the hook is killed at its 5 s timeout (a kill after the marking would
lose the notes: every DB wait is BUSY s, normally far less); only a task-manager whose cwd is in AFCLAUDE_DIRS gets
it (as the run notice); the notes are keyed by the session's current id (a /clear the keep-alive has not recorded yet
delays them to its next message).

D-717: and the health page's failing checks and new warnings (health_notice.py), which also come after a tool call.

D-417 (docs/chat_run_plan.md step 3): when the keep-alive's watch has noted that the task-manager's chat is a run now,
the session's next prompt (a worker's report or a timer's end runs this hook too) carries the run's pace and the
window's end once (keepalive.note_chat_run writes the text, pace_notice deletes it), so nothing is typed for it.

D-441: a prompt that is a subagent's report (is_agent_report: the agent's hand-back message, or an agent's task
notification with its result; not a background command's, a monitor's or an owner message) tells the project's
task-manager to update the progress first, with the age of its own last progress entry (the runners' notes don't
count), the stages in progress and when the goals last changed (prompts/report_progress.md). One read-only query on
a session matched by its current id; no other prompt reaches the database for it.

D-698: the same way the line of the pace watch (pace_watch.take), where no tool call brought it before.
"""
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# default: the checkout this hook file lives in (phase 5e G3: no host path in the code; the hook is registered by the path of
# the checkout it belongs to, so the default follows a move of the checkout)
AFCLAUDE_DIRS = [d for d in os.environ.get(
    "AFCLAUDE_DIRS", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))).split(":") if d]

REMINDER = (
    "AFClaude manager reminder: you are the manager, not the worker. Delegate this "
    "request to a subagent (Agent tool) unless it is so small that delegating would cost "
    "more context than doing it (a one-line check, a status-file update, a commit). This "
    "also applies when the user asks you directly to do or test something. If the user "
    "just resolved or answered something, close its question in the AFClaude DB first."
)


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# a closed run of the project this session is the task-manager of, not delivered yet: other sessions (driven agents,
# a task-manager whose runs are all delivered) keep the fast path
WAITING_SQL = ("SELECT 1 FROM agent_runs r JOIN projects p ON p.id = r.project_id WHERE p.manager_session = ? "
               "AND r.delivered_at IS NULL AND r.ended_at IS NOT NULL LIMIT 1")
BUSY = 1.0      # seconds a DB lock is waited for, one try: the hook's timeout is 5 s (store.quick_waits)
BUSY_NOTE = "AFClaude: the run-summary notice waits for the next call (the database was busy)"
# D-393: a noted, not yet included inbox message of this session; the cheap check that keeps every other prompt off
# the repo's modules
NOTED_SQL = "SELECT 1 FROM inbox_messages WHERE status = 'noted' AND session_id = ? LIMIT 1"
INBOX_BUSY_NOTE = "AFClaude: the owner's noted inbox messages wait for the next prompt (the database was busy)"
PACE_SQL = "SELECT payload FROM runner_state WHERE component = 'keepalive' AND path = ?"      # D-417: ["pace_notes", session]
PACE_BUSY_NOTE = "AFClaude: the run's pace waits for the next prompt (the database was busy)"
PROGRESS_BUSY_NOTE = "AFClaude: update the progress first; its details are left out (the database was busy)"
LOCAL_PREFIXES = ("/", "!", "#")    # a slash command, bash mode, a memory note: no model turn (D-235: never marked unseen)
INBOX_ACTOR = "runner:hook"        # the harness's hook, not the agent (as tasks.py run-hook)
# D-441: the harness's two ways to hand over a subagent's report. The hand-back message comes with its first line when
# it starts a turn and without it mid-turn, and the harness's own notes stand indented above its header; the
# notification that only points at that message is not a second report
HANDBACK = re.compile(r'\s*(?:Another Claude session sent a message[^\n]*:\s*)?(?:<agent-message from="[^"]*">\n'
                      r'(?:(?:[ \t][^\n]*)?\n)*)?\[Subagent hand-back\]')
NOTIFICATION = re.compile(r"<task-notification>(.*?)(?:</task-notification>|\Z)", re.S)
AGENT_SUMMARY = re.compile(r'<summary>Agent "')
POINTS_AT_HANDBACK = "<result>This agent's report was delivered to you as a message"
# the task-manager's project: its own last progress entry, the goals' last entry, one row per open stage (or one
# row without a stage); no row for any other session
PROGRESS_SQL = (
    "SELECT (SELECT e.ts FROM docs d JOIN doc_entries e ON e.doc_id = d.id WHERE d.project_id = p.id "
    "AND d.name = 'progress' AND e.author LIKE 'task-manager:%' ORDER BY e.id DESC LIMIT 1) AS progress_ts, "
    "(SELECT e.ts FROM docs d JOIN doc_entries e ON e.doc_id = d.id WHERE d.project_id = p.id "
    "AND d.name = 'goals' ORDER BY e.id DESC LIMIT 1) AS goals_ts, t.id, t.title, t.status "
    "FROM projects p LEFT JOIN tasks t ON t.project_id = p.id AND t.status IN ('in_progress', 'finishing') "
    "WHERE p.id = (SELECT id FROM projects WHERE manager_session = ? ORDER BY id LIMIT 1) "
    "ORDER BY t.stage_seq, t.id")
STAGES_NAMED = 6        # per status; more are counted
TITLE_MAX = 50


def run_notice(session, prompt=""):
    """The notice of undelivered runs for this session if it is a task-manager, else ''; never for the host check's
    prompt (owner_words.HOST_CHECK_PREFIX: the notice is told once, and its turn is thrown away). A DB that is not
    there is an error in the live checkout (D-235); in another checkout (a worktree, .git is no directory) there
    is nothing to deliver. Every DB wait is BUSY s with no retry, so the hook ends well inside its timeout and
    the notice is claimed only once its text is built (delivery.notice_for_session)."""
    if not session:
        return ""
    db = db_path()
    if db is None:
        return ""
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=BUSY)
    try:
        waiting = ro.execute(WAITING_SQL, (session,)).fetchone()
    finally:
        ro.close()
    if waiting is None:
        return ""
    sys.path.insert(0, REPO)
    import delivery
    import owner_words
    import store
    if owner_words.unwrap_paste(prompt or "").lstrip().startswith(owner_words.HOST_CHECK_PREFIX):
        return ""
    with store.quick_waits(BUSY):
        conn = store.connect(db)
        try:
            return delivery.notice_for_session(conn, session)
        finally:
            conn.close()


def db_path():
    """The database file: $AFCLAUDE_DB, else AFCLAUDE_DATA/afclaude.db (datadir: the environment, else the setup's
    docker/.env; stdlib only, so the fast path still imports no other repo module). None in another checkout (a
    worktree: .git is no directory) with no data folder or no DB: there is nothing to deliver there. In the live
    checkout an unset data folder raises DataDirError (no default, D-180) and a missing DB is an error (D-235),
    raised by the caller's connect."""
    sys.path.insert(0, REPO)
    import datadir
    live = os.path.isdir(os.path.join(REPO, ".git"))
    try:
        db = os.environ.get("AFCLAUDE_DB") or os.path.join(datadir.data_dir(), "afclaude.db")
    except datadir.DataDirError:
        if live:
            raise
        return None
    if not os.path.isfile(db) and not live:
        return None
    return db


def inbox_notice(session, prompt):
    """D-393: the owner's noted inbox messages for this session as the keep-alive's notes insert, if it is a
    task-manager and `prompt` is not an AFClaude message itself, else ''; the messages are marked included
    (inbox.include, audited) once the text is built, last, so a failure marks nothing. One read-only query
    when nothing is noted; every DB wait is BUSY s with no retry (the hook's timeout is 5 s)."""
    if not session:
        return ""
    db = db_path()
    if db is None:
        return ""
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=BUSY)
    try:
        noted = ro.execute(NOTED_SQL, (session,)).fetchone()
    finally:
        ro.close()
    if noted is None:
        return ""
    sys.path.insert(0, REPO)
    import actions
    import inbox
    import owner_words
    import store
    # the keep-alive's text arrives as a paste for a long one (owner_words.unwrap_paste, as prompt_kind): it carries
    # the notes itself; a local command, a bash line or a memory note never reaches the model, so they would be
    # marked included unseen
    text = owner_words.unwrap_paste(prompt or "").lstrip()
    if text.startswith(owner_words.KEEPALIVE_PREFIXES) or text.startswith(LOCAL_PREFIXES):
        return ""
    with store.quick_waits(BUSY):
        conn = store.connect(db)
        try:
            if store.manager_project(conn, session) is None:      # a worker or other session: nothing
                return ""
            text, ids = inbox.notes_insert(conn, session)
            if not ids:
                return ""
            marked = actions.perform(conn, "inbox.include", {"message_ids": ids, "by": "the owner's prompt (hook)"},
                                     actor=INBOX_ACTOR, via="runner")
            return text if marked else ""      # none left to mark: a keep-alive message took them first
        finally:
            conn.close()


def pace_notice(session, prompt):
    """D-417: the pace of the run this session's chat has become, once: the keep-alive's note is deleted before its
    text is returned (every DB wait is BUSY s, no retry), else ''. A "[keep-alive]" message takes its place: a start
    or a sprint's message brings its own pace, a save prompt is followed by a /clear. Past the window's end it is
    void (the next note drops it); a local command and the host check's prompt (owner_words.HOST_CHECK_PREFIX) leave
    it for the next prompt."""
    if not session:
        return ""
    db = db_path()
    if db is None:
        return ""
    path = json.dumps(["pace_notes", session])
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=BUSY)
    try:
        row = ro.execute(PACE_SQL, (path,)).fetchone()
    finally:
        ro.close()
    if row is None:
        return ""
    sys.path.insert(0, REPO)
    import actions
    import owner_words
    import store
    note = json.loads(row[0])
    text = owner_words.unwrap_paste(prompt or "").lstrip()
    if text.startswith(LOCAL_PREFIXES + (owner_words.HOST_CHECK_PREFIX,)) \
            or text.startswith("[keep-alive] AFClaude pace: ") \
            or datetime.fromisoformat(note["until"]) <= datetime.now(timezone.utc):
        return ""
    with store.quick_waits(BUSY):
        conn = store.connect(db)
        try:
            taken = actions.state_save(conn, "keepalive", {}, base={path: row[0]}, actor=INBOX_ACTOR, via="runner")["deleted"]
        finally:
            conn.close()
    return note["text"] if taken and not text.startswith("[keep-alive]") else ""


def is_agent_report(prompt):
    """D-441: is this prompt a subagent's report? Matched at its start, so a message that quotes one is not."""
    text = prompt or ""
    if HANDBACK.match(text):
        return True
    if not text.lstrip().startswith("<task-notification>"):
        return False
    return any(AGENT_SUMMARY.search(block) and POINTS_AT_HANDBACK not in block for block in NOTIFICATION.findall(text))


def when_text(ts, now):
    """'23.12. 22:52 (7 min ago)' for a stored UTC time (Berlin), 'never' for none."""
    if ts is None:
        return "never"
    at = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    minutes = max(0, int((now - at).total_seconds() // 60))
    if minutes < 60:
        age = f"{minutes} min"
    elif minutes < 48 * 60:
        age = f"{minutes // 60} h {minutes % 60} min"
    else:
        age = f"{minutes // (24 * 60)} days"
    return f"{at.astimezone(ZoneInfo('Europe/Berlin')):%d.%m. %H:%M} ({age} ago)"


def stages_text(rows):
    """'#45 Title, #46 Title; finishing: #42 Title' from PROGRESS_SQL's rows, 'none' without an open stage."""
    parts = []
    for status, head in (("in_progress", ""), ("finishing", "finishing: ")):
        named = [f"#{r['id']} " + (r["title"] if len(r["title"]) <= TITLE_MAX else r["title"][:TITLE_MAX - 1] + "\u2026")
                 for r in rows if r["status"] == status]
        if len(named) > STAGES_NAMED:
            named = named[:STAGES_NAMED] + [f"+{len(named) - STAGES_NAMED} more"]
        if named:
            parts.append(head + ", ".join(named))
    return "; ".join(parts) or "none"


def progress_notice(session, prompt):
    """D-441: for a subagent's report to a task-manager, the text that says to update the progress first, else ''.
    Read-only; every DB wait is BUSY s with no retry."""
    if not session or not is_agent_report(prompt):
        return ""
    db = db_path()
    if db is None:
        return ""
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=BUSY)
    try:
        ro.row_factory = sqlite3.Row
        rows = ro.execute(PROGRESS_SQL, (session,)).fetchall()
        if not rows:
            return ""
        sys.path.insert(0, REPO)
        import prompts
        import store
        now = datetime.now(timezone.utc)
        with store.quick_waits(BUSY):       # the owner's edit of the prompt is read from the same database
            return prompts.render_in(ro, "report_progress", None, {
                "last_progress": when_text(rows[0]["progress_ts"], now), "stages": stages_text(rows),
                "goals": when_text(rows[0]["goals_ts"], now)}).strip()
    finally:
        ro.close()


def pace_line(session, prompt):
    """D-698: the line of the pace watch waiting for this session (pace_watch.take), once. With a "[keep-alive]" message it is
    dropped: that one brings its own pace, or is the line itself; a local command and the host check's prompt leave it."""
    import owner_words
    import pace_watch
    text = owner_words.unwrap_paste(prompt or "").lstrip()
    if text.startswith(LOCAL_PREFIXES + (owner_words.HOST_CHECK_PREFIX,)):
        return ""
    line = pace_watch.take(session, db_path(), BUSY / 2)
    return "" if text.startswith("[keep-alive]") else line


def health_notice_text(session, prompt):
    """D-717: the health page's changes the task-manager was not told yet (health_notice.notice), with its next
    prompt; a local command and the host check's prompt leave them for the next one."""
    import owner_words
    text = owner_words.unwrap_paste(prompt or "").lstrip()
    if text.startswith(LOCAL_PREFIXES + (owner_words.HOST_CHECK_PREFIX,)):
        return ""
    import health_notice
    return health_notice.notice(session, db_path())


def busy(e):
    """A lock the hook did not wait out (D-331: a short note, the notice comes with a later call)."""
    text = str(e).lower()
    return "locked" in text or "busy" in text


def is_afclaude(cwd):
    if os.environ.get("CLAUDE_GUARD_DISABLE") == "1":
        return True
    cwd = os.path.realpath(cwd or "")
    return any(cwd == os.path.realpath(d) or cwd.startswith(os.path.realpath(d) + os.sep)
               for d in AFCLAUDE_DIRS)


def main():
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        data = {}
    if is_afclaude(data.get("cwd") or os.getcwd()):
        context = REMINDER
        try:
            progress = progress_notice(data.get("session_id"), data.get("prompt"))
        except Exception as e:      # noqa: BLE001 - shown, not swallowed (D-235); the prompt still goes through
            progress = PROGRESS_BUSY_NOTE if busy(e) else f"AFClaude: the progress reminder failed: {type(e).__name__}: {e}"
            print(progress, file=sys.stderr)
        if progress:
            context += "\n" + progress
        try:
            notice = run_notice(data.get("session_id"), data.get("prompt"))
        except Exception as e:      # noqa: BLE001 - shown, not swallowed (D-235, D-331); the prompt still goes through
            notice = BUSY_NOTE if busy(e) else f"AFClaude: the run-summary notice failed: {type(e).__name__}: {e}"
            print(notice, file=sys.stderr)
        if notice:
            context += "\n" + notice
        try:
            notes = inbox_notice(data.get("session_id"), data.get("prompt"))
        except Exception as e:      # noqa: BLE001 - shown, not swallowed (D-234, D-235, D-393); the prompt still goes through
            notes = INBOX_BUSY_NOTE if busy(e) else f"AFClaude: the noted inbox messages failed: {type(e).__name__}: {e}"
            print(notes, file=sys.stderr)
        if notes:
            context += "\n" + notes
        try:
            pace = pace_notice(data.get("session_id"), data.get("prompt"))
        except Exception as e:      # noqa: BLE001 - shown, not swallowed (D-235); the prompt still goes through
            pace = PACE_BUSY_NOTE if busy(e) else f"AFClaude: the run's pace could not be told: {type(e).__name__}: {e}"
            print(pace, file=sys.stderr)
        if pace:
            context += "\n" + pace
        try:
            line = pace_line(data.get("session_id"), data.get("prompt"))
        except Exception as e:      # noqa: BLE001 - shown, not swallowed (D-235); the prompt still goes through
            line = PACE_BUSY_NOTE if busy(e) else f"AFClaude: the pace line failed: {type(e).__name__}: {e}"
            print(line, file=sys.stderr)
        if line:
            context += "\n" + line
        try:
            health = health_notice_text(data.get("session_id"), data.get("prompt"))
        except Exception as e:      # noqa: BLE001 - shown, not swallowed (D-235); the prompt still goes through
            health = f"AFClaude: the health notice failed: {type(e).__name__}: {e}"
            print(health, file=sys.stderr)
        if health:
            context += "\n" + health
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": context}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
