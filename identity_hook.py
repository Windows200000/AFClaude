#!/usr/bin/env python3
"""The identity hooks (phase 5a A2, docs/phase5a_plan.md §3.3): stamp who calls, so identity.py can tell a
subagent from its parent and a /clear'd session from the id the MCP server started with.

    identity_hook.py mcp     PreToolUse, matcher mcp__afclaude__.*: the call's arguments plus
                             `_afc: {session, agent, agent_type}` (agent / agent_type only inside a subagent)
    identity_hook.py bash    PreToolUse, matcher Bash: inside a subagent, a command that runs one of our CLIs
                             gets `export AFCLAUDE_AGENT_ID=<id>; ` in front (the one-command prefix form
                             would not reach the second command of `cd x && python3 tasks.py ...`), only in
                             permission mode auto or bypassPermissions: a rewritten command no longer matches
                             a prefix allow rule (`Bash(python3 tasks.py:*)`), so in default / dontAsk mode it
                             would be refused or ask; there a subagent counts as its parent, except for decision
                             writes and proposal reviews (D-619)

    identity_hook.py brief   PreToolUse, matcher Agent|Write: as below, for a worker's brief

A brief or a merge that names decisions (named_decisions; not one only quoted, nor a commit), by the main thread: the call gets the reminder for the
decision categories this session has not loaded (D-705, start_list.py) as additionalContext, once per category; it
decides nothing. Only such a call reads the database.

Otherwise stdlib only and no database: a bare python3 start is ~14 ms, the whole hook ~24 ms (the plan's latency target
is 50 ms). It returns updatedInput and no permissionDecision, so the permission rules keep applying. It fails
open: an error is one line on stderr and exit code 1 (a non-blocking hook error), the tool call goes on
unstamped, and the MCP server logs that once (mcp_server.UNSTAMPED_NOTE). A model-supplied `_afc` is never
passed on: every path that stamps nothing still removes it from the call's arguments (updatedInput).
"""
from __future__ import annotations

import json
import re
import sys

STAMP_KEY = "_afc"                       # identity.STAMP_KEY (not imported: no store/actions import here)
ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CLI_RE = re.compile(r"\b(tasks|keepalive|usage_report|limit_ratio|runner|project_docs|decisions|prompts|backup|"
                    r"telemetry|compact_timing|deploy|export_quickview|questions|setup|runner_state|change_manifest)\.py\b"
                    r"|(?:^|[;&|(/\s])afclaude\s+(?:tasks|machine|keepalive|usage-report|prompts|runner|hook)\b")
NAMED_RE = re.compile(r"\bD-\d{3,}\b")
MERGE_RE = re.compile(r"[\s({]*(?:\w+=\S*\s+)*git(?:\s+-[Cc]\s+\S+|\s+--\S+)*\s+merge(?=\s|$)")
BRIEF_RE = re.compile(r"(?:^|/)briefs/[^/]+$")                        # a path in a folder `briefs`
TARGET_RE = re.compile(r"(?:>\s*|\btee\s+(?:-a\s+)?)[\"']?([^\s\"'<>;&|]+)")     # the file a command writes
HEREDOC_RE = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)
REWRITE_MODES = ("auto", "bypassPermissions")   # payload["permission_mode"] values where the Bash rewrite is safe
# A subagent's decision writes and proposal reviews get the id in every mode (D-619): without it a task-manager's
# worker would record what counts at once. There the rewritten command may be asked about (or refused), which is
# the lesser harm; an owner's own session stays the owner with the id (D-336).
DECIDES_RE = re.compile(r"(\btasks\.py|(?:^|[;&|(/\s])afclaude\s+tasks)\b[^;&|\n]*?\s(review|decision\s+"
                        r"(add|edit|expire|delete|confirm|resolve|judge|ask|covered|link|topics|keywords|move))\b")


def _updated(new_input: dict) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": new_input}}


