#!/usr/bin/env python3
"""The `afclaude` host wrapper (phase 5b K5, docs/phase5b_plan.md §3.3): every AFClaude command on the host
(the MCP stdio server a Claude session starts, `afclaude tasks ...`, the session hooks) runs inside the
`afclaude-mcp` container through

    docker exec -i [-e NAME ...] afclaude-mcp afclaude <the arguments unchanged>

(`afclaude setup ...` in `afclaude-runner` instead: it works on this host, and only that container has the bridge to it)
and the wrapper decides which environment goes in with it. Only the identity inputs of identity.py are passed
(`CLAUDE_CODE_SESSION_ID`, `CLAUDECODE`, `AFCLAUDE_AGENT_ID`, `CLAUDE_GUARD_DISABLE`, the project directory) plus
two the wrapper itself makes: `AFCLAUDE_MACHINE_TOKEN`, read from the machine's token file (mode 0600, owned by
the caller, JSON with a "token" key: `afclaude machine register` writes it; $AFCLAUDE_MACHINE_FILE or
~/.config/afclaude/machine.json), and `AFCLAUDE_MACHINE_HOST`, this host's name (inside the container
socket.gethostname() is the container's, which would trip the two-hostname alert, D-198). Values travel as
`-e NAME` (docker copies them from this process), so no token is in any argv or Claude config.

It refuses (exit 2, a message, nothing run: D-235) rather than passes: any `AFCLAUDE_*` variable in the caller's
environment other than AFCLAUDE_AGENT_ID and AFCLAUDE_MACHINE_FILE (an `AFCLAUDE_DB` or a token in the env would
otherwise be dropped silently while the caller believes it took effect; the token has one source, the file), and
a token file that is a link, not a regular file of this user with mode 0600 in a directory only this user can
write, or holds no token. No token file is the
host's own session (D-330): nothing is passed for it.

Two hooks are answered here on the host, without the container (the memory protection, D-659, D-663, D-667; only in
a session AFClaude started):

    afclaude hook session-limit    SessionStart: the session's CLAUDE_ENV_FILE sources session_limit.sh (beside this
                                   file) before every Bash command, with the limit: 3/4 of the guard's cap of one session
                                   (memory_guard_limits.json in host.json's data folder, else its formula), as a number
                                   only AFClaude sets (SIGNED), and the folder of the sessions' own tmux servers. A failure
                                   reaches the owner (exit 2), and with a limits file that can't be used no command runs
    afclaude hook memory-report    PostToolUse(Failure): one line about what the memory guard ended in this session
                                   since the last call of this agent (memory_guard_events.jsonl in host.json's data)

Part of the host kit (§3.2), source file afclaude_host.py: docker/install_host_bridge.sh installs it as `afclaude`
(kit version 7; the repo has an afclaude.py of its own) into the kit's version directory and links it from the
bin directory (~/.local/bin). Stdlib only, Python 3.9 compatible (the host's python3). The container it calls
carries no token, token file or CLAUDE_* variable of its own (`docker exec` only adds variables, so one in the
container would make a tokenless host session resolve as that machine, D-330): the token goes in per call, above.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import socket
import stat
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

CONTAINER = "afclaude-mcp"
BRIDGE_CONTAINER = "afclaude-runner"                 # the one with the bridge to this host (D-339)
BRIDGE_COMMANDS = ("setup",)                          # commands that need it
PASS = ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "AFCLAUDE_AGENT_ID", "CLAUDE_GUARD_DISABLE", "CLAUDE_PROJECT_DIR")
LOCAL = ("AFCLAUDE_MACHINE_FILE",)                    # read by the wrapper, never passed on
TOKEN_VAR, HOST_VAR, FILE_VAR = "AFCLAUDE_MACHINE_TOKEN", "AFCLAUDE_MACHINE_HOST", "AFCLAUDE_MACHINE_FILE"
DEFAULT_TOKEN_FILE = "~/.config/afclaude/machine.json"
EXIT_REFUSED = 2

LIMIT_SCRIPT = "session_limit.sh"                     # beside this file in the kit
EVENTS_FILE = "memory_guard_events.jsonl"             # memory_guard.py writes it, and moves it to .1 above 1 MB
SEEN_DIR = "memory-seen"                              # in the session's config dir: how far each agent has read
REPORT_AGE = 3600                                     # an older event is nobody's news
SEEN_AGE = 2 * 86400
NAMED = 3                                             # events named in the line, the rest counted
LIMITS_FILE = "memory_guard_limits.json"              # memory_guard.py's settings, in the data folder
LEAST = {"session_mb": 64, "total_mb": 64, "floor_mb": 64, "procs": 20}     # memory_guard.py: read_limits
SIGNED = 659                                          # limit in KB modulo 1024: memory_guard.py knows a session's process by it
TMUX_DIR = "tmux"                                     # beside host.json: TMUX_TMPDIR of the sessions' commands
LINE_START = "_AFCLAUDE_LIMIT_KB="                    # how our line of CLAUDE_ENV_FILE begins


class Refused(Exception):
    """The wrapper will not run the command (the message is for the caller; D-235: loud, nothing passed on)."""


def check_env(env: Mapping[str, str]) -> None:
    """Refuse an AFCLAUDE_* variable the wrapper does not pass on."""
    bad = sorted(k for k in env if k.startswith("AFCLAUDE_") and k not in PASS and k not in LOCAL)
    if bad:
        raise Refused("afclaude: refusing to run with %s in the environment: only %s are passed into the container "
                      "(the machine token comes from the token file, never from the environment)"
                      % (", ".join(bad), ", ".join(n for n in PASS if n.startswith("AFCLAUDE_"))))


def read_token(env: Mapping[str, str]) -> Optional[str]:
    """The token of the machine's token file, None without a file; a file that is not 0600 and the caller's, or
    has no token, is refused."""
    path = env.get(FILE_VAR) or os.path.expanduser(DEFAULT_TOKEN_FILE)
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    ds = os.stat(os.path.dirname(os.path.abspath(path)))                     # before anything is opened
    if ds.st_mode & 0o022 or ds.st_uid != os.getuid():
        raise Refused("afclaude: the directory of the machine token file %s can be written by others or is not "
                      "this user's: fix it (chmod go-w, owned by you) or re-register the machine" % path)
    try:
        # a link is refused (NOFOLLOW) and a FIFO does not block the open (NONBLOCK); the checks are on the open file
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise Refused("afclaude: the machine token file %s cannot be opened without following a link: %s"
                      % (path, e.strerror))
    with os.fdopen(fd) as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.getuid():
            raise Refused("afclaude: the machine token file %s is not a regular file of this user with mode 0600: "
                          "fix it (chmod 600) or re-register the machine" % path)
        try:
            doc = json.load(fh)
        except ValueError as e:
            raise Refused("afclaude: the machine token file %s is not JSON: %s" % (path, e))
    token = doc.get("token") if isinstance(doc, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise Refused("afclaude: the machine token file %s holds no token" % path)
    return token.strip()


def build(argv: List[str], env: Mapping[str, str], cwd: str, hostname: str, docker: str = "docker"
          ) -> Tuple[List[str], Dict[str, str]]:
    """-> (the docker command, the environment of the docker client process). Raises Refused."""
    check_env(env)
    child: Dict[str, str] = dict(env)                        # the docker client needs PATH, HOME, DOCKER_*
    for name in (TOKEN_VAR, HOST_VAR):
        child.pop(name, None)
    passed: List[str] = [n for n in PASS if env.get(n)]
    if "CLAUDE_PROJECT_DIR" not in passed and os.path.isabs(cwd):
        child["CLAUDE_PROJECT_DIR"] = cwd                    # the container's own cwd says nothing about the caller's
        passed.append("CLAUDE_PROJECT_DIR")
    token = read_token(env)
    if token is not None:
        child[TOKEN_VAR] = token
        child[HOST_VAR] = hostname
        passed += [TOKEN_VAR, HOST_VAR]
    cmd = [docker, "exec", "-i"]
    for name in passed:
        cmd += ["-e", name]
    container = BRIDGE_CONTAINER if argv and argv[0] in BRIDGE_COMMANDS else CONTAINER
    return cmd + [container, "afclaude"] + list(argv), child


def limited_session(env: Mapping[str, str]) -> bool:
    """A session AFClaude started: both marks of memory_guard.py."""
    return env.get("CLAUDE_GUARD_DISABLE") == "1" and bool(env.get("CLAUDE_CONFIG_DIR"))


def data_folder(kit_dir: str) -> str:
    """host.json's data folder; host.json is two folders above the kit's version folder."""
    with open(os.path.join(os.path.dirname(os.path.dirname(kit_dir)), "host.json"), encoding="utf-8") as fh:
        data = json.load(fh)["data"]
    if not isinstance(data, str):
        raise ValueError("host.json names no data folder")
    return data


def open_in_data(path: str, flags: int) -> int:
    """A file in the data folder, where a container can write: no link is followed, nothing blocks."""
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def limit_kb(path: str, ram_kb: int) -> int:
    """The limit of one process of a tool command: 3/4 of the guard's cap of one session. The file is read and checked
    as memory_guard.read_limits does (test_session_limit compares them); no file or no session_mb: the guard's formula."""
    session = max(ram_kb // 4, 2048 * 1024)
    try:
        with open(path, encoding="utf-8", opener=open_in_data) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return session * 3 // 4
    except ValueError as e:
        raise ValueError("%s: %s" % (path, e))
    if not isinstance(data, dict):
        raise ValueError("%s: not an object" % path)
    for name, value in data.items():
        if name not in LEAST:
            raise ValueError("%s: unknown limit %r" % (path, name))
        if type(value) is not int or value < LEAST[name]:
            raise ValueError("%s: %s must be a whole number of at least %d, not %r" % (path, name, LEAST[name], value))
    if data.get("floor_mb", 0) * 1024 > ram_kb // 2:
        raise ValueError("%s: floor_mb is more than half of the memory" % path)
    if "session_mb" in data:
        session = data["session_mb"] * 1024
    return session * 3 // 4


def memory_kb(path: str = "/proc/meminfo") -> int:
    with open(path, encoding="ascii") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                return int(line.split()[1])
    raise ValueError("%s has no MemTotal" % path)


def signed(kb: int) -> int:
    """The next smaller number of KB that carries the mark."""
    return kb - (kb - SIGNED) % 1024


def tmux_folder(kit_dir: str) -> str:
    """The folder of the sessions' tmux servers, made if it isn't there."""
    path = os.path.join(os.path.dirname(os.path.dirname(kit_dir)), TMUX_DIR)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    return path


def env_line(script: str, kb: int, tmux: str = "") -> str:
    """The line of CLAUDE_ENV_FILE: source the limit script with the limit, and without it run nothing (D-235). No
    comment in it: Claude Code may put the command on the same line."""
    q = shlex.quote(script)
    return ("%s%d; _AFCLAUDE_TMUX=%s; if [ -r %s ]; then . %s; else echo 'AFClaude: command not run: its memory limit script is missing "
            "(D-235); run the host kit install again' >&2; exit 1; fi" % (LINE_START, kb, shlex.quote(tmux), q, q))


def refusing_line(why: str) -> str:
    """Instead of it when there is no limit to hand over: every command says why and does not run."""
    text = " ".join(("AFClaude: command not run: no memory limit (D-235): %s" % why).split())
    return "%s; echo %s >&2; exit 1" % (LINE_START, shlex.quote(text))


def write_env(target: str, line: str) -> None:
    """Our one line, the newest, after whatever else the file holds."""
    try:
        with open(target, encoding="utf-8") as fh:
            have = fh.read().splitlines()
    except FileNotFoundError:
        have = []
    keep = [x for x in have if not x.startswith(LINE_START)]
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("".join(x + "\n" for x in keep + [line]))


def session_limit(env: Mapping[str, str], kit_dir: str) -> int:
    """SessionStart: put the line into CLAUDE_ENV_FILE. A failure reaches the owner (exit 2 of a SessionStart hook
    shows stderr)."""
    if not limited_session(env):
        return 0
    prune_seen(env)
    target = env.get("CLAUDE_ENV_FILE")
    script = os.path.join(kit_dir, LIMIT_SCRIPT)
    try:
        if not target:
            raise OSError("CLAUDE_ENV_FILE is not set")
        try:
            if not os.path.isfile(script):
                raise OSError("%s is missing" % script)
            kb = signed(limit_kb(os.path.join(data_folder(kit_dir), LIMITS_FILE), memory_kb()))
            tmux = tmux_folder(kit_dir)
        except (OSError, ValueError, KeyError, TypeError) as e:
            write_env(target, refusing_line(str(e)))
            raise
        write_env(target, env_line(script, kb, tmux))
    except (OSError, ValueError, KeyError, TypeError) as e:
        print("AFClaude: no memory limit for this session's commands: %s" % e, file=sys.stderr)
        return EXIT_REFUSED
    return 0


def prune_seen(env: Mapping[str, str]) -> None:
    folder = os.path.join(env["CLAUDE_CONFIG_DIR"], SEEN_DIR)
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if time.time() - os.stat(path).st_mtime > SEEN_AGE:
                os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        print("AFClaude: old files of %s were not removed: %s" % (folder, e), file=sys.stderr)


def ancestors(pid: int, proc: str = "/proc") -> Set[int]:
    """`pid` and the processes above it: a hook runs below the claude of its session."""
    found: Set[int] = set()
    while pid > 1 and pid not in found:
        found.add(pid)
        try:
            with open("%s/%d/stat" % (proc, pid), "rb") as fh:
                pid = int(fh.read().rpartition(b")")[2].split()[1])
        except FileNotFoundError:
            break
    return found


def new_lines(path: str, seen: Tuple[int, int]) -> Tuple[List[str], Tuple[int, int]]:
    """The whole lines written since `seen` (inode, offset), also the end of the file that moved to .1 meanwhile."""
    lines: List[str] = []
    new = seen
    for part in (path + ".1", path):
        try:
            with open(part, "rb", opener=open_in_data) as fh:
                st = os.fstat(fh.fileno())
                if part != path and st.st_ino != seen[0]:
                    continue
                start = seen[1] if st.st_ino == seen[0] and seen[1] <= st.st_size else 0
                fh.seek(start)
                data = fh.read()
        except FileNotFoundError:
            continue
        data = data[:data.rfind(b"\n") + 1]                 # a line still being written is read next time
        lines += data.decode("utf-8", "replace").splitlines()
        new = (st.st_ino, start + len(data))
    return lines, new


def describe(event: Mapping[str, Any]) -> str:
    """One ended command: program name only, never its command line."""
    program = re.sub(r"[^A-Za-z0-9_.:+-]", "?", str(event.get("program", "?")))[:32]
    limit = str(event.get("limit"))
    allowed = event.get("allowed" if limit == "procs" else "allowed_mb")
    words = {"session": "the memory limit of one session's commands (%s MB)",
             "total": "the memory limit of all sessions together (%s MB)",
             "floor": "the host's floor of free memory (%s MB)",
             "procs": "the process limit of a session (%s processes)"}
    return "`%s`, %d MB, over %s" % (program, int(event.get("size_mb", 0)),
                                     words[limit] % allowed if limit in words else "a limit")


def ended_here(lines: List[str], mine: Set[int], now: float) -> Tuple[List[str], str]:
    """-> (what was ended in this session, what is wrong with the lines that could not be read)."""
    found: List[str] = []
    broken: List[str] = []
    for line in lines:
        try:
            event = json.loads(line)
            if event["kind"] != "ended" or event["session_pid"] not in mine:
                continue
            if now - datetime.fromisoformat(event["at"].replace("Z", "+00:00")).timestamp() > REPORT_AGE:
                continue
            found.append(describe(event))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            broken.append(repr(e))
    if not broken:
        return found, ""
    return found, "afclaude: %d line(s) of the memory guard's events are not readable: %s" % (len(broken), broken[0])


def memory_report(env: Mapping[str, str], kit_dir: str, payload: str, mine: Set[int]) -> Tuple[str, str]:
    """-> (the hook's answer, "" with nothing to tell; what could not be read, "" if all could). The reading position is
    saved first, so a broken line is told once and hides nothing after it. Raises Refused. No host.json or no events
    file yet: nothing."""
    if not limited_session(env):
        return "", ""
    try:
        hook = json.loads(payload)
        data = data_folder(kit_dir)
        key = "-".join(re.sub(r"[^A-Za-z0-9_-]", "", str(hook.get(n) or "main"))[:64] for n in ("session_id", "agent_id"))
        folder = os.path.join(env["CLAUDE_CONFIG_DIR"], SEEN_DIR)
        state = os.path.join(folder, key)
        try:
            with open(state, encoding="ascii") as fh:
                inode, offset = fh.read().split()
            seen = (int(inode), int(offset))
        except FileNotFoundError:
            seen = (0, 0)
        lines, new = new_lines(os.path.join(data, EVENTS_FILE), seen)
        if new != seen:
            os.makedirs(folder, mode=0o700, exist_ok=True)
            with open(state + ".new", "w", encoding="ascii") as fh:
                fh.write("%d %d" % new)
            os.replace(state + ".new", state)
        found, broken = ended_here(lines, mine, time.time())
    except FileNotFoundError as e:
        if e.filename and os.path.basename(e.filename) == "host.json":
            return "", ""
        raise Refused("afclaude: the memory report failed: %s" % e)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Refused("afclaude: the memory report failed: %r" % e)
    if not found:
        return "", broken
    more = " (and %d more)" % (len(found) - NAMED) if len(found) > NAMED else ""
    text = ("AFClaude's memory guard ended a command of this session: %s%s. Don't just run it again; find the growth."
            % ("; ".join(found[:NAMED]), more))
    answer: Dict[str, Any] = {"hookSpecificOutput": {"hookEventName": hook.get("hook_event_name", "PostToolUse"),
                                                     "additionalContext": text}}
    if broken:
        answer["systemMessage"] = broken        # an answer is only read with exit 0: the owner sees it this way
    return json.dumps(answer), broken


def local_hook(name: str) -> int:
    kit_dir = os.path.dirname(os.path.realpath(__file__))
    if name == "session-limit":
        return session_limit(os.environ, kit_dir)
    try:
        answer, broken = memory_report(os.environ, kit_dir, sys.stdin.read(), ancestors(os.getpid()))
    except Refused as e:
        print(e, file=sys.stderr)
        return 1                                             # shown to the owner, the tool call goes on
    if answer:
        print(answer)
    elif broken:
        print(broken, file=sys.stderr)
        return 1
    return 0


def main(argv: List[str]) -> int:
    if len(argv) == 2 and argv[0] == "hook" and argv[1] in ("session-limit", "memory-report"):
        return local_hook(argv[1])
    # not a kit's own `docker` (tool_shim.py, first on a tool command's PATH), of any version: this call creates no container
    here = os.path.dirname(os.path.realpath(__file__))
    docker = shutil.which("docker", path=os.pathsep.join(
        d for d in os.environ.get("PATH", os.defpath).split(os.pathsep) if d and os.path.realpath(d) != here
        and not os.path.exists(os.path.join(d, "session_limit.sh"))))
    try:
        if docker is None:
            raise Refused("afclaude: docker is not on PATH")
        cmd, child = build(argv, os.environ, os.getcwd(), socket.gethostname(), docker)
    except Refused as e:
        print(e, file=sys.stderr)
        return EXIT_REFUSED
    sys.stdout.flush()
    os.execve(cmd[0], cmd, child)                            # the container's process owns stdin/stdout/exit code now
    return 0                                                 # not reached


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
