#!/usr/bin/env python3
"""No AFClaude run stands still on a permission prompt (D-423, D-424; mypy --strict).

A permission prompt freezes a session until someone answers it at the terminal: on 23.12. one unanswered
question about opening a file outside the project held a run for seven hours. Two nets:

1. The PermissionRequest hook (this repo's .claude/settings.json; in every project the `--settings` of ka_resume.sh, which
   starts all sessions AFClaude drives): Claude Code calls it right
   when a prompt is about to be shown, for the session's own calls and its subagents' (their payload names the
   parent session). While nobody is there (`unattended`: a run is going on, fired or started in chat alike,
   D-417, or AFClaude itself typed the message being worked on) it answers "deny" with a message that says what to
   do instead. Otherwise it answers nothing and the owner gets the normal prompt. It never allows
   anything. A check that fails denies too, says so in the message and raises an alert (D-235); a hook that can't start,
   crashes or times out is denied by Claude Code itself (`"onFailure": "block"` in the settings). A question to the owner
   and a plan's approval come through the same hook; the Elicitation hook does the same for a tool server's form.
   Every refusal is logged afterwards (permission_log.py, D-425).
2. `watch_open_calls`, part of the keep-alive's `watch` job (once a minute): a call of the task-manager or one of
   its running subagents with no answer for LONG_CALL becomes a notice on the dashboard, once per call. It covers
   what the hook can't: a chat not yet a run, a prompt no hook sees, a hanging tool. Nothing is typed.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple, Optional

ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

MESSAGE = ("AFClaude refused this call: it would have opened a permission prompt, and nobody is at the keyboard to answer "
           "it (a run is going on), so the session would have stood still. Do it another way that needs no permission, "
           "without getting around the rule behind the prompt. If there is none, leave this step, log it as a "
           "question for the owner (a subagent: in its report) and go on with the rest.")
FAILED = ("AFClaude refused this call: it would have opened a permission prompt, and the check whether anybody is there to "
          "answer it failed ({error}). An alert was raised. Go on without this step and tell the owner about the failure.")

# A foreground command ends after 10 minutes at the latest (Claude Code's own cap) and background commands and
# subagents answer at once, so no ordinary call is open this long: over all transcripts of this project up to 23.12.
# the longest answered call of a session took 10-12 min, apart from the one that hung on a prompt.
LONG_CALL = timedelta(minutes=15)
WAITS_FOR_SUBAGENT = ("Agent", "Task")    # open as long as a foreground subagent works; its own calls are looked at
SOURCE = "open-call:"
WANTED = {"Bash": "run a command", "Read": "open a file", "Write": "write a file", "Edit": "change a file",
          "NotebookEdit": "change a file", "AskUserQuestion": "ask you something", "": "do several things at once"}


def _keepalive() -> Any:
    """keepalive.py, imported at its first use (it imports this module) and not typed."""
    import keepalive
    return keepalive


# ---------------------------------------------------------------- 1. the hook

def unattended(session: str, now: datetime) -> bool:
    """Nobody answers a prompt of this session: it is in a run (keepalive.run_active), or the turn it works
    on was started by a message AFClaude typed (a start whose run is recorded only after the first reply, a
    hand-off's save prompt). Reads only; a state or database that can't be read raises."""
    import runner_state
    ka = _keepalive()
    st = ka.load_state()
    failed = runner_state.load_failed("keepalive")     # the load itself never raises: an empty state is no "no run"
    if failed:
        raise RuntimeError(f"the run state can't be read: {failed}")
    if ka.run_active(session, now, st) is not None:
        return True
    path = ka.transcript_path(session)
    if not path:
        return False
    import run_metrics
    main_work: Any = run_metrics.main_work             # not typed
    turns = main_work(ka.iter_entries(path), now, now)["turns"]
    return bool(turns) and turns[-1][1] == "keepalive"


def deny(message: str, event: object = "PermissionRequest") -> dict[str, Any]:
    if event == "Elicitation":                         # a form has no place for a message: the tool server gets the "no"
        return {"hookSpecificOutput": {"hookEventName": "Elicitation", "action": "decline"}}
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                   "decision": {"behavior": "deny", "message": message}}}


def answer(payload: object, now: datetime) -> Optional[dict[str, Any]]:
    """The hook's output for one payload: a denial, or None (the normal prompt)."""
    got = payload if isinstance(payload, dict) else {}
    sid = got.get("session_id")
    if not isinstance(sid, str) or not ID_RE.match(sid):
        raise ValueError("the hook payload names no session")
    return deny(MESSAGE, got.get("hook_event_name")) if unattended(sid, now) else None


def main() -> int:
    """The answer goes out first; the alert and the log line come after it, so a failure of theirs can't turn a denial
    into a prompt (the exit code stays 0; one that hangs runs into the hook's timeout, which denies too)."""
    out: Optional[dict[str, Any]]
    payload: Any = None
    error = ""
    now = datetime.now(timezone.utc)
    with contextlib.redirect_stdout(sys.stderr):       # keepalive's log lines must not end up in the answer
        try:
            payload = json.load(sys.stdin)
            out = answer(payload, now)
        except Exception as e:  # noqa: BLE001 - shown to Claude and alerted; a prompt could freeze a run
            error = f"{type(e).__name__}: {e}"[:300]
            print(f"permission_prompt: {error}", file=sys.stderr)
            out = deny(FAILED.format(error=error), payload.get("hook_event_name") if isinstance(payload, dict) else None)
    if out is None:
        return 0
    json.dump(out, sys.stdout)
    sys.stdout.flush()
    with contextlib.redirect_stdout(sys.stderr):
        if error:
            _alert("the check for permission prompts failed", error)
        try:
            import permission_log
            permission_log.record(payload if isinstance(payload, dict) else {}, now, check_failed=bool(error))
        except Exception as e:  # noqa: BLE001 - the denial stands; the owner is told the log has a gap
            _alert("a refused permission prompt could not be logged", f"{type(e).__name__}: {e}"[:300])
    return 0


def _alert(subject: str, body: str) -> None:
    try:
        _keepalive().alert(subject, body)
    except Exception as e:  # noqa: BLE001 - the denial is out already, nothing may undo it
        print(f"permission_prompt: no alert ({subject}): {type(e).__name__}: {e}", file=sys.stderr)


# ---------------------------------------------------------------- 2. the watch

def refusable_dialog(text: str) -> Optional[str]:
    """What a pane capture (plain text) shows, as far as Escape is a plain "no" to it: "permission" (Claude Code's
    permission prompt), "server" (the question about a new tool server at a session's start), else None. The dialog's
    footer must be the pane's last line: with the input box there the chat may quote anything. Kept identical in
    docker/host-kit/host_exec.py (that file runs alone; test_permission_prompt.py compares the bodies)."""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()][-40:]
    if not lines or not re.search(r"\besc to (cancel|reject)\b", lines[-1], re.I):
        return None
    yes = [i for i, ln in enumerate(lines) if re.match(r"(❯ *)?1\. Yes\b", ln)]
    if yes and any(re.match(r"(❯ *)?[2-5]\. No\b", ln) for ln in lines[yes[-1]:]) \
            and any(re.search(r"\bDo you want to\b", ln) for ln in lines[max(0, yes[-1] - 3):yes[-1]]):
        return "permission"
    if re.search(r"\benter to confirm\b", lines[-1], re.I) and any(re.search(r"\bNew MCP servers? found\b", ln) for ln in lines):
        return "server"
    return None



