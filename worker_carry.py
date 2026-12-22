"""Carry a finished subagent into the current session, on demand (D-340), so it can be continued after a /clear.

Claude Code looks a subagent up in <project>/<session id>/subagents/. A /clear gives the session a new id, and
only the agents the process still holds in memory are found there; for the others SendMessage says "No
transcript found". `tasks.py worker carry ID...` copies agent-<id>.meta.json and .jsonl into the current
session's folder (copies, never links: a resumed agent appends to the file). The layout is undocumented
(tested with Claude Code 2.1.353): if an update changes it, SendMessage keeps failing and a fresh worker takes over.

A copy's lines keep the old session's id: carried_line() is how the usage readers skip them, so no request is
counted twice.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import sys
from collections.abc import Mapping
from typing import Any, Optional

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EXIT_OK, EXIT_ERROR = 0, 2


class CarryError(Exception):
    pass


def projects_dir() -> str:
    """The transcripts root of the session that runs the command."""
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.environ.get("KEEPALIVE_PROJECTS_DIR") or os.path.join(config, "projects")


def carried_line(path: str, entry: Mapping[str, Any]) -> bool:
    """True for a line of the subagent transcript at `path` that was written under another session id than the
    folder's: a copy, counted in the session it came from."""
    parts = path.split(os.sep)
    if "subagents" not in parts[:-1]:
        return False                                        # a main transcript
    session = parts[len(parts) - 1 - parts[::-1].index("subagents") - 1]
    written = entry.get("sessionId")
    return bool(written) and written != session


def _log(folder: str, agent: str) -> str:
    return os.path.join(folder, "subagents", f"agent-{agent}.jsonl")


def _meta(log: str) -> str:
    return log[:-len(".jsonl")] + ".meta.json"


def _ended(transcript: bytes) -> bool:
    """True when the last message closes a run: a final answer, or the SubagentHandback report's result. Needed
    next to the meta's "finished", which stays true while a resumed agent runs again."""
    if not transcript.endswith(b"\n"):
        return False
    handbacks: set[str] = set()
    ended = False
    for line in transcript.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            return False
        if not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant"):
            continue
        message = entry.get("message") or {}
        content = message.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if entry["type"] == "assistant":
            handbacks.update(str(b.get("id")) for b in blocks
                             if b.get("type") == "tool_use" and b.get("name") == "SubagentHandback")
            ended = message.get("stop_reason") not in (None, "tool_use")
        else:
            ended = any(b.get("type") == "tool_result" and str(b.get("tool_use_id")) in handbacks for b in blocks)
    return ended


def _source(own: str, agent: str) -> Optional[str]:
    """The transcript to copy for `agent` into the session folder `own`; None when it is there already."""
    dst = _log(own, agent)
    if os.path.exists(dst) and os.path.exists(_meta(dst)):
        return None
    project = os.path.dirname(own)
    logs = [p for p in sorted(glob.glob(_log(os.path.join(glob.escape(project), "*"), agent))) if p != dst]
    if not logs:
        raise CarryError(f"unknown agent {agent}: no transcript in any session of {project}")
    data = {}
    for p in logs:
        with open(p, "rb") as fh:
            data[p] = fh.read()
    best = max(logs, key=lambda p: len(data[p]))
    # an agent carried before has its history in two folders, the later one starting with the earlier one.
    # Anything else is a history split across folders (Claude Code's own carry over /clear writes only the new turns)
    if any(not data[best].startswith(d) for d in data.values()):
        raise CarryError(f"agent {agent} is split across several session folders ({', '.join(logs)}): no single "
                         "file has its whole history; start a fresh worker")
    try:
        with open(_meta(best), encoding="utf-8") as fh:
            meta = json.load(fh)
    except FileNotFoundError:
        raise CarryError(f"agent {agent}: {_meta(best)} is missing (without it Claude Code resumes it as a "
                         "general-purpose agent)") from None
    except ValueError as e:
        raise CarryError(f"agent {agent}: {_meta(best)} is not JSON: {e}") from None
    if not isinstance(meta, dict) or meta.get("finished") is not True or not _ended(data[best]):
        raise CarryError(f"agent {agent} is still being written (or never finished): {best}")
    return best


def _put(src: str, dst: str) -> None:
    """Copy `src` to `dst` with its mode and times, all at once; an existing `dst` stays as it is."""
    if os.path.exists(dst):
        return
    tmp = f"{dst}.carry-{os.getpid()}"
    try:
        shutil.copy2(src, tmp)
        os.link(tmp, dst)                                   # fails on an existing dst: never an overwrite
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def carry(root: str, session_id: str, agents: list[str]) -> list[tuple[str, Optional[str]]]:
    """Copy each agent into `session_id`'s subagents/ folder, from the sessions of the same project under `root`.
    All are checked before any is copied. -> [(agent, source transcript, or None: it was there already)]."""
    for name in [session_id, *agents]:
        if not ID_RE.match(name):
            raise CarryError(f"not a session or agent id: {name!r}")
    mains = glob.glob(os.path.join(glob.escape(root), "*", f"{session_id}.jsonl"))
    if len(mains) != 1:
        raise CarryError(f"expected one transcript of session {session_id} under {root}, found {len(mains)}")
    own = mains[0][:-len(".jsonl")]
    plan = [(a, _source(own, a)) for a in agents]
    os.makedirs(os.path.join(own, "subagents"), mode=0o700, exist_ok=True)
    for agent, src in plan:
        if src is not None:
            _put(_meta(src), _meta(_log(own, agent)))       # the meta first: a transcript alone loses the type
            _put(src, _log(own, agent))
    return plan


def cli(args: Any) -> int:
    """`tasks.py worker carry ID...` (no database)."""
    session = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    try:
        if not session:
            raise CarryError("no session id: run it from the session's Bash tool, or pass --session")
        for agent, src in carry(projects_dir(), session, args.ids):
            print(f"{agent}: already in this session" if src is None else
                  f"{agent}: carried from session {os.path.basename(os.path.dirname(os.path.dirname(src)))[:8]}; "
                  "continue it with SendMessage to this id")
    except (CarryError, OSError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK
