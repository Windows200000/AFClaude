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
2. The runner's `prompt_watch` job (keepalive.prompt_watch_tick, once a minute per task-manager), for what no hook sees
   (the question about a new tool server at a session's start, a session started without the hook):
   `watch_pane` looks at the terminal of a quiet session in a run. A permission prompt or that question gets one Escape, only from
   the host kit's `tmux-refuse`, which checks the pane and the terminal's use itself right before the key; then the
   session is told to go on; a prompt still open after it gets no second Escape but a notice. Any other menu, or a kit that can't refuse yet: a notice after STUCK. `watch_open_calls` reads only the
   transcripts: a call without an answer for LONG_CALL becomes a notice too, also outside a run (a chat not yet a run, a
   hanging tool). Each notice comes once, with a push.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import time
from collections.abc import Iterable, Iterator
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
STUCK = timedelta(minutes=3)              # with a menu open in the terminal: a notice this soon
LOOK_AGAIN, QUIET, SETTLE = 20.0, 30.0, 35.0    # seconds: between two looks; no transcript write for; after the Escape
STILL_OPEN = 5.0                          # seconds after the Escape: a prompt still there didn't take it
GO_ON_WITHIN = 300.0                      # seconds to get the message that it goes on into the session
INTERRUPTED = "[Request interrupted by user"    # the transcript's note after an Escape into a prompt of the session's own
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
    first: str = ""    # with several open: the first one's tool, the likeliest to ask (they are asked in order)
    input: dict[str, Any] = {}    # ... and what it wanted


def open_call(entries: Iterable[Any], now: datetime, quiet: timedelta = LONG_CALL) -> Optional[OpenCall]:
    """The first call of a transcript without an answer, when nothing was said for `quiet`, else None. Other
    lines (a queued message, a notice only written to the transcript) are no sign of life; a prompt after the call
    means the session goes on (a call cut off by a restart never gets its answer)."""
    ka = _keepalive()
    calls: dict[str, dict[str, Any]] = {}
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
        calls.update({str(b.get("id")): b for b in blocks if b.get("type") == "tool_use"})
    waiting = [(i, str(b.get("name")), b.get("input")) for i, b in calls.items() if b.get("name") not in WAITS_FOR_SUBAGENT]
    if not waiting or last is None or now - last < quiet:
        return None
    i, tool, given = waiting[0]
    return OpenCall(i, tool if len(waiting) == 1 else "", last, tool, given if isinstance(given, dict) else {})


def _who(project: str, subagent: bool) -> str:
    import actions
    name = "one of your projects" if actions.notice_unreadable(project, "") else f"the project {project}"
    return f"A helper of the Claude session that runs {name}" if subagent else f"The Claude session that runs {name}"


def notice(call: OpenCall, project: str, subagent: bool) -> tuple[str, str]:
    """The owner's notice (D-345/D-347: plain words) -> (title, text)."""
    since = call.since.astimezone(_keepalive().BERLIN).strftime("%d.%m. %H:%M")
    who = _who(project, subagent)
    return ("Claude is standing still and probably waits for your answer in its terminal",
            f"{who} has not moved since {since}. It wanted to {WANTED.get(call.tool, 'use a tool')} and "
            "got no answer. Most likely a permission question is open in its terminal, and the work stands still until "
            "somebody answers it.\n\nOpen the session (in the terminal or in the Claude app) and answer the question. "
            "If you see no question there, the step itself hangs: stop it with the Escape key and tell Claude to go on.")


def refused_notice(call: Optional[OpenCall], project: str, subagent: bool, goes_on: bool) -> tuple[str, str]:
    """The owner's notice after an Escape; no call: the question about a new tool server at a session's start."""
    who = _who(project, subagent)
    if call is None:
        return ("AFClaude said no to a new tool server so that Claude could start",
                f"{who} stood still at its start: it asked whether it may use a tool server that the project's folder brings "
                "along. Nobody was there to answer, so AFClaude said no and the session went on without that server.\n\n"
                "If you want it, open a Claude session in the project's folder yourself and allow it there once.")
    since = call.since.astimezone(_keepalive().BERLIN).strftime("%d.%m. %H:%M")
    text = (f"{who} stood still on a permission question from {since} on. It wanted to {WANTED.get(call.tool, 'use a tool')}. "
            "Nobody was there to answer, so AFClaude said no")
    if goes_on:
        return ("Claude was stuck on a permission question, AFClaude said no and it goes on",
                f"{text} and the work goes on without that step.\n\nIf Claude should be able to do this in future, tell the "
                "task-manager: it can suggest a permanent permission.")
    return ("Claude stands still after a permission question",
            f"{text}, but could not tell the session to go on.\n\nOpen the session (in the terminal or in the Claude app) and "
            "tell it to go on without that step.")


def still_open_notice(project: str, subagent: bool) -> tuple[str, str]:
    """The Escape changed nothing: it is not typed again, only the owner can answer."""
    return ("Claude is standing still on a question that AFClaude could not answer",
            f"{_who(project, subagent)} stands still on a question in its terminal. Nobody was there to answer, so AFClaude tried "
            "to say no, but the question is still open. The work goes on only after somebody answers.\n\nOpen the session in "
            "the terminal and answer the question.")


def server_open_notice(project: str) -> tuple[str, str]:
    return ("Claude is standing still at its start and waits for your answer in its terminal",
            f"{_who(project, False)} asks whether it may use a new tool server that the project's folder brings along. The "
            "work starts only after somebody answers.\n\nOpen the session in the terminal and answer the question.")


def _tell(conn: sqlite3.Connection, session: str, title: str, text: str, source: str, line: str) -> bool:
    """A notice, once per source, with a push and a log line. -> posted now."""
    import actions
    ka = _keepalive()
    got = actions.perform(conn, "notice.post_once", {"title": title, "text": text, "source": source},
                          actor="runner:keepalive", via="runner")
    if got["posted"]:
        ka.alert(f"a session stood still on a question: {session[:8]}", line)
    return bool(got["posted"])


def _entries(files: list[str]) -> Iterator[Any]:
    """The entries of these transcripts, one file after the other."""
    ka = _keepalive()
    for f in files:
        try:
            yield from ka.iter_entries(f)
        except FileNotFoundError:                      # Claude Code's cleanup took it meanwhile
            continue


def _open_calls(conn: sqlite3.Connection, project: int, session: str, now: datetime,
                quiet: timedelta = LONG_CALL) -> list[tuple[OpenCall, bool]]:
    """The long open calls of the session and of its subagents whose run is still open (the SubagentStop hook closes
    a run; a stopped subagent's transcript can end with an open call for good) -> [(call, a subagent's)].

    At a /clear a running subagent goes on in a new file under the new session id, which holds only the turns from
    then on: the old file often ends in a call whose answer is in the new one. So an agent's files are read as one
    transcript, the oldest session's first (the chain's order; an mtime says nothing, a copy can change it)."""
    import store
    ka = _keepalive()
    path = ka.transcript_path(session)
    if not path:
        return []
    own = open_call(ka.iter_entries(path), now, quiet)
    found = [(own, False)] if own else []
    running = {r["agent_id"] for r in store.list_agent_runs(conn, project_id=project, open_only=True) if r["agent_id"]}
    agents: dict[str, list[str]] = {}
    for f in reversed(ka.chain_subagent_files(path, ka.session_chain(session))) if running else ():
        agent = os.path.basename(f)[len("agent-"):-len(".jsonl")]
        if agent in running:
            agents.setdefault(agent, []).append(f)
    for files in agents.values():
        call = open_call(_entries(files), now, quiet)
        if call:
            found.append((call, True))
    return found


def watch_open_calls(session: str, now: datetime, quiet: timedelta = LONG_CALL) -> int:
    """A notice for each call of a task-manager open for `quiet`, once per call. It doesn't ask
    whether a run is on: a chat the owner left before it counted as a run stands still just the same. A failure
    raises (prompt_watch_tick: fail_stop). -> how many notices were posted now."""
    import store
    ka = _keepalive()
    conn = store.connect()
    try:
        project = store.session_project(conn, session)
        if project is None:
            return 0
        posted = 0
        for call, subagent in _open_calls(conn, project["id"], session, now, quiet):
            title, text = notice(call, project["name"], subagent)
            posted += _tell(conn, session, title, text, SOURCE + call.id,
                            f"a {call.tool or 'tool'} call{' of a subagent' if subagent else ''} is open since "
                            f"{ka.berlin(call.since)}; nothing was typed (D-423)")
        return posted
    finally:
        conn.close()


# ---------------------------------------------------------------- the terminal

def _pane(name: str) -> Optional[str]:
    """The pane of the tmux session `name` with its colours; None: it doesn't run. A failed call raises."""
    import host
    run: Any = host.run_on_host                        # not typed
    r = run(["tmux", "capture-pane", "-e", "-p", "-t", f"={name}:"], timeout=30)
    if r.returncode == 0:
        return str(r.stdout)
    if not _keepalive().tmux_has(name):
        return None
    raise RuntimeError(f"tmux capture-pane {name} failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")


def _shown(pane: Optional[str]) -> list[str]:
    """The pane's last lines as plain text: the same twice = nobody is choosing and nothing moves."""
    return [ln.strip() for ln in _keepalive()._plain(pane or "").split("\n") if ln.strip()][-15:]


def _refuse(name: str) -> Optional[str]:
    """The kit's `tmux-refuse`: what it refused, or None when it left the pane alone (in use, or no prompt there any
    more). host.HostKitError: the installed kit can't do it yet."""
    import host
    run: Any = host.run_on_host                        # not typed
    r = run(["tmux-refuse", name], timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"tmux-refuse {name} failed rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
    refused = json.loads(r.stdout)["refused"]
    return str(refused) if refused else None


def _go_on(session: str) -> str:
    """After the Escape: tell the session to go on, unless it does so by itself (a subagent's prompt doesn't stop the
    session's own turn). send_to_idle's checks decide when nobody else types. -> "" or why it could not be told."""
    ka = _keepalive()
    end = time.monotonic() + GO_ON_WITHIN

    def send(plan: str, check: Any) -> None:
        if plan != "send-keys":
            raise RuntimeError(f"the session is not live in its terminal any more (plan {plan})")
        cwd = ka.launch_cwd(None, session, ka.transcript_path(session))
        text = ka.session_message("prompt_refused", repo=cwd or None, hooked=ka.rules_hooked(cwd))
        check(again=True)
        rc, _, err = ka.fire(session, cwd, text, "send-keys", driver="auto", prompt="prompt_refused")
        if rc != 0:
            raise RuntimeError(f"the message was not typed: rc={rc} {str(err).strip()[:200]}")

    while True:
        time.sleep(SETTLE)
        last = ka.last_turn_message(ka.transcript_path(session))
        if not last or last.get("type") != "user" or not ka.message_text(last).lstrip().startswith(INTERRUPTED):
            return ""
        why, _ = ka.send_to_idle(session, ka._now(), send)
        if why is None:
            return ""
        if time.monotonic() >= end:
            return str(why)


def watch_pane(session: str, now: datetime) -> str:
    """The look at a task-manager's terminal (net 2 of the head comment), only while nobody is there to answer
    (`unattended`) or the session has no transcript yet (it was just started and got no message). A failure raises, after the owner's
    notice when the session is left standing. -> what was done, "" when there was nothing to do."""
    import host
    import permission_log
    import store
    ka = _keepalive()
    path = ka.transcript_path(session)
    if path and (now.timestamp() - ka.file_mtime(path) < QUIET or not unattended(session, now)):
        return ""
    try:
        name = ka.tmux_name(session)
    except ka.NoTmuxName:
        return ""
    pane = _pane(name)
    kind = refusable_dialog(ka._plain(pane or ""))
    if pane is None or (kind is None and ka.pane_input(pane)[0] != "dialog"):
        return ""
    time.sleep(LOOK_AGAIN)
    if _shown(_pane(name)) != _shown(pane):
        return ""
    conn = store.connect()
    try:
        project = store.session_project(conn, session)
        calls = _open_calls(conn, project["id"], session, now, timedelta(0)) if project else []
        if project is None or (kind is None and not calls):     # a menu the session doesn't wait for (/model left open)
            return ""
        # without a call to name it by: one notice a day for each kind of prompt
        call, subagent = calls[0] if kind == "permission" and calls else (OpenCall(f"{session}:{kind}:{now:%Y%m%d}", "", now), False)
        stuck = f"{SOURCE}{call.id}:still-open"
        if kind and store.notice_by_source(conn, stuck):          # it didn't take the Escape before, the owner knows
            return ""
        refused = None
        if kind:
            try:
                refused = _refuse(name)
            except host.HostKitError as e:
                ka.log(f"{session[:8]}: a {kind} prompt is open and can't be refused from here: {e}")
                if kind == "server":
                    _tell(conn, session, *server_open_notice(project["name"]), f"{SOURCE}{session}:server",
                          "the question about a new tool server is open and the host kit can't refuse it yet; nothing was typed")
                    return "the question about a new tool server is open, the owner got a notice"
                kind = None
            if kind and refused is None:
                return ""
        if refused is None:
            return "a menu is open, the owner got a notice" if watch_open_calls(session, now, STUCK) else ""
        time.sleep(STILL_OPEN)
        if _shown(_pane(name)) == _shown(pane):
            _tell(conn, session, *still_open_notice(project["name"], subagent), stuck,
                  f"a {refused} prompt is still open after the Escape (D-424); nothing more is typed")
            return f"a {refused} prompt is still open after the Escape, the owner got a notice"
        given = {"tool_name": call.first or call.tool or "?", "tool_input": call.input} if refused == "permission" \
            else {"tool_name": "a new tool server of the project's folder", "tool_input": {}}
        why = "the message was not sent"
        try:
            permission_log.record({**given, "session_id": session, "cwd": ka.launch_cwd(None, session, path)}, now)
            why = _go_on(session) if refused == "permission" else ""
        finally:                                                  # also when it failed: the owner hears of it
            title, text = refused_notice(call if refused == "permission" else None, project["name"], subagent, not why)
            _tell(conn, session, title, text, f"{SOURCE}{call.id}:refused",      # also after one that it stands still
                  f"a {refused} prompt was refused with Escape (D-424); " + (why or "the session goes on"))
        return f"refused a {refused} prompt" + (f"; not told to go on: {why}" if why else "")
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