class OpenCall(NamedTuple):
    id: str            # the tool_use id
    tool: str          # "" with several open: which of them asks isn't in the transcript
    since: datetime    # the transcript's last message: the call, or the answer of one that ran next to it


def open_call(entries: Iterable[Any], now: datetime) -> Optional[OpenCall]:
    """The first call of a transcript without an answer, when nothing was said for LONG_CALL, else None. Other
    lines (a queued message, a notice only written to the transcript) are no sign of life; a prompt after the call
    means the session goes on (a call cut off by a restart never gets its answer)."""
    ka = _keepalive()
    calls: dict[str, str] = {}
    last: Optional[datetime] = None
    for e in entries:
        if not isinstance(e, dict) or e.get("type") not in ("user", "assistant") or ka.transcript_only(e):
            continue
        at = ka.parse_ts(e.get("timestamp"))
        if at is None:
            continue
        last = at
        content = (e.get("message") or {}).get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        answered = [b.get("tool_use_id") for b in blocks if b.get("type") == "tool_result"]
        if e["type"] == "user" and not answered:
            calls.clear()
        for i in answered:
            calls.pop(str(i), None)
        calls.update({str(b.get("id")): str(b.get("name")) for b in blocks if b.get("type") == "tool_use"})
    waiting = [(i, tool) for i, tool in calls.items() if tool not in WAITS_FOR_SUBAGENT]
    if not waiting or last is None or now - last < LONG_CALL:
        return None
    return OpenCall(waiting[0][0], waiting[0][1] if len(waiting) == 1 else "", last)


def notice(call: OpenCall, project: str, subagent: bool) -> tuple[str, str]:
    """The owner's notice (D-345/D-347: plain words) -> (title, text)."""
    import actions
    name = "one of your projects" if actions.notice_unreadable(project, "") else f"the project {project}"
    since = call.since.astimezone(_keepalive().BERLIN).strftime("%d.%m. %H:%M")
    who = f"A helper of the Claude session that runs {name}" if subagent else f"The Claude session that runs {name}"
    return ("Claude is standing still and probably waits for your answer in its terminal",
            f"{who} has not moved since {since}. It wanted to {WANTED.get(call.tool, 'use a tool')} and "
            "got no answer. Most likely a permission question is open in its terminal, and the work stands still until "
            "somebody answers it.\n\nOpen the session (in the terminal or in the Claude app) and answer the question. "
            "If you see no question there, the step itself hangs: stop it with the Escape key and tell Claude to go on.")


def _open_calls(conn: sqlite3.Connection, project: int, session: str, now: datetime) -> list[tuple[OpenCall, bool]]:
    """The long open calls of the session and of its subagents whose run is still open (the SubagentStop hook closes
    a run; a stopped subagent's transcript can end with an open call for good) -> [(call, a subagent's)]."""
    import store
    ka = _keepalive()
    path = ka.transcript_path(session)
    if not path:
        return []
    own = open_call(ka.iter_entries(path), now)
    found = [(own, False)] if own else []
    running = {r["agent_id"] for r in store.list_agent_runs(conn, project_id=project, open_only=True) if r["agent_id"]}
    for f in ka.chain_subagent_files(path, ka.session_chain(session)) if running else ():
        if os.path.basename(f)[len("agent-"):-len(".jsonl")] not in running:
            continue
        try:
            call = open_call(ka.iter_entries(f), now)
        except FileNotFoundError:                      # Claude Code's cleanup took it meanwhile
            continue
        if call:
            found.append((call, True))
    return found


def watch_open_calls(session: str, now: datetime) -> int:
    """The keep-alive's look at a task-manager's open calls: a notice for each long one, once per call. It doesn't ask
    whether a run is on: a chat the owner left before it counted as a run stands still just the same. A failure
    raises (watch_tick: fail_stop). -> how many notices were posted now."""
    import actions
    import store
    ka = _keepalive()
    conn = store.connect()
    try:
        project = store.session_project(conn, session)
        if project is None:
            return 0
        posted = 0
        for call, subagent in _open_calls(conn, project["id"], session, now):
            title, text = notice(call, project["name"], subagent)
            got = actions.perform(conn, "notice.post_once", {"title": title, "text": text, "source": SOURCE + call.id},
                                  actor="runner:keepalive", via="runner")
            if got["posted"]:
                posted += 1
                ka.log(f"{session[:8]}: a {call.tool or 'tool'} call{' of a subagent' if subagent else ''} is open since "
                              f"{ka.berlin(call.since)}, the owner got a notice (D-423)")
        return posted
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