def mcp_output(payload: dict) -> dict | None:
    """The stamped input of an afclaude MCP call. Without a usable stamp the call still goes on with any
    `_afc` the model wrote removed (None only when there is none to remove)."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    clean = {k: v for k, v in tool_input.items() if k != STAMP_KEY}
    unstamped = _updated(clean) if STAMP_KEY in tool_input else None
    sid = payload.get("session_id")
    if not isinstance(sid, str) or not ID_RE.match(sid):
        return unstamped
    stamp = {"session": sid}
    agent, agent_type = payload.get("agent_id"), payload.get("agent_type")
    if isinstance(agent, str) and agent:
        if not ID_RE.match(agent):
            return unstamped             # never put an odd id into the stamp: the call goes unstamped
        stamp["agent"] = agent
    if isinstance(agent_type, str) and agent_type:
        stamp["agent_type"] = agent_type[:64]
    return _updated(dict(clean, **{STAMP_KEY: stamp}))


def _commands(cmd: str) -> list[tuple[str, str]]:
    """The simple commands of a Bash line (split outside quotes), each as (the command, the same with its heredocs'
    bodies)."""
    bodies: list[str] = []

    def cut(m: re.Match) -> str:
        bodies.append(m.group(4))
        return f"<<{m.group(2)}\0{len(bodies) - 1}\0{m.group(3)}"
    out, start, quote, i = [], 0, "", 0
    cmd = HEREDOC_RE.sub(cut, cmd)
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and quote != "'":
            i += 1
        elif quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c in ";&|\n":
            out.append(cmd[start:i])
            start = i + 1
        i += 1
    return [(re.sub("\0\\d+\0", "", x), re.sub("\0(\\d+)\0", lambda m: f"\n{bodies[int(m.group(1))]}\n", x))
            for x in out + [cmd[start:]]]


def _unquoted(text: str) -> str:
    """Without what it quotes: lines starting with `>` and "..." within a line."""
    return re.sub(r'"[^"\n]*"', '""', re.sub(r"(?m)^\s*>.*$", "", text))


def named_decisions(payload: dict) -> str | None:
    """The text of a main-thread call that hands work on or takes it in and names decisions: an Agent prompt, a
    brief written (a file in a folder `briefs`, by Write or a heredoc), a git merge with its message. A number that
    is only quoted there doesn't count. None for every other call."""
    tool_input = payload.get("tool_input")
    if payload.get("agent_id") or not isinstance(tool_input, dict):
        return None
    name = payload.get("tool_name")
    words: object = None
    if name == "Agent":
        words = tool_input.get("prompt")
    elif name == "Write" and BRIEF_RE.search(str(tool_input.get("file_path"))):
        words = tool_input.get("content")
    elif name == "Bash" and isinstance(tool_input.get("command"), str) and NAMED_RE.search(tool_input["command"]):
        found = []
        for cmd, full in _commands(tool_input["command"]):
            if MERGE_RE.match(cmd):
                found.append(full)                   # the message is quoted for the shell only
            elif any(BRIEF_RE.search(p) for p in TARGET_RE.findall(cmd)):
                found.append(_unquoted(full[len(cmd):] if full.startswith(cmd) else full))
        return "\n".join(found) if NAMED_RE.search("\n".join(found)) else None
    words = _unquoted(words) if isinstance(words, str) else ""
    return words if NAMED_RE.search(words) else None


def _category_note(session: str, words: str) -> str | None:
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import start_list
    import store
    conn = store.connect()
    try:
        return start_list.note_for_text(conn, session, None, words)
    finally:
        conn.close()


def brief_output(payload: dict) -> dict | None:
    """The categories the named decisions are in and this session has not loaded, as context for the model."""
    words, sid = named_decisions(payload), payload.get("session_id")
    if words is None or not isinstance(sid, str) or not ID_RE.match(sid):
        return None
    note = _category_note(sid, words)
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}} if note else None


def bash_output(payload: dict) -> dict | None:
    """The command with the agent id exported, only inside a subagent, only for our CLIs and only in a
    permission mode where the rewritten command is still allowed (REWRITE_MODES; decision writes in any)."""
    agent = payload.get("agent_id")
    if not agent:
        return brief_output(payload)
    tool_input = payload.get("tool_input")
    if not isinstance(agent, str) or not ID_RE.match(agent) or not isinstance(tool_input, dict):
        return None
    cmd = tool_input.get("command")
    if not isinstance(cmd, str) or not CLI_RE.search(cmd):
        return None
    if payload.get("permission_mode") not in REWRITE_MODES and not DECIDES_RE.search(cmd):
        return None
    return _updated(dict(tool_input, command=f"export AFCLAUDE_AGENT_ID={agent}; {cmd}"))


def main(argv: list[str]) -> int:
    try:
        which = argv[1] if len(argv) > 1 else ""
        fn = {"mcp": mcp_output, "bash": bash_output, "brief": brief_output}.get(which)
        if fn is None:
            raise ValueError(f"usage: identity_hook.py mcp|bash|brief (got {which!r})")
        payload = json.load(sys.stdin)
        out = fn(payload if isinstance(payload, dict) else {})
        if out is not None:
            json.dump(out, sys.stdout)
        return 0
    except Exception as e:               # noqa: BLE001 - fail open: reported, never blocks the tool call
        print(f"identity_hook: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
