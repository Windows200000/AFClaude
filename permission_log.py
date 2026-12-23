#!/usr/bin/env python3
"""The log of refused permission prompts (D-425; mypy --strict), so each gets a permanent way to do it without a prompt.

permission_prompt.py (the hook) refuses a prompt nobody could answer and then calls `record`: one JSON line appended to
QUEUE in the data folder. A host process may not write the database (its writer can be the container), and the hook must
stay quick. The runner's job `refusals_import` (every 10 minutes, `import_queue`) takes the lines into the table
permission_refusals, one row per refused call, grouped by cause (refusal_causes: open | solved, with a note; a solved
cause that is refused again opens again), and adds what the session did instead (`followed`). `tasks.py refusals` lists
them, the start of a run names the open ones to the project's task-manager (`open_insert`), the dashboard shows them.

What is stored is what the call wanted (command, path, address, question), never file contents or an MCP tool's values,
with secrets taken out (`redact`) before the line is written.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sqlite3
import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, Optional
from urllib.parse import urlsplit

import datadir

QUEUE = "refused_prompts.jsonl"
QUEUE_MAX = 1_000_000                       # bytes; an imported file above it is moved to QUEUE.1
WANTED_MAX, CAUSE_MAX = 400, 120
GONE = "[removed]"
UNREADABLE = "unreadable log line"
FOLLOW_AFTER = timedelta(minutes=2)         # the session needs a moment for its next step
FOLLOW_GIVE_UP = timedelta(hours=6)
REFUSED = "AFClaude refused this call"      # how the hook's messages begin (permission_prompt.py)

FILE_TOOLS = {"Read": "open a file", "Write": "write a file", "Edit": "change a file", "NotebookEdit": "change a file"}
SEARCH_TOOLS = {"Grep": "search in files", "Glob": "look for files"}
QUESTION_TOOLS = {"AskUserQuestion": "ask you a question", "ExitPlanMode": "have a plan approved"}
WRAPPERS = {"sudo", "env", "nohup", "time", "command", "exec", "nice"}
SUBCOMMANDS = {"git", "docker", "npm", "npx", "pip", "pip3", "gh", "systemctl", "apt", "dnf", "yum", "cargo", "go", "claude",
               "tmux", "crontab", "kubectl"}

_NAME = r"[\w.-]{0,60}(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|key|credentials?|auth(?:orization)?|cookie)[\w-]{0,60}"
# the {0,60}: a long line without a match stays quick (the hook has 30 s)
_QUOTED = r"\\+\"[^\"]*\"|\"(?:\\.|[^\"\\])*\"|'[^']*'"       # also \"...\" inside a quoted JSON text
SECRETS: tuple[tuple["re.Pattern[str]", str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S), GONE),
    (re.compile(r"(?i)\b((?:proxy-)?authorization|cookie|set-cookie|x-[\w-]*(?:key|token|auth)[\w-]*)(\s*:\s*)[^\"'\n]+"),
     r"\1\2" + GONE),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}"), r"\1 " + GONE),
    (re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/@\"']+@", re.I), r"\1" + GONE + "@"),
    (re.compile(r"(?i)(--?" + _NAME + r"(?:\s+|=))(" + _QUOTED + r"|[^\s\"'-][^\s\"']*)"), r"\1" + GONE),
    (re.compile(r"(?i)(\b" + _NAME + r"(?:\\*[\"'])?\s*[=:]\s*)(" + _QUOTED + r"|[^\s\"',;&|)}]+)"), r"\1" + GONE),
    (re.compile(r"((?:^|\s)(?:-u|--user)[ =]?[\"']?[^\s:\"']+:)[^\s\"']+"), r"\1" + GONE),
    (re.compile(r"(\b(?:sshpass\s+-p|redis-cli\b[^|;&\n]*?\s-a|openssl\b[^|;&\n]*?\s-k)\s*)(" + _QUOTED + r"|[^\s\"']+)"), r"\1" + GONE),
    (re.compile(r"(?i)(\bhooks\.slack\.com/services/|\bdiscord(?:app)?\.com/api/webhooks/|\bapi\.telegram\.org/bot)[^\s\"']+"),
     r"\1" + GONE),                                                                  # the address is the key
    (re.compile(r"((?:^|\s)-p)(?=[^\s\d/=-])[^\s:]{4,}(?=\s|$)"), r"\1" + GONE),       # mysql -pPASSWORD
    (re.compile(r"\b(?:gh[pousr]_\w{16,}|github_pat_\w{16,}|glpat-[\w-]{16,}|sk-[\w-]{16,}|xox[abprs]-[\w-]{10,}"
                r"|(?:AKIA|ASIA)[0-9A-Z]{16}|AIza[\w-]{30,}|eyJ[\w-]{10,}\.[\w-]+(?:\.[\w-]*)?)"), GONE),
    (re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{32,}(?![A-Za-z0-9])"), GONE),
)


LONG_RE = re.compile(r"[A-Za-z0-9+/_-]{40,}={0,2}")


# ---------------------------------------------------------------- what a call wanted

def _long(m: "re.Match[str]") -> str:
    """A long run of mixed letters and digits is a key, unless its slashes make it a path."""
    t = m.group(0)
    mixed = any(c.isdigit() for c in t) and any(c.isupper() for c in t) and any(c.islower() for c in t)
    return GONE if mixed and not t.startswith("/") and t.count("/") < 3 else t


def redact(text: str) -> str:
    """`text` without what looks like a password, key or token (better one too many than one kept)."""
    for rx, by in SECRETS:
        text = rx.sub(by, text)
    return LONG_RE.sub(_long, text)


def _short(text: str, limit: int) -> str:
    text = " ".join(redact(text[:20_000]).split())     # redacted before it is cut: half a key matches nothing
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _str(tool_input: Mapping[str, Any], *names: str) -> str:
    return next((v for v in (tool_input.get(n) for n in names) if isinstance(v, str) and v), "")


def _address(url: str) -> str:
    """The address without user, query and fragment (they can carry a key)."""
    try:
        u = urlsplit(url)
        return f"{u.scheme}://{u.hostname or ''}{u.path}"
    except ValueError:
        return "an unreadable address"


def wanted(tool: str, tool_input: Mapping[str, Any]) -> str:
    if tool == "Bash":
        text = _str(tool_input, "command")
    elif tool in FILE_TOOLS:
        text = _str(tool_input, "file_path", "notebook_path")
    elif tool in SEARCH_TOOLS:
        text = " in ".join(v for v in (_str(tool_input, "pattern"), _str(tool_input, "path")) if v)
    elif tool == "WebFetch":
        text = _address(_str(tool_input, "url"))
    elif tool == "WebSearch":
        text = _str(tool_input, "query")
    elif tool == "AskUserQuestion":
        qs = tool_input.get("questions")
        text = " / ".join(str(q.get("question") or "") for q in qs if isinstance(q, dict)) if isinstance(qs, list) else ""
    elif tool == "ExitPlanMode":
        text = "a plan"                                # the plan itself is in the transcript
    elif tool == "Elicitation":
        text = _str(tool_input, "message")
    else:                                              # an MCP tool: its values can be anything
        text = "with " + ", ".join(sorted(str(k) for k in tool_input)) if tool_input else ""
    return _short(text, WANTED_MAX)


def _program(command: str) -> str:
    """The program a command runs, with its subcommand: what a permission rule would name."""
    try:
        words = shlex.split(command.split("\n", 1)[0], comments=True)
    except ValueError:                                 # a quote closed on a later line
        words = command.split()
    while words:
        if words[0] == "cd" and any(w in ("&&", ";") for w in words):     # `cd x && ...`: the step after it
            words = words[min(words.index(w) for w in ("&&", ";") if w in words) + 1:]
        elif words[0] == "cd" and any(w.endswith(";") for w in words[1:3]):
            words = words[next(i for i, w in enumerate(words) if w.endswith(";")) + 1:]
        elif words[0] in WRAPPERS or re.match(r"^\w+=", words[0]):
            words = words[1:]
        else:
            break
    if not words:
        return "a command"
    prog = os.path.basename(words[0].rstrip(";")) or "a command"
    rest = [w for w in words[1:] if not w.startswith("-")]
    if prog in SUBCOMMANDS and rest and re.match(r"^[a-z][a-z-]*$", rest[0]):
        return f"{prog} {rest[0]}"
    if re.match(r"^(python[\d.]*|bash|sh|node)$", prog) and rest and re.search(r"\.(py|sh|js)$", rest[0]):
        return f"{prog} {os.path.basename(rest[0])}"
    return prog


def _folder(path: str) -> str:
    """The file's folder, its changing parts (ids, numbers) as *, at most five levels."""
    parts = [p for p in os.path.dirname(path).split("/") if p]
    parts = ["*" if re.match(r"^(?=.*\d)[0-9a-fA-F-]{6,}$|^\d+$", p) else p for p in parts]
    lead = "/" if path.startswith("/") else ""
    return lead + "/".join(parts[:5]) + ("/…" if len(parts) > 5 else "") if parts else lead or "."


def cause(tool: str, tool_input: Mapping[str, Any]) -> str:
    """What refused calls are grouped by, readable as it stands: one permanent way solves the whole group."""
    if tool == "Bash":
        text = "run a command: " + _program(_str(tool_input, "command"))
    elif tool in FILE_TOOLS:
        text = f"{FILE_TOOLS[tool]} in {_folder(_str(tool_input, 'file_path', 'notebook_path'))}"
    elif tool in SEARCH_TOOLS:
        where = _str(tool_input, "path")
        text = SEARCH_TOOLS[tool] + (f" in {_folder(where.rstrip('/') + '/')}" if where else "")
    elif tool in QUESTION_TOOLS:
        text = QUESTION_TOOLS[tool]
    elif tool == "WebFetch":
        text = "open a web page: " + (_address(_str(tool_input, "url")).split("/")[2:3] or ["?"])[0]
    elif tool == "WebSearch":
        text = "search the web"
    elif tool == "Elicitation":
        text = "fill in a form of the tool server " + _str(tool_input, "mcp_server_name")
    else:
        text = f"use the tool {tool}"
    return _short(text, CAUSE_MAX)


def reason(tool: str, tool_input: Mapping[str, Any], cwd: str, suggestions: object) -> str:
    """Why Claude Code would have asked, as far as the payload tells ("" = not known): it doesn't name the reason, but
    the path and the ways out it suggests do."""
    if tool in QUESTION_TOOLS or tool == "Elicitation":
        return "it waits for an answer by design"
    path = _str(tool_input, "file_path", "notebook_path", "path")
    if path.startswith("/") and cwd.startswith("/") and os.path.commonpath([os.path.normpath(path), cwd]) != cwd:
        return "the path is outside the session's folder"
    kinds = {s.get("type") for s in suggestions if isinstance(s, dict)} if isinstance(suggestions, list) else set()
    if "addDirectories" in kinds:
        return "it reaches outside the session's folder"
    if "addRules" in kinds:
        return "no permission rule allows it"
    return "changing files needs a permission in this mode" if "setMode" in kinds else ""


# ---------------------------------------------------------------- the hook's side

def entry(payload: Mapping[str, Any], now: datetime, check_failed: bool = False) -> dict[str, Any]:
    """The log line for one refused call."""
    form = payload.get("hook_event_name") == "Elicitation"
    tool = "Elicitation" if form else str(payload.get("tool_name") or "?")
    given = payload if form else payload.get("tool_input")
    tool_input: Mapping[str, Any] = given if isinstance(given, dict) else {}
    cwd = str(payload.get("cwd") or "")
    return {"uid": uuid.uuid4().hex, "at": now.isoformat(timespec="seconds"), "session": str(payload.get("session_id") or ""),
            "agent_id": payload.get("agent_id"), "agent_type": payload.get("agent_type"), "tool": tool[:80],
            "wanted": wanted(tool, tool_input), "cause": cause(tool, tool_input),
            "reason": "whether anybody is there could not be checked" if check_failed
            else reason(tool, tool_input, cwd, payload.get("permission_suggestions")), "cwd": cwd[:500]}


def record(payload: Mapping[str, Any], now: datetime, check_failed: bool = False) -> None:
    """Append one refused call to the queue (one write, so lines of two hooks never mix). Raises on failure: the hook
    has given its answer by then and only reports it."""
    line = (json.dumps(entry(payload, now, check_failed), ensure_ascii=False) + "\n").encode()
    fd = os.open(os.path.join(datadir.data_dir(), QUEUE), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


# ---------------------------------------------------------------- the import

def _lines(path: str) -> list[bytes]:
    """The file's complete lines (a hook may be writing the last one)."""
    try:
        with open(path, "rb") as fh:
            return [ln for ln in fh.read().split(b"\n")[:-1] if ln.strip()]
    except FileNotFoundError:
        return []


def parse(line: bytes, now: datetime) -> dict[str, Any]:
    """A log line as the import action takes it; one that can't be read becomes a row that says so (never dropped)."""
    try:
        e = json.loads(line)
        if isinstance(e, dict) and all(isinstance(e.get(k), str) and e[k] for k in ("uid", "at", "tool", "cause")):
            datetime.fromisoformat(e["at"])
            return e
    except ValueError:
        pass
    return {"uid": hashlib.sha256(line).hexdigest()[:32], "at": now.isoformat(timespec="seconds"), "session": "", "tool": "?",
            "wanted": "", "cause": UNREADABLE, "reason": "", "cwd": ""}


def import_queue(conn: sqlite3.Connection, now: datetime) -> str:
    """The runner job: the queue into the database, then what the sessions did instead. Nothing is lost: a line is
    imported once (its uid), and a full file is only moved aside after its import and replaced a round later at the
    earliest, when the lines written in between are in too."""
    import actions
    path = os.path.join(datadir.data_dir(), QUEUE)
    rows = [parse(ln, now) for p in (path + ".1", path) for ln in _lines(p)]
    new = 0
    if rows:
        new = actions.perform(conn, "refusal.import", {"rows": rows}, actor="runner:refusals_import", via="runner")["new"]
    if os.path.exists(path) and os.path.getsize(path) > QUEUE_MAX:
        os.replace(path, path + ".1")
    followed = _follow(conn, now)
    return f"refused prompts: {new} new, {followed} followed up"


def did_next(entries: Iterable[Any], since: datetime, wanted_text: str, tool: str) -> Optional[str]:
    """What a transcript shows after the refusal at `since`: the next call, or the words the session went on with;
    None = nothing yet."""
    import keepalive
    parse_ts: Any = keepalive.parse_ts                 # not typed
    calls: dict[str, tuple[str, str]] = {}
    refused = False
    for e in entries:
        content = (e.get("message") or {}).get("content") if isinstance(e, dict) else None
        if not isinstance(content, list):
            continue
        blocks = [b for b in content if isinstance(b, dict)]
        if refused and e.get("type") == "assistant":
            for b in blocks:
                if b.get("type") == "tool_use":
                    given = b.get("input")
                    text = wanted(str(b.get("name")), given if isinstance(given, dict) else {})
                    return f"{b.get('name')}: {text}" if text else str(b.get("name"))
            for b in blocks:
                if b.get("type") == "text" and str(b.get("text") or "").strip():
                    return "said: " + _short(str(b["text"]), WANTED_MAX)
        for b in blocks:
            if b.get("type") == "tool_use":
                given = b.get("input")
                calls[str(b.get("id"))] = (str(b.get("name")), wanted(str(b.get("name")), given if isinstance(given, dict) else {}))
            elif b.get("type") == "tool_result" and REFUSED in json.dumps(b.get("content")):
                at = parse_ts(e.get("timestamp"))
                if at is not None and at >= since - timedelta(seconds=5) and calls.get(str(b.get("tool_use_id"))) == (tool, wanted_text):
                    refused = True
    return None


def _follow(conn: sqlite3.Connection, now: datetime) -> int:
    """Fill in did_next for the refusals that have none yet; after FOLLOW_GIVE_UP it stays empty."""
    import actions
    import keepalive
    import store
    ka: Any = keepalive
    done: list[dict[str, Any]] = []
    for r in store.refusals_to_follow(conn):
        at = datetime.fromisoformat(r["at"])
        if now - at < FOLLOW_AFTER:
            continue
        path = ka.transcript_path(r["session_id"]) if r["session_id"] else None
        if path and r["agent_id"]:
            name = f"agent-{r['agent_id']}.jsonl"
            path = next((f for f in ka.subagent_files(path, content=True) if os.path.basename(f) == name), None)
        text = did_next(ka.iter_entries(path), at, r["wanted"], r["tool"]) if path else None
        if text is not None or now - at > FOLLOW_GIVE_UP:
            done.append({"id": r["id"], "did_next": text})
    if done:
        actions.perform(conn, "refusal.followed", {"rows": done}, actor="runner:refusals_import", via="runner")
    return len(done)


# ---------------------------------------------------------------- the task-manager's line

def open_insert(conn: sqlite3.Connection, project_id: int, repo: Optional[str] = None) -> Optional[str]:
    """The line in a run's first message about the project's refused calls that have no permanent way yet
    (prompts/refusals_open.md); None when there are none."""
    import prompts
    import store
    causes = store.list_refusal_causes(conn, project_id=project_id, state="open")
    if not causes:
        return None
    named = "; ".join(f"#{c['id']} {c['cause']} ({c['count']}x)" for c in causes[:3])
    more = f"; {len(causes) - 3} more" if len(causes) > 3 else ""
    return prompts.render_in(conn, "refusals_open", None, {"refused": named + more, "tools": prompts.tool_vars(repo)["tools"]}).strip()
