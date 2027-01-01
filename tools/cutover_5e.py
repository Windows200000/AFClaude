#!/usr/bin/env python3
"""The phase 5e cut-over of this install to new folders on the SAME host (docs/phase5e_plan.md §3.4, §3.6, §5 E4; D-396, D-397,
D-381, D-375, D-379, D-380, D-383, D-388, D-173, D-165, D-161, D-187, D-338, D-345/D-347, D-234/D-235). A checked driver, DRY-RUN
by default, modelled on tools/cutover_5b.py:

    python3 tools/cutover_5e.py plan [--save ...]      the folders, the owner's recorded answers, the host.json install line, disk
    python3 tools/cutover_5e.py preflight              read-only checks; any failure is exit 1 and nothing is touched
    python3 tools/cutover_5e.py rehearse [--apply]     E6: no fence, no session end, no services: bundle -> verify -> clone -> setup (with the
                                                       restore) -> validation A -> the throwaway login moved in -> validation B (with the
                                                       one-turn resume) -> the login moved back, then the target folders
                                                       emptied again
    python3 tools/cutover_5e.py cutover [--apply]      without --apply: the preflight and every step. With it: detached in its own
                                                       tmux session on a PRIVATE socket (--foreground runs it here); a second --apply
                                                       is refused while one runs (flock) or its tmux session exists
    python3 tools/cutover_5e.py status                 the state file and the tail of the log
    python3 tools/cutover_5e.py rollback               after the fence while the new install was never resumed: owner, at a terminal

The two new folders are derived at run time from the live working root (never a baked-in host path): `AFClaude-data` and `AFClaude-work`
next to the workspace folder (D-396). The run folder `cutover-5e` lives inside the OLD data folder (so `status` and `rollback` run from the old
checkout, where the owner is): the state file, the log, the move file and the private password file (D-397: picked here, kept only until the setup
worked, then deleted; never in argv, env or logs). The move fence guards DB writes only, so these files do not meet it.

Phases (state file, in order): preflight, pause (the old install is paused FIRST, so the runner starts nothing while sessions end), sessions_end,
move_file (the fence is placed in here), verify, old_down, checkout, setup (B7's restore, X5's claude-restore and X2's apply are ONE step, X3b),
validate_a, services_up, login, validate_b, continue_line, ready. Before the fence a failure leaves the old install PAUSED with nothing moved;
after it the old install stays FENCED and the new one paused (nothing is undone by the driver itself: the next step is `cutover --apply
--continue-run` or the owner's `rollback`). Only a human owner unfences (D-383). Every failure is an alert plus a push in plain words naming
the state and the next step (D-345): the driver outlives the task-manager that started it and has nobody else to tell.

A dry-run runs only read-only commands (`is_read_only`, `Cutover.read` refuses the rest: tested). Every docker, compose, git, tmux and claude
call goes through ONE injectable runner (`Cutover.run`, no default); tests stub it.

Interfaces of steps not built yet are STUBBED and probed for real in the preflight by `missing_interfaces()` (`--help` of the real command, never
a word in a file; the cut-over refuses until they exist, D-235); their contracts are in docs/phase5e_plan.md §5 "E4 fix round": `afclaude setup
--answers FILE --stop-before services --json` (X3b), `afclaude validate --part a|b|c --json [--restore-record PATH] [--resume-turn]` (X6),
`tasks.py start-insert add` with its reader `keepalive.start_insert_for` (the one-time start insert; the reader is looked up by importing
keepalive), and for a rehearsal `backup.py create --with-claude --no-credentials ...` without a fence. host.json `data_dirs` is checked through
`host-config get`. The two folders are chosen and recorded (`plan --save`, D-187), the rehearsal never carries the owner's login (it borrows a
throwaway one, moved in and moved back: throwaway_login.py), and `clean` and `rollback` share one "was the new install used" check (`resumed_reason`: real audit shapes, a latch in the state).
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import fcntl
import glob
import grp
import io
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, List, Mapping, Optional, Sequence

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backup  # noqa: E402
import bundle_crypt  # noqa: E402  (D-397: the password and its private file)
import claude_auth  # noqa: E402  (D-320: what a real call says about the login)
import cutover_5b  # noqa: E402  (the read-only whitelist, atomic file writes and .env edits: one implementation)
import deploy  # noqa: E402
import export  # noqa: E402  (the selection summary's own check, so the driver and the move agree)
import host  # noqa: E402  (the oldest kit the move runs with)
import identity  # noqa: E402
import phone_push  # noqa: E402  (whether a push went out; its own record is no use of the new install)
import plans  # noqa: E402  (D-229: the Claude plan's names)
import schedule  # noqa: E402
import sync_venv  # noqa: E402  (the Python version the new venv needs)
import throwaway_login  # noqa: E402  (the rehearsal's borrowed login)
import workroot  # noqa: E402

Run = Callable[..., "subprocess.CompletedProcess[str]"]

DATA_NAME = "AFClaude-data"            # D-396, next to the workspace folder
WORK_NAME = "AFClaude-work"
PAUSE_REASON = "moving to new folders on this host (phase 5e): the cut-over driver paused the old install"
RUN_NAME = "cutover-5e"                # inside the OLD data folder: state file, log, move file, password file
STATE_FILE = "state.json"
LOG_FILE = "cutover.log"
LOCK_FILE = "run.lock"
REHEARSAL_FILE = "rehearsal.json"
ANSWERS_FILE = "answers.json"          # the owner's recorded answers (plan --save)
THROWAWAY_FILE = "throwaway-login.json"  # which folder has the throwaway login (throwaway_login.py)
SETUP_ANSWERS = "setup-answers.json"
RESTORE_RECORD = "restore-record.json"   # what setup returned, for validate --restore-record
PASSWORD_FILE = "move.pw"
MOVE_DIR = "move"
TMUX_SOCKET = "tmux.sock"
# what marks a process as a Claude session's (identity.in_claude_session, and the agent id). The task-manager starts the driver, but neither it
# nor anything it runs is that session: a write of its deploy would otherwise count as use of the new install and refuse the rollback.
# TMUX, TMUX_PANE: set by the driver's own private server, they make every plain `tmux` ask that server, where no AFClaude session is ever alive;
# TMUX_TMPDIR, of a session's Bash, does the same
SESSION_ENV = (identity.SESSION_VAR, identity.CLAUDE_VAR, identity.AGENT_VAR, identity.GUARD_VAR, "TMUX", "TMUX_PANE", "TMUX_TMPDIR")
TMUX_SESSION = "afclaude-cutover-5e"
CONTAINER_RUN = "/cutover"             # where the run folder is mounted in a one-off container
CONTAINER_DATA = "/app/data"
SERVICE = "afclaude-runner"
# What a one-off runs as `sh -c ONEOFF_SH sh <argv>`. It replaces the image's entrypoint, the only other writer of the bridge's
# known_hosts file (the image's AFCLAUDE_BRIDGE_KNOWN_HOSTS), so it writes that file itself, from the same mounted host public key:
# host key checking stays strict, and without the file nothing runs (D-235). `exec python3 "$@"`: the arguments, the exit code and
# stdout are the command's own.
ONEOFF_SH = ('KH="${AFCLAUDE_BRIDGE_KNOWN_HOSTS:-/tmp/afclaude_known_hosts}"; HK="${AFCLAUDE_HOST_PUBKEY:-/run/host_ssh/ssh_host_ed25519_key.pub}"; '
             'K="$(cut -d" " -f1,2 "$HK")" && case "$K" in *" "?*) printf "afclaude-host %s\\n" "$K" >"$KH" ;; *) false ;; esac || '
             '{ echo "one-off: no known_hosts for the host bridge (host key $HK, file $KH): nothing was run" >&2; exit 78; }; exec python3 "$@"')
ALERT_CHARS = 1400                     # a failure alert's text (notify cuts a body at 1500)
GUARD = timedelta(minutes=60)          # as cutover_5b: no session-window start within this of now
SESSIONS_WAIT = timedelta(minutes=15)  # §3.4 step 2
LOGIN_WAIT = timedelta(hours=24)       # §3.4 step 7
LOGIN_REMIND = timedelta(hours=12)
LOGIN_POLL = 60.0
# The proof of a login: one real, one-turn call of the cheapest model, without tools, MCP servers, settings (so no hooks) or a stored session.
# `claude auth status` proves nothing: it only reads the file, and says "logged in" of a login the server refuses (X0 part 2)
LOGIN_TEST = ["claude", "-p", "--model", "haiku", "--max-turns", "1", "--no-session-persistence", "--output-format", "json", "--tools=",
              "--strict-mcp-config", "--setting-sources=", "--permission-mode", "dontAsk", "--disable-slash-commands"]
LOGIN_TEST_TEXT = "Reply with OK and nothing else."
LOGIN_TEST_LIMIT = 180
LOGIN_TEST_TRIES = 3                   # a failure that is not the login's (overload, network) is tried again, then it stops the run
# another account's key or provider in the driver's environment would answer in place of the folder's login
LOGIN_ENV_OUT = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK",
                 "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
HEALTH_WAIT = timedelta(minutes=6)
PEAK_BYTES = 6 * 1024 ** 3             # §3.9
MOVE_FILE_BYTES = 4 * 1024 ** 3        # the move file (~1.4 GB) and its staging, in the run folder inside the OLD data folder
REHEARSALS_NEEDED = 2                  # §4: E6 passed twice in a row on this commit
MOVE_LIMIT = 3600
RESTORE_LIMIT = 3600
STEP_LIMIT = 900
BUILD_LIMIT = 1800
VENV_LIMIT = 1200
CHECK_LIMIT = 300
PHASES = ("preflight", "pause", "sessions_end", "move_file", "verify", "old_down", "checkout", "setup", "validate_a",
          "services_up", "login", "validate_b", "continue_line", "ready")
REHEARSAL_PHASES = ("preflight", "move_file", "verify", "checkout", "setup", "validate_a", "login", "validate_b", "cleanup")
FENCE_PHASE = "move_file"
NEW_SIDE_PHASES = ("services_up", "validate_b")     # what a rollback that removes the new services makes untrue
CREDENTIALS = ("carry", "none")        # X0's verdict, recorded with `plan --save` (§3.2: --no-credentials is D-174's untick)
SHARED_MARGIN = timedelta(days=1)          # left of the kit's shared mode when a move starts (D-416)
KIT_COMMANDS = ("kit-version", "host-config get")
WRAPPER_PROBE = ["afclaude", "status"]
KIT_PATH = os.path.expanduser("~/.local/bin") + ":/usr/local/bin:/usr/bin:/bin"      # the PATH the host kit starts a session with
ENV_KEYS_NEW = ("AFCLAUDE_HOST_REPO", "AFCLAUDE_DATA", "AFCLAUDE_READERS", "AFCLAUDE_LAYOUT", "AFCLAUDE_SCHEDULER")
PROBES = (          # (what, script, args, text its --help must show, the step that builds it): the REAL command is run
    ("`afclaude setup --answers FILE --stop-before services --json` (setup alone does the restore)", "afclaude.py", ("setup", "--help"),
     ("--answers", "--stop-before", "--json"), "X3b"),
    ("`afclaude validate --part a|b|c --json [--restore-record PATH]` (post-restore validation)", "afclaude.py", ("validate", "--help"),
     ("--part", "--json", "--restore-record"), "X6"),
    ("`tasks.py start-insert add` (the one-time start insert for the first continue)", "tasks.py", ("start-insert", "add", "--help"),
     ("--session", "--text"), "the start-insert step"),
)
START_INSERT_READER = "start_insert_for"   # keepalive.start_insert_for(sid): the reader of those records, joined into the run start (plan §5)
READER_TAIL = f"; import keepalive; sys.exit(0 if callable(getattr(keepalive, {START_INSERT_READER!r}, None)) else 1)"


def reader_code(old_checkout: str) -> str:
    """The one-line program of the reader probe (run in the old checkout's python: keepalive importable and the reader defined)."""
    return f"import sys; sys.path.insert(0, {old_checkout!r}){READER_TAIL}"
REHEARSAL_PROBES = (
    ("`backup.py create --with-wal-archive --with-claude --no-credentials --password-file F --accept-selection D | --confirmed-selection F` "
     "without a fence (the rehearsal's move file)", "backup.py", ("create", "--help"),
     ("--with-claude", "--no-credentials", "--password-file", "--accept-selection", "--confirmed-selection"), "E6 prerequisite"),
    ("`afclaude validate --part b --resume-turn` (one real Haiku `--resume` of a copied task-manager transcript, rehearsal only)", "afclaude.py",
     ("validate", "--help"), ("--resume-turn",), "E6 prerequisite (X6)"),
    ("`afclaude setup --answers FILE --accept-rehearsal` (restores the rehearsal's marked move file; refused without the flag)", "afclaude.py",
     ("setup", "--help"), ("--accept-rehearsal",), "E6 prerequisite"),
)


def is_reader_code(code: str) -> bool:
    head = "import sys; sys.path.insert(0, "
    if not (code.startswith(head) and code.endswith(")" + READER_TAIL)):
        return False
    try:
        path = ast.literal_eval(code[len(head):-len(READER_TAIL) - 1])
    except (ValueError, SyntaxError):
        return False
    return isinstance(path, str) and code == reader_code(path)


class CutoverError(RuntimeError):
    """A phase failed: the driver records it, alerts, pushes and stops (D-235)."""


class UsedMeanwhile(CutoverError):
    """A rollback found the new install used only after it had taken the new services down: the old copy stays closed."""


def is_read_only(argv: List[str], env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether a call only reads (all a dry-run may run): cutover_5b's docker/compose/`git rev-parse`, and here also `git status`,
    `for-each-ref`, `worktree list`, `remote get-url`, `ls-remote origin REF`, `tmux -S SOCK has-session`, and the installed host
    kit's `kit-version` / `host-config get` (env SSH_ORIGINAL_COMMAND, as sshd runs it)."""
    if argv[:1] == ["git"]:
        if len(argv) >= 4 and argv[1] == "-C":
            sub = argv[3:]
            if sub[0] in ("rev-parse", "status", "for-each-ref"):
                return True
            return sub[:2] in (["worktree", "list"], ["remote", "get-url"]) or (
                len(sub) == 3 and sub[:2] == ["ls-remote", "origin"] and sub[2].startswith("refs/heads/"))
        return False
    if len(argv) >= 3 and argv[-1] == "--help" and "--" not in argv and os.path.basename(argv[1]) in ("afclaude.py", "tasks.py", "backup.py") \
            and os.path.basename(argv[0]).startswith("python"):
        return True                                  # argparse prints its help and exits: the probe of a stubbed interface
    if len(argv) == 4 and argv[1:3] == ["-I", "-c"] and os.path.basename(argv[0]).startswith("python") and is_reader_code(argv[3]):
        return True                                  # the probe of the start insert's reader: it imports keepalive and looks, nothing more
    if argv[:1] == ["tmux"]:
        return len(argv) == 6 and argv[1] == "-S" and argv[3:5] == ["has-session", "-t"]
    if len(argv) == 1 and argv[0] == deploy.installed_kit_exec():
        return (env or {}).get("SSH_ORIGINAL_COMMAND") in KIT_COMMANDS
    return cutover_5b.is_read_only(argv)


class RunLock:
    """The one-run-at-a-time lock: an flock held for the life of the process (a dead run releases it by itself)."""

    def __init__(self, path: str):
        self.path = path
        self.fd: Optional[int] = None

    def acquire(self) -> None:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        for attempt in range(5):               # a `status` probing at this instant holds a shared lock for a moment
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == 4:
                    os.close(fd)
                    raise CutoverError(f"a cut-over run is already going (it holds {self.path}): `status` shows where it is; a second "
                                       "--apply is refused")
                time.sleep(0.2)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self.fd = fd

    def held_elsewhere(self) -> bool:
        if not os.path.exists(self.path):
            return False
        fd = os.open(self.path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def inside(path: str, root: str) -> bool:
    path, root = os.path.normpath(path), os.path.normpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def derive_folders(working_root: str) -> "tuple[str, str]":
    """(new data folder, new working root), next to the workspace folder (D-396): derived, never baked in."""
    parent = os.path.dirname(os.path.normpath(working_root))
    return (os.path.join(parent, DATA_NAME), os.path.join(parent, WORK_NAME))


def alert_text(reason: str, end: str) -> str:
    """`reason + end` within ALERT_CHARS: `end` (the state and the next step) stays whole. A too long reason loses its middle: what failed is at
    its start, and the error, at its end, gets the larger share."""
    room = ALERT_CHARS - len(end)
    if len(reason) > room:
        keep = max(0, room - len(" [...] "))
        reason = reason[:keep // 4] + " [...] " + reason[len(reason) - (keep - keep // 4):]
    return reason + end


def env_text_for(old_text: str, flips: Mapping[str, str]) -> str:
    """An install's .env text carried over with the flipped keys replaced (cutover_5b's editor, this driver's marker)."""
    return cutover_5b.set_env_lines(old_text, flips).replace("# phase 5b K7 cut-over (tools/cutover_5b.py)",
                                                               "# phase 5e cut-over (tools/cutover_5e.py)")


@contextlib.contextmanager
def ended_by_signals() -> Iterator[None]:
    """SIGTERM and SIGHUP (`tmux kill-session`) end a rehearsal like Ctrl-C does: as an exception, so its login goes back and its folders are
    emptied. Only the first one: a second must not stop that."""
    def end(signum: int, frame: object) -> None:
        for s in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
        raise SystemExit(f"ended by {signal.Signals(signum).name}")
    before = {s: signal.signal(s, end) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for s, h in before.items():
            signal.signal(s, h)


class Cutover:
    """One run. `run` is the only way a command is made (no default: a test must stub it)."""

    def __init__(self, run: Run, *, apply: bool, mode: str = "cutover", new_root: Optional[str] = None,
                 new_data: Optional[str] = None, rundir: Optional[str] = None,
                 out: Callable[[str], object] = print,
                 alert: Callable[[str, str], object] = deploy.alert,
                 push: Optional[Callable[[str], object]] = None,
                 sleep: Callable[[float], object] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = utcnow,
                 environ: Optional[Mapping[str, str]] = None,
                 task_manager: Optional[str] = None,
                 old_checkout: Optional[str] = None,
                 isatty: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty(),
                 ask: Callable[[str], str] = input):
        if mode not in ("cutover", "rehearse"):
            raise ValueError(f"mode {mode!r}")
        self.apply = apply
        self.mode = mode
        self.out_fn = out
        self.alert = alert
        self.push_fn = push
        self.sleep = sleep
        self.clock = clock
        self.now = now
        self.caller_environ = dict(os.environ if environ is None else environ)    # who started this process (D-383)
        self.environ = {k: v for k, v in self.caller_environ.items() if k not in SESSION_ENV}                 # what every command gets
        self.run: Run = lambda argv, **kw: run(argv, **{"env": self.environ, **kw})
        self.task_manager = task_manager if task_manager is not None else self.caller_environ.get(identity.SESSION_VAR)
        self.old = os.path.abspath(HERE if old_checkout is None else old_checkout)
        self.isatty = isatty
        self.ask = ask
        self.problems: List[str] = []
        self.notes: List[str] = []
        self.new_root = new_root or ""
        self.new_data = new_data or ""
        self.rundir = rundir or ""
        self.log_path = ""
        self.state: dict[str, Any] = {}
        self.lock: Optional[RunLock] = None
        self.facts: dict[str, Any] = {}
        self.continuing = False

    # --- the one place a command is made ---------------------------------------------------------------------------

    def render(self, argv: List[str], env: Optional[Mapping[str, str]] = None) -> str:
        return cutover_5b.render(argv, env)

    def named(self, argv: List[str]) -> str:
        """A command as a failure or alert text names it: ONEOFF_SH is a placeholder there, so it does not fill the text (the log and the dry
        run have the whole command)."""
        return self.render(["<known_hosts script>" if a == ONEOFF_SH else a for a in argv])

    def out(self, text: str) -> None:
        logged = False
        if self.log_path and self.apply and os.path.isdir(os.path.dirname(self.log_path)):
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"{stamp(self.now())} {text}\n")
            logged = True
        try:
            self.out_fn(text)
        except OSError:                # the terminal is gone (a killed tmux session): the log has the line, and a rehearsal still tidies up
            if not logged:
                raise

    def read(self, argv: List[str], *, timeout: int = 30, env: Optional[Mapping[str, str]] = None) -> "subprocess.CompletedProcess[str]":
        """A READ-ONLY command (both modes); anything else is a bug here: ValueError."""
        if not is_read_only(argv, env):
            raise ValueError(f"not a read-only command: {self.render(argv)}")
        kw: dict[str, Any] = {} if env is None else {"env": dict(self.environ, **env)}
        return self.run(argv, capture_output=True, text=True, timeout=timeout, **kw)

    def act(self, argv: List[str], *, timeout: int, env: Optional[Mapping[str, str]] = None,
            cwd: Optional[str] = None) -> "Optional[subprocess.CompletedProcess[str]]":
        """A changing command: printed always, run only with --apply (None in a dry-run). The output (never the password: it is in a
        file, not in argv or env) is logged."""
        self.out(f"    $ {self.render(argv, env)}")
        if not self.apply:
            return None
        kw: dict[str, Any] = {"timeout": timeout, "capture_output": True, "text": True}
        if env is not None:
            kw["env"] = dict(self.environ, **env)
        if cwd is not None:
            kw["cwd"] = cwd
        try:
            r: "subprocess.CompletedProcess[str]" = self.run(argv, **kw)
        except subprocess.TimeoutExpired:
            raise CutoverError(f"`{self.named(argv)}` did not finish within {timeout} s" + self.stop_container(argv))
        except OSError as e:
            raise CutoverError(f"`{self.named(argv)}`: {e}")
        if r.stdout or r.stderr:
            self.out("      " + ((r.stdout or "") + (r.stderr or "")).strip().replace("\n", "\n      ")[:2000])
        return r

    def stop_container(self, argv: List[str]) -> str:
        """A timeout kills only the compose client: the named one-off container is removed (`docker rm -f`) and shown gone before the failure is
        reported, so a move cannot still place its record, or a restore still write, after the owner was told it failed."""
        if "--name" not in argv:
            return ""
        name = argv[argv.index("--name") + 1]
        try:
            self.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=120)
            left = self.run(["docker", "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.Names}}"], capture_output=True, text=True,
                            timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"; the container {name} could NOT be removed ({e}): `docker rm -f {name}` by hand before anything else"
        if left.returncode != 0:
            return f"; the container {name} could NOT be shown gone (`docker ps` rc {left.returncode}): `docker rm -f {name}` by hand before anything else"
        if name in (left.stdout or "").split():
            return f"; the container {name} is STILL RUNNING after `docker rm -f`: remove it by hand before anything else"
        return f"; the container {name} was removed"

    def step(self, argv: List[str], what: str, *, timeout: int, env: Optional[Mapping[str, str]] = None,
             cwd: Optional[str] = None) -> "Optional[subprocess.CompletedProcess[str]]":
        r = self.act(argv, timeout=timeout, env=env, cwd=cwd)
        if r is not None and r.returncode != 0:
            raise CutoverError(f"{what} failed (rc {r.returncode}): `{self.named(argv)}`: {((r.stderr or r.stdout) or '').strip()[:300]}")
        return r

    # --- overridable facts (tests would otherwise read the real schedule, kit, database, disk) -------------------

    def old_data(self) -> str:
        repo = deploy.env_value("AFCLAUDE_HOST_REPO", deploy.ENV_FILE, self.environ) or self.old
        return os.path.abspath(deploy.env_value("AFCLAUDE_DATA", deploy.ENV_FILE, self.environ) or os.path.join(repo, "data"))

    def old_db_facts(self) -> dict[str, Any]:
        """From the OLD database, read-only: the working root, the registered projects, the task-manager sessions, whether automation is paused."""
        db = os.path.join(self.old_data(), deploy.DB_NAME)
        if not os.path.isfile(db):
            raise CutoverError(f"no database at {db}")
        return db_facts(db)

    def new_db_facts(self) -> Optional[dict[str, Any]]:
        db = os.path.join(self.new_data, deploy.DB_NAME)
        return db_facts(db) if os.path.isfile(db) else None

    def guard_ok(self) -> bool:
        cfg = schedule.load()
        near, safe = deploy.start_guard(self.now(), cfg, GUARD)
        if near is None:
            return True
        print(f"a session-window start is at {near.astimezone(cfg.zone):%Y-%m-%d %H:%M %Z}: the cut-over needs "
              f"{GUARD.total_seconds() / 60:.0f} min clear of any start; next safe time {safe.astimezone(cfg.zone):%Y-%m-%d %H:%M %Z}")
        return False

    def kit_ok(self) -> bool:
        """Kit 14 is enough: it has every command the move uses, and the owner installs once for it (D-406)."""
        return deploy.check_host_kit("services", old_ok=True, oldest=host.NEW_ARGS_KIT)

    def host_conf(self) -> dict[str, Any]:
        r = self.read([deploy.installed_kit_exec()], env={"SSH_ORIGINAL_COMMAND": "host-config get"})
        try:
            conf = json.loads(r.stdout)
        except ValueError:
            conf = None
        if r.returncode != 0 or not isinstance(conf, dict):
            raise CutoverError(f"`host-config get` did not give host.json (rc {r.returncode}): {(r.stderr or r.stdout).strip()[:200]!r}")
        return conf

    def disk_free(self, path: str) -> int:
        while not os.path.exists(path) and os.path.dirname(path) != path:
            path = os.path.dirname(path)
        return shutil.disk_usage(path).free

    def on_system_disk(self, path: str) -> bool:
        while not os.path.exists(path) and os.path.dirname(path) != path:
            path = os.path.dirname(path)
        return os.stat(path).st_dev == os.stat(os.sep).st_dev

    def live_sessions(self) -> List[dict[str, Any]]:
        """The AFClaude tmux sessions alive now: the driven_sessions rows of the old database read through a READ-ONLY connection (never
        store.connect: it runs the schema and migrations on a live database) and asked of tmux (a bridge that cannot answer is an error)."""
        import driven
        import move
        conn = sqlite3.connect(f"file:{os.path.join(self.old_data(), deploy.DB_NAME)}?mode=ro", uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            return list(move.live_sessions(conn, driven.tmux_alive))  # looked up now: move's own default is bound when move is first imported
        finally:
            conn.close()

    def worker_holds(self) -> List[str]:
        import worker_hold
        return [str(h["agent"]) for h in worker_hold.holds(worker_hold.hold_dir(os.path.join(self.old_data(), deploy.DB_NAME)))]

    def ask_save(self, session: dict[str, Any]) -> None:
        """The save prompt of 3c's hand-off path, once, to a review or request session that is still alive."""
        import host
        host.rc_send(str(session["tmux"]), "AFClaude is moving to new folders now. Write your hand-off (tasks.py handoff write), push "  # type: ignore[no-untyped-call]  # host.py is untyped legacy
                     "what you have, and end your session.", 120)

    def is_human_owner(self) -> bool:
        """D-383: only a human owner at a plain shell ends a fence (a Claude session, an agent or the runner never does)."""
        return not identity.in_claude_session(self.caller_environ)

    def push(self, text: str) -> None:
        """A milestone to the owner in plain words (D-345). A failed push is noted, never swallowed and never a reason to stop a move
        that is half done (the alert path tells the owner too). A rehearsal's say so first: they read like the real move's."""
        if self.mode == "rehearse":
            text = "Practice run, nothing is really moved: " + text
        self.out(f"PUSH: {text}")
        if not self.apply:
            return
        try:
            if self.push_fn is not None:
                res = self.push_fn(text)
            else:
                import notify
                res = notify.push(text)  # type: ignore[no-untyped-call]  # notify.py is untyped legacy
        except Exception as e:  # noqa: BLE001 - noted loudly, the run goes on
            res = f"push failed: {type(e).__name__}: {e}"
        if phone_push.delivered(res):
            self.out(f"  {res}")
        else:                          # an answer that does not say "sent" is a push that did not reach the owner
            self.notes.append(f"the owner did NOT get this message on the phone ({res}): {text}")
            self.out(f"!! the owner did NOT get this message on the phone: {res}")

    def tell_on_page(self, key: str, title: str, text: str) -> None:
        """A step the owner has to do, as a notice on the new install's dashboard page (D-306), once per `key`; a push alone may never reach
        them. The page is written right here: the runner's own export waits until the setup is finished. Failing is said, not a reason to stop."""
        if self.mode == "rehearse" or not self.apply:
            return
        try:
            if self.new_db_facts() is None:
                raise CutoverError("the new install has no database yet")
            argv, env = self.oneoff(True, ["tasks.py", "notice", "post", "--cutover", "--source", f"cutover:{key}", "--title", title, "--text", text])
            self.step(argv, "writing the notice into the new install", timeout=STEP_LIMIT, env=env)
            argv, env = self.oneoff(True, ["export_quickview.py"])
            self.step(argv, "showing the notice on the new dashboard page", timeout=STEP_LIMIT, env=env)
        except Exception as e:  # noqa: BLE001 - said and kept in the notes; the push is the other way to the owner
            self.notes.append(f"the dashboard does NOT show the owner's step '{title}' ({type(e).__name__}: {e})")
            self.out(f"!! the dashboard does NOT show the owner's step '{title}': {type(e).__name__}: {e}")

    def missing_interfaces(self) -> List[str]:
        """The stubbed interfaces (PROBES): each real command is asked for its `--help` (rc 0 and the options it must show), so a word
        somewhere in a file is never taken for the command; the start insert's reader is looked up by importing keepalive (READER_TAIL); each
        missing one is named with the step that builds it."""
        missing = []
        for what, script, args, needles, step in PROBES + (REHEARSAL_PROBES if self.mode == "rehearse" else ()):
            try:
                r = self.read([sys.executable, os.path.join(self.old, script), *args], timeout=60)
                text = (r.stdout or "") + (r.stderr or "")
                good = r.returncode == 0 and all(n in text for n in needles)
            except (OSError, subprocess.TimeoutExpired):
                good = False
            if not good:
                missing.append(f"{what}: not available yet ({step})")
        try:
            r = self.read([sys.executable, "-I", "-c", reader_code(self.old)], timeout=120)
            reader = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            reader = False
        if not reader:
            missing.append(f"`keepalive.{START_INSERT_READER}(session_id)` (the reader of the start insert records, joined into a run's start): "
                           "not available yet (the start-insert step)")
        return missing

    # --- paths -----------------------------------------------------------------------------------------------------

    def config_dir(self) -> str:
        return workroot.afclaude_config_dir(self.new_root)

    def projects(self) -> List[dict[str, Any]]:
        return list(self.facts.get("projects", []))

    def cloned_projects(self) -> List[dict[str, Any]]:
        """The projects as the run recorded them, with the commit each clone is made at (derive()'s list, all that rollback and clean have in
        memory, names none)."""
        rows = self.state.get("projects")
        if not rows:
            raise CutoverError(f"{self.run_path(STATE_FILE)} records no projects: the new checkouts cannot be compared with what the run cloned")
        return list(rows)

    def aff_project(self) -> Optional[dict[str, Any]]:
        for p in self.projects():
            if os.path.normpath(p["old_path"]) == self.old:
                return p
        return None

    def new_checkout(self) -> str:
        p = self.aff_project()
        return os.path.join(self.new_root, p["slug"] if p else os.path.basename(self.old))

    def run_path(self, *parts: str) -> str:
        return os.path.join(self.rundir, *parts)

    def new_env_file(self) -> str:
        return os.path.join(self.new_checkout(), "docker", ".env")

    # --- the commands, one builder each (the plan prints them, the phases run them) ------------------------------

    def overrides(self) -> List[str]:
        return [n.strip() for n in (deploy.env_value("AFCLAUDE_COMPOSE_OVERRIDES", deploy.ENV_FILE, self.environ)
                                    or cutover_5b.DEFAULT_OVERRIDES).split(",") if n.strip()]

    def compose(self, checkout: str, *tail: str) -> List[str]:
        d = os.path.join(checkout, "docker")
        cmd = ["docker", "compose", "-f", os.path.join(d, "compose.services.yml")]
        for n in self.overrides():
            cmd += ["-f", os.path.join(d, n)]
        return cmd + list(tail)

    def version(self) -> str:
        return str(self.state.get("version") or self.facts.get("version") or "<commit>")

    def side_env(self, new: bool) -> dict[str, str]:
        env = {"AFCLAUDE_CODE_VERSION": self.version()}
        if new:
            env.update(AFCLAUDE_DATA=self.new_data, AFCLAUDE_HOST_REPO=self.new_checkout(), AFCLAUDE_READERS="bridge")
        return env

    def oneoff(self, new: bool, argv: Sequence[str], mounts: Sequence["tuple[str, str, str]"] = ()) -> "tuple[List[str], dict[str, str]]":
        """`docker compose run --rm --no-deps --name N --entrypoint sh afclaude-runner -c ONEOFF_SH sh <argv>` on the OLD or the NEW side: a
        one-off container of the image on that side's data folder that runs `python3 <argv>`, with the run folder mounted (the move file, the
        private password file). Named, so a timeout can remove it by name (stop_container)."""
        checkout = self.new_checkout() if new else self.old
        vols: List[str] = []
        for host_path, cont_path, mode in mounts:
            vols += ["-v", f"{host_path}:{cont_path}:{mode}"]
        sub = next((a for a in argv[1:] if not a.startswith("-")), "x")
        name = f"{TMUX_SESSION}-{'new' if new else 'old'}-{os.path.splitext(argv[0])[0]}-{sub}"
        return (self.compose(checkout, "run", "--rm", "--no-deps", "--name", name, "--entrypoint", "sh", *vols, SERVICE, "-c", ONEOFF_SH, "sh", *argv),
                self.side_env(new))

    def run_mount(self, mode: str) -> "tuple[str, str, str]":
        return (self.rundir, CONTAINER_RUN, mode)

    def move_argv(self) -> List[str]:
        """`create --move` for the cut-over; for a rehearsal the same call without the fence (`--with-wal-archive` instead of `--move`) and
        ALWAYS `--no-credentials`: the owner's real login never goes into a rehearsal's bundle (the throwaway login is moved in by the login
        phase). The Claude part and the password envelope are exercised too (E6, review 3). Every option here is named in the plan's E6
        contract and probed (REHEARSAL_PROBES)."""
        ans = self.state.get("answers") or {}
        argv = ["backup.py", "create", "--out", f"{CONTAINER_RUN}/{MOVE_DIR}", "--with-claude", "--password-file", f"{CONTAINER_RUN}/{PASSWORD_FILE}"]
        if self.mode == "rehearse":
            argv += ["--with-wal-archive", "--no-credentials"]
        else:
            argv += ["--move", "--undo-history", "take", "--destination", self.new_data]
            if ans.get("credentials") == "none":
                argv.append("--no-credentials")
        if ans.get("selection_file"):
            argv += ["--confirmed-selection", f"{CONTAINER_RUN}/{os.path.basename(str(ans['selection_file']))}"]
        elif ans.get("selection_digest"):
            argv += ["--accept-selection", str(ans["selection_digest"])]
        return argv

    def bundle_in_container(self) -> str:
        b = self.state.get("bundle")
        if not b:
            raise CutoverError("no move file recorded: the move_file phase did not finish")
        return f"{CONTAINER_RUN}/{MOVE_DIR}/{os.path.basename(str(b))}"

    def verify_argv(self) -> List[str]:
        return ["backup.py", "verify", self.bundle_in_container(), *self.pw_args()]

    def pw_args(self) -> List[str]:
        """The password file's CONTAINER path (never the password): every move file and rehearsal bundle is protected (D-381)."""
        return ["--password-file", f"{CONTAINER_RUN}/{PASSWORD_FILE}"]

    def pause_argv(self) -> List[str]:
        return ["tasks.py", "automation", "pause", PAUSE_REASON]

    def setup_argv(self) -> List[str]:
        """Setup ALONE does the restore (B7's restore, X5's claude-restore, X2's apply, the settle), one step, recorded so a re-run continues
        (X3b); it stops before it would start services, which the driver does."""
        argv = ["afclaude.py", "setup", "--answers", f"{CONTAINER_RUN}/{SETUP_ANSWERS}", "--stop-before", "services", "--json"]
        if self.mode == "rehearse":
            argv.append("--accept-rehearsal")       # only here: a real cut-over must refuse a rehearsal's file
        return argv

    def validate_argv(self, part: str) -> List[str]:
        """X6; the restore record setup returned goes in (kept as a file in the run folder), and a rehearsal's part b makes the one real
        Haiku `--resume` turn of each copied task-manager transcript (the real run never does: it would add to the transcript it resumes)."""
        argv = ["afclaude.py", "validate", "--part", part, "--json"]
        if self.state.get("restore_record") is not None:
            argv += ["--restore-record", f"{CONTAINER_RUN}/{RESTORE_RECORD}"]
        if self.mode == "rehearse" and part == "b":
            argv.append("--resume-turn")
        return argv

    def start_insert_argv(self, sid: str) -> List[str]:
        return ["tasks.py", "start-insert", "add", "--session", sid, "--source", "cutover-5e", "--text", self.continue_line()]

    def old_services(self) -> List[str]:
        return deploy.container_names(deploy.name_prefix(), with_mcp=True)

    def new_services(self) -> List[str]:
        prefix = deploy.env_value("AFCLAUDE_NAME", deploy.ENV_FILE, self.environ) or deploy.NAME
        return deploy.container_names(prefix, with_mcp=True)

    def quickview_cmd(self, checkout: str, *tail: str) -> List[str]:
        q = os.path.join(checkout, "quickview")
        return ["docker", "compose", "-f", os.path.join(q, "docker-compose.yml"), "--env-file", os.path.join(q, ".env"), *tail]

    def login_line(self) -> str:
        return f"CLAUDE_CONFIG_DIR={shlex.quote(self.config_dir())} claude auth login"

    def continue_line(self) -> str:
        return (f"AFClaude moved to new folders on this host: your working folder is now {self.new_root} and AFClaude's own checkout is "
                f"{self.new_checkout()}. The old checkout ({self.old}) is retired and its database is fenced (read-only for good): do not "
                "use any old path from your earlier context, and do not write to the old checkout.")

    def install_line(self) -> str:
        """The whole line to paste, from any folder: the installer takes --from, --bin and --claude from the install that is there."""
        return (f"{shlex.quote(os.path.join(self.old, 'docker', 'install_host_bridge.sh'))} --data {shlex.quote(self.old_data())} --add-root {shlex.quote(self.new_root)} "
                f"--add-data {shlex.quote(self.new_data)} --add-config-dir afc={shlex.quote(self.config_dir())} "
                f"--add-repo {shlex.quote(self.new_checkout())} --claude-config-mode shared")

    def unmakeable(self) -> List[str]:
        """The new folders that are not there and that this user cannot make (the nearest folder above is someone else's, e.g. root's): the
        installer refuses them and the checkout step could not make them."""
        out = []
        for p in (self.new_data, self.new_root):
            if not os.path.isabs(p):        # check_paths refuses it
                continue
            above = p
            while not os.path.lexists(above) and os.path.dirname(above) != above:
                above = os.path.dirname(above)
            if not os.path.lexists(p) and os.stat(above).st_uid != os.getuid():
                out.append(p)
        return out

    def folder_line(self, folders: Sequence[str]) -> str:
        """The owner's line before the install: the folders, empty, private and this user's (the containers run as this user)."""
        user, group = pwd.getpwuid(os.getuid()).pw_name, grp.getgrgid(os.getgid()).gr_name
        return f"sudo install -d -o {shlex.quote(user)} -g {shlex.quote(group)} -m 700 {shlex.join(folders)}"

    def mcp_configured(self) -> bool:
        """docker/.env (the new side copies it) names the compose profile `mcp`. AFClaude's own Claude folder registers
        `afclaude mcp stdio` and its hooks call `afclaude`: the host wrapper runs both in the afclaude-mcp container."""
        return deploy.mcp_enabled(os.path.join(self.old, "docker", ".env"), {})

    def narrow_line(self) -> str:
        """The owner's line right after the move (D-416): the export of the default Claude folder closed, the old data folder and
        checkout off the kit's list."""
        return (f"{shlex.quote(os.path.join(self.new_checkout(), 'docker', 'install_host_bridge.sh'))} --data {shlex.quote(self.new_data)} "
                f"--drop-data {shlex.quote(self.old_data())} --drop-repo {shlex.quote(self.old)} --claude-config-mode separate")

    # --- preflight ---------------------------------------------------------------------------------------------

    def fail(self, what: str, detail: str) -> None:
        self.problems.append(f"{what}: {detail}")
        self.out(f"  [FAIL] {what}: {detail}")

    def ok(self, what: str, detail: str = "") -> None:
        self.out(f"  [ok]   {what}" + (f": {detail}" if detail else ""))

    def captured(self, check: Callable[[], bool]) -> "tuple[bool, str]":
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            good = check()
        return good, " ".join(buf.getvalue().split())

    def derive(self) -> None:
        """The folders: given, else derived from the live working root (D-396)."""
        self.facts = self.old_db_facts()
        root = self.facts.get("working_root")
        if not isinstance(root, str) or not os.path.isabs(root):
            raise CutoverError("the old install has no working_root setting: the new folders cannot be derived (name them with --new-data and --new-root)")
        self.facts["projects"] = [{"name": p["name"], "old_path": os.path.normpath(str(p["path"])), "slug": os.path.basename(os.path.normpath(str(p["path"])))}
                                  for p in self.facts.get("projects", [])]
        d, w = derive_folders(root)
        self.rundir = self.rundir or os.path.join(self.old_data(), RUN_NAME)
        rec = self.answers()
        self.new_data = self.new_data or str(rec.get("new_data") or d)
        self.new_root = self.new_root or str(rec.get("new_root") or w)
        self.new_data, self.new_root, self.rundir = (os.path.normpath(p) for p in (self.new_data, self.new_root, self.rundir))
        self.log_path = os.path.join(self.rundir, LOG_FILE)

    def preflight(self) -> bool:
        self.out("Preflight")
        try:
            self.derive()
        except CutoverError as e:
            self.fail("old install", str(e))
            return False
        self.check_paths()
        if self.apply and not self.continuing:
            self.recover_login()
        self.check_interfaces()
        self.check_python()
        if self.continuing:
            # a run that failed after the fence: the old side is down and the target folders hold what was made, so only what still
            # matters is checked again; the rest is the state file's
            st = self.load_state() or {}
            self.facts["projects"] = st.get("projects", [])
            self.facts["version"] = self.state["version"] = st.get("version")
            good, why = self.captured(self.guard_ok)
            (self.ok if good else self.fail)("session-window start guard", why or f"no start within {GUARD.total_seconds() / 60:.0f} min")
            self.check_host_json()
            return not self.problems
        self.check_targets()
        self.check_mcp()
        self.check_disk()
        good, why = self.captured(self.guard_ok)
        (self.ok if good else self.fail)("session-window start guard", why or f"no start within {GUARD.total_seconds() / 60:.0f} min")
        self.check_host_json()
        self.check_code()
        self.check_projects()
        qenv = os.path.join(self.old, "quickview", ".env")
        good, why = self.captured(lambda: deploy.check_quickview_env(qenv, self.old_data()))
        if good and not os.path.isfile(qenv):
            good, why = False, "there is no quickview/.env, but old_down takes the old quickview down with it (`--env-file`), after the fence"
        (self.ok if good else self.fail)("quickview/.env", why or "AFCLAUDE_DATA there equals docker/.env's (the old quickview is taken down with it)")
        if self.mode == "cutover":
            self.check_sessions()
        self.check_answers()
        self.check_rehearsal()
        return not self.problems

    def venv_python(self) -> str:
        """The interpreter the new checkout's venv is made with: the image's version (sync_venv.PYTHON), never the one this driver
        happens to run under (the server's `python3` is older, and sync_venv refuses its venv)."""
        base = shutil.which(sync_venv.PYTHON)
        if base is None:
            raise CutoverError(f"no {sync_venv.PYTHON} on PATH: the new checkout's venv needs it (install it, or put it on PATH)")
        return base

    def check_python(self) -> None:
        try:
            self.ok("python for the new venv", self.venv_python())
        except CutoverError as e:
            self.fail("python", str(e))

    def check_paths(self) -> None:
        """The new folders are absolute and outside everything of the old install (the old working folder, checkout and data folder, whose
        CLAUDE.md or files they must not meet) and outside one another; the run folder is inside the OLD data folder."""
        root, old_root, old_data = self.new_root, str(self.facts["working_root"]), self.old_data()
        for what, p in (("new working folder", root), ("new data folder", self.new_data), ("run folder", self.rundir)):
            if not os.path.isabs(p):
                self.fail(what, f"{p!r} is not an absolute path")
        for what, p in (("new working folder", root), ("new data folder", self.new_data)):
            for other, q in (("old working folder", old_root), ("old checkout", self.old), ("old data folder", old_data)):
                if inside(p, q) or inside(q, p):
                    self.fail(what, f"{p} and the {other} {q} contain one another: the old folder's CLAUDE.md would restrict every AFClaude "
                              "session below it (5d §3.7), and the old folders stay untouched; choose a folder next to them")
        if inside(root, self.new_data) or inside(self.new_data, root):
            self.fail("folders", "the new working folder and the new data folder contain one another")
        if not inside(self.rundir, old_data) or os.path.normpath(self.rundir) == os.path.normpath(old_data):
            self.fail("run folder", f"{self.rundir} must be a folder inside the old data folder {old_data} (so status and rollback run from the "
                      "old checkout)")
        if not self.problems:
            self.ok("folders", f"{self.new_data} (data), {root} (working), outside the old folders; run folder {self.rundir}")

    def check_interfaces(self) -> None:
        missing = self.missing_interfaces()
        if missing:
            for m in missing:
                self.fail("interface", m)
        else:
            self.ok("interfaces", "setup --answers, validate, start-insert" + (", create --with-claude" if self.mode == "rehearse" else "")
                    + " answer their --help")

    def check_targets(self) -> None:
        bad = []
        for p, allowed in ((self.new_root, ()), (self.new_data, ("bridge",))):
            if os.path.lexists(p):
                if not os.path.isdir(p):
                    bad.append(f"{p} exists and is not a folder")
                elif [n for n in os.listdir(p) if n not in allowed]:
                    bad.append(f"{p} is not empty")
        if bad:
            self.fail("target folders", "; ".join(bad) + " (empty them with `cutover_5e.py clean --apply`, D-396)")
        else:
            self.ok("target folders", "empty or absent (the data folder may hold the kit's bridge/ key copy)")
        gone = self.unmakeable()
        if gone:
            self.fail("target folders", f"missing, and this user cannot make them; the owner does, once: {self.folder_line(gone)}")

    def check_mcp(self) -> None:
        if self.mcp_configured():
            self.ok("mcp service", "COMPOSE_PROFILES names mcp: AFClaude's sessions get `afclaude` after the move")
        else:
            self.fail("mcp service", "docker/.env does not name the compose profile mcp, so no afclaude-mcp container would run and AFClaude's "
                      "sessions would have no AFClaude tools after the move: set COMPOSE_PROFILES=mcp there and run tools/deploy.py")

    def check_disk(self) -> None:
        for p in (self.new_data, self.new_root):
            if self.on_system_disk(p):
                self.fail("disk", f"{p} is on the system disk: the new folders go on the volume AFClaude uses today (D-396)")
        run_free = self.disk_free(os.path.dirname(self.rundir))
        if run_free < MOVE_FILE_BYTES:
            self.fail("disk", f"{run_free / 1024 ** 3:.1f} GB free for the move file in the run folder {self.rundir}, it needs about "
                      f"{MOVE_FILE_BYTES / 1024 ** 3:.0f} GB with its staging")
        free = self.disk_free(self.new_data)
        if free < PEAK_BYTES:
            self.fail("disk", f"{free / 1024 ** 3:.1f} GB free for the new folders, the peak needs about {PEAK_BYTES / 1024 ** 3:.0f} GB (§3.9)")
        else:
            self.ok("disk", f"{free / 1024 ** 3:.1f} GB free, peak about {PEAK_BYTES / 1024 ** 3:.0f} GB, not the system disk")

    def shared_lack(self, conf: Mapping[str, Any]) -> List[str]:
        """What keeps the move from reading the default Claude folder, in the kit's own words (it judges the end date, D-416): not
        `shared`, or a date that has passed, is missing or broken; and a date the move could run into."""
        state = conf.get("claude_config_shared")
        what = "claude_config_mode shared (the move reads the default Claude folder)"
        if not isinstance(state, dict) or state.get("open") is not True:
            why = state.get("why") if isinstance(state, dict) else "the installed kit does not say whether it is open"
            return [f"{what}: {why}"]
        until = datetime.strptime(str(conf.get("claude_config_shared_until")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if until < datetime.now(timezone.utc) + SHARED_MARGIN:
            return [f"{what} for long enough: it ends at {until:%Y-%m-%d %H:%M} UTC, the move wants {SHARED_MARGIN.days} day(s) left"]
        return []

    def check_host_json(self) -> None:
        good, why = self.captured(self.kit_ok)
        (self.ok if good else self.fail)("host kit", why or "the installed kit is the one this code needs")
        try:
            conf = self.host_conf()
        except CutoverError as e:
            self.fail("host.json", str(e))
            return
        roots = [os.path.normpath(r) for r in conf.get("roots") or [] if isinstance(r, str)]
        datas = [os.path.normpath(d) for d in [conf.get("data"), *(conf.get("data_dirs") or [])] if isinstance(d, str)]
        cdirs = [os.path.normpath(d) for d in (conf.get("config_dirs") or {}).values() if isinstance(d, str)]
        lack = []
        if self.new_root not in roots:
            lack.append(f"root {self.new_root}")
        if self.new_data not in datas:
            lack.append(f"data folder {self.new_data}")
        if self.config_dir() not in cdirs:
            lack.append(f"config dir {self.config_dir()}")
        repos = [os.path.normpath(r) for r in [conf.get("repo"), *(conf.get("repos") or [])] if isinstance(r, str)]
        if self.new_checkout() not in repos:
            lack.append(f"checkout {self.new_checkout()} (repos)")
        lack += self.shared_lack(conf)
        if os.path.normpath(self.old_data()) not in datas:
            lack.append(f"the old data folder {self.old_data()}")
        if lack:
            self.fail("host.json", "does not list " + ", ".join(lack) + f". Only the owner's installer writes it (D-338): {self.install_line()}")
        else:
            self.ok("host.json", "lists the new root, data folder and config dir beside the old ones")

    def git_out(self, path: str, *args: str) -> str:
        r = self.read(["git", "-C", path, *args], env={"GIT_OPTIONAL_LOCKS": "0"})       # `status` must not refresh the live index
        if r.returncode != 0:
            raise CutoverError(f"git {' '.join(args)} in {path} failed: {(r.stderr or r.stdout).strip()[:200]}")
        return r.stdout.strip()

    def check_code(self) -> None:
        """The running image is the checkout's HEAD and that commit is pushed (the clone is made from the remote, §2)."""
        try:
            head = self.git_out(self.old, "rev-parse", "HEAD")
            self.state["version"] = self.facts["version"] = head[:7]
            ver = self.read(["docker", "exec", f"{deploy.name_prefix()}-runner", *cutover_5b.CODE_VERSION_READ])
            running = ver.stdout.strip() if ver.returncode == 0 else ""
            if not running or not (head.startswith(running) or running.startswith(head)):
                self.fail("code version", f"the runner runs {running or 'an unknown version'}, this checkout is {head[:7]}: run `python3 tools/deploy.py` first")
            else:
                self.ok("code version", f"the running image is HEAD ({running})")
            up = self.git_out(self.old, "rev-parse", "@{u}")
            if up != head:
                self.fail("pushed", f"{head[:7]} is not the upstream's commit ({up[:7]}): push it (the new clone comes from the remote)")
            else:
                self.ok("pushed", "HEAD is the upstream's commit")
        except CutoverError as e:
            self.fail("code", str(e))

    def check_projects(self) -> None:
        """Every project: on a branch, a remote, a distinct slug, no unmerged unpushed branch, no dirty worktree; exactly one is this checkout."""
        seen: dict[str, str] = {}
        out: List[dict[str, Any]] = []
        for p in self.facts.get("projects", []):
            path = str(p["old_path"])
            try:
                branch = self.git_out(path, "rev-parse", "--abbrev-ref", "HEAD")
                sha = self.git_out(path, "rev-parse", "HEAD")
                remote = self.git_out(path, "remote", "get-url", "origin")
                if branch == "HEAD":
                    raise CutoverError(f"{path} is on a detached HEAD: check a branch out")
                if self.git_out(path, "status", "--porcelain", "--untracked-files=no"):
                    raise CutoverError(f"{path} has uncommitted changes")
                try:
                    up = self.git_out(path, "rev-parse", "@{u}")
                except CutoverError:
                    raise CutoverError(f"{path}: branch {branch} has no upstream: push it (the new clone comes from the remote)")
                if up != sha:
                    raise CutoverError(f"{path}: HEAD {sha[:7]} is not the upstream's commit {up[:7]} (ahead or behind): push it")
                for line in self.git_out(path, "for-each-ref", "--no-merged=HEAD", "--format=%(refname:short) %(upstream:short) %(upstream:track)",
                                         "refs/heads").splitlines():
                    parts = line.split(None, 2)
                    if len(parts) < 2 or (len(parts) == 3 and ("ahead" in parts[2] or "gone" in parts[2])):
                        raise CutoverError(f"branch {parts[0]} of {path} is neither merged nor pushed: merge, push or drop it")
                for w in self.git_out(path, "worktree", "list").splitlines()[1:]:
                    wpath = w.split()[0]
                    if self.git_out(wpath, "status", "--porcelain", "--untracked-files=no"):
                        raise CutoverError(f"the worktree {wpath} of {path} has uncommitted changes")
            except CutoverError as e:
                self.fail(f"project {p['name']}", str(e))
                continue
            slug = str(p["slug"])
            if slug in seen:
                self.fail(f"project {p['name']}", f"its folder name {slug!r} is also {seen[slug]}'s: the clones would collide under {self.new_root}")
                continue
            seen[slug] = p["name"]
            out.append({"name": p["name"], "slug": slug, "old_path": path, "branch": branch, "sha": sha, "remote": remote})
        self.facts["projects"] = out
        if self.aff_project() is None:
            self.fail("projects", f"no registered project has this checkout's path ({self.old}): AFClaude's own project is missing")
        elif not self.problems:
            self.ok("projects", f"{len(out)} project(s): each on a branch with a remote, nothing unmerged or unpushed, no dirty worktree")

    def check_sessions(self) -> None:
        try:
            holds = self.worker_holds()
            live = [s for s in self.live_sessions() if s["session_id"] != self.task_manager]
        except Exception as e:  # noqa: BLE001 - what cannot be told is a refusal (D-235)
            self.fail("sessions", f"cannot tell what runs ({type(e).__name__}: {e})")
            return
        if holds:
            self.fail("workers", f"worker hold(s) of {', '.join(holds)} (D-340): workers never span the cut-over; release or end them")
        if live:
            hint = ""
            if self.task_manager is not None:
                hint = (f" (the starting task-manager is taken as session {self.task_manager}; if it is one of these under another id, name its "
                        "driven_sessions row's id with --task-manager)")
            self.fail("sessions", "AFClaude session(s) still running besides the task-manager that starts the driver: "
                      + ", ".join(f"{s['kind']} {s['tmux']} ({s['session_id']})" for s in live) + hint)
        if self.task_manager is None:
            self.fail("task-manager", "the starting task-manager's session id is unknown (--task-manager, or CLAUDE_CODE_SESSION_ID)")
        if not holds and not live and self.task_manager is not None:
            self.ok("sessions", "no worker hold, no other AFClaude session")

    def answers(self) -> dict[str, Any]:
        path = self.run_path(ANSWERS_FILE)
        if not os.path.isfile(path):
            return {}
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return dict(doc) if isinstance(doc, dict) else {}

    def selection_problem(self, path: str, digest: str, credentials: Optional[str]) -> Optional[str]:
        """Why the summary file at `path` is not the selection the owner confirmed (None = it is): its shape (export.check_summary, the move's own
        check), its digest field equal to the recorded confirmed digest, and its credentials choice equal to the verdict."""
        try:
            with open(path, encoding="utf-8") as fh:
                summary = export.check_summary(json.load(fh))
        except (OSError, ValueError, export.ExportError) as e:
            return f"{path} is not a selection summary: {e}"
        if summary["digest"] != digest:
            return f"{path}: its digest {summary['digest']!r} is not the confirmed {digest!r}"
        if credentials in CREDENTIALS and summary["credentials"] != (credentials == "carry"):
            return f"{path}: its credentials choice is not the recorded verdict"
        return None

    def check_answers(self) -> None:
        """What the owner chose and X0 found, recorded with `plan --save`: the two folders (D-187: chosen, not defaulted; D-396 names the
        derived ones, which `plan` proposes), X0's credentials verdict (the cut-over; a rehearsal never carries a login), the confirmed
        selection (a summary file must be the one the owner confirmed), and for a rehearsal the throwaway folder with its login."""
        ans = self.answers()
        self.state["answers"] = ans
        before = len(self.problems)
        d, w = derive_folders(str(self.facts["working_root"]))
        for key, what, flag, proposed in (("new_data", "data folder", "--new-data", d), ("new_root", "working folder", "--new-root", w)):
            if not ans.get(key):
                self.fail(what, f"the new {what} is not recorded (D-187: chosen, not defaulted): `cutover_5e.py plan --save {flag} {proposed}` "
                          "(D-396 names this one)")
            elif os.path.normpath(str(ans[key])) != os.path.normpath(getattr(self, key)):
                self.fail(what, f"the recorded {ans[key]} is not the folder this run was given ({getattr(self, key)})")
        if self.mode == "cutover" and ans.get("credentials") not in CREDENTIALS:
            self.fail("credentials", f"X0's verdict is not recorded: `cutover_5e.py plan --save --credentials {'|'.join(CREDENTIALS)}`")
        if ans.get("claude_plan") not in plans.CHOICES:
            self.fail("claude plan", f"the owner's Claude plan is not recorded (D-229; setup refuses a restored database without one): "
                      f"`cutover_5e.py plan --save --claude-plan {'|'.join(plans.CHOICES)}`")
        sel, digest = ans.get("selection_file"), ans.get("selection_digest")
        if not digest:
            self.fail("selection", "the owner's confirmed selection digest is not recorded: `plan --save --selection-digest D` (with --selection-file F "
                      "to let the current list grow by sessions of confirmed kinds, §3.2)")
        elif sel:
            why = self.selection_problem(str(sel), str(digest), ans.get("credentials"))     # a rehearsal too: the cut-over would refuse it
            if why:
                self.fail("selection", why)
        if self.mode == "cutover" and ans.get("credentials") == "carry" and ans.get("x0_login_copy") == "unsafe":
            self.fail("credentials", "the recorded verdict carries the login, but X0 found that two folders can't share one (the first to renew it "
                      "signs the other out): `cutover_5e.py plan --save --credentials none`, and you sign in once on the new folder")
        if self.mode == "rehearse":
            self.check_throwaway()
        if len(self.problems) == before:
            self.ok("answers", f"folders recorded; credentials: {ans.get('credentials')}; the confirmed selection is recorded"
                    + (" and its file matches" if sel else ""))

    def login_out(self) -> bool:
        """The throwaway login is (or, with a journal nobody can read, may be) in the rehearsal's folder."""
        try:
            return self.throwaway().lent() is not None
        except throwaway_login.LoginError:
            return True

    # --- the rehearsal's login: borrowed from the throwaway folder, never copied (X0 part 2) ---

    def throwaway(self) -> throwaway_login.Throwaway:
        return throwaway_login.Throwaway(self.run_path(THROWAWAY_FILE), self.out, sleep=self.sleep, clock=self.clock, now=self.now)

    def claude_dirs_in_use(self) -> List[str]:
        """The Claude folders of the owner and of AFClaude, as far as this host names them: the default one, the starter's, the ones the kit
        may use (host.json) and the old install's own. The new one is not in it: that is where the throwaway login goes."""
        dirs = [os.path.expanduser("~/.claude"), self.caller_environ.get("CLAUDE_CONFIG_DIR") or "",
                workroot.afclaude_config_dir(str(self.facts["working_root"]))]
        dirs += [d for d in (self.host_conf().get("config_dirs") or {}).values() if isinstance(d, str)]
        return sorted({os.path.normpath(d) for d in dirs if d} - {self.config_dir()})

    def check_throwaway(self) -> None:
        what = "throwaway login"
        src = str(self.answers().get("x0_throwaway_dir") or "")
        try:
            lent = self.throwaway().lent()
            if lent is not None:
                self.fail(what, f"an interrupted rehearsal still has it (in {lent['dst']}): the next `rehearse --apply` or `clean --apply` moves it "
                          f"back to {lent['src']} first")
                return
            if not src:
                self.fail(what, "no throwaway Claude folder is recorded, and without a login validation part B can't pass: "
                          "`plan --save --x0-throwaway-dir DIR` (a folder made for this and signed in, never one in use)")
                return
            bad = self.throwaway().problems(src, self.config_dir(), self.claude_dirs_in_use(),
                                            [self.new_root, self.new_data, self.old, self.old_data()])
        except (throwaway_login.LoginError, CutoverError, OSError) as e:
            self.fail(what, str(e))
            return
        for b in bad:
            self.fail(what, b)
        if not bad:
            self.ok(what, f"{src} is signed in and used by nobody; the rehearsal borrows it (moved, not copied)")

    def recover_login(self) -> None:
        """A rehearsal that died (a kill, a reboot) left the login in its folder: it goes back before anything is checked or emptied. Under the
        run lock, so a second start can't take it from a rehearsal that is going."""
        try:
            if self.throwaway().lent() is None:
                return
            lock = RunLock(self.run_path(LOCK_FILE))
            lock.acquire()
            try:
                self.out("  an earlier rehearsal was interrupted with the throwaway login in its folder: moving it back")
                self.throwaway().give_back()
            finally:
                lock.release()
        except (throwaway_login.LoginError, CutoverError, OSError) as e:
            self.fail("throwaway login", str(e))

    def return_login(self) -> None:
        """The end of a rehearsal's use of the login, whatever the end is (repeatable)."""
        try:
            self.throwaway().give_back()
        except throwaway_login.LoginError as e:
            raise CutoverError(str(e)) from e

    def rehearsals(self) -> dict[str, Any]:
        path = self.run_path(REHEARSAL_FILE)
        if not os.path.isfile(path):
            return {}
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return dict(doc) if isinstance(doc, dict) else {}

    def check_rehearsal(self) -> None:
        if self.mode != "cutover":
            return
        rec = self.rehearsals()
        head = str(self.facts.get("version") or "")
        if rec.get("commit") != head or int(rec.get("streak", 0)) < REHEARSALS_NEEDED:
            self.fail("dress rehearsal", f"needs {REHEARSALS_NEEDED} clean `rehearse --apply` runs in a row on {head or 'this commit'}; recorded: "
                      f"{int(rec.get('streak', 0))} on {str(rec.get('commit') or 'none')[:7]}")
        else:
            self.ok("dress rehearsal", f"{rec['streak']} clean run(s) in a row on {head}")

    # --- the state file --------------------------------------------------------------------------------------------

    def save_state(self) -> None:
        if not self.apply:
            return
        cutover_5b.replace_file(self.run_path(STATE_FILE), json.dumps(self.state, indent=2, sort_keys=True, default=str) + "\n")

    def load_state(self) -> Optional[dict[str, Any]]:
        path = self.run_path(STATE_FILE)
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return dict(doc) if isinstance(doc, dict) else None

    def phase_set(self, name: str, status: str, detail: str = "") -> None:
        self.state.setdefault("phases", {})[name] = {"status": status, "at": stamp(self.now()), "detail": detail}
        self.state["current"] = name
        self.save_state()

    def phase_done(self, name: str) -> bool:
        return bool((self.state.get("phases") or {}).get(name, {}).get("status") == "done")

    # --- the plan ----------------------------------------------------------------------------------------------

    def plan_steps(self) -> None:
        phases = REHEARSAL_PHASES if self.mode == "rehearse" else PHASES
        self.out("")
        self.out("Steps" + ("  (rehearsal: no session end, no fence, no services start)" if self.mode == "rehearse" else ""))
        for ph in phases:
            if ph != "preflight":
                self.out(f"  {ph}: {PHASE_TEXT[ph]}")
                getattr(self, f"plan_{ph}")()

    def cmd(self, argv: List[str], env: Optional[Mapping[str, str]] = None) -> None:
        self.out(f"    $ {self.render(argv, env)}")

    def plan_cleanup(self) -> None:
        self.out(f"    empties {self.new_root} and {self.new_data} (bridge/ stays); the run counts as clean only after this")

    def plan_pause(self) -> None:
        self.out("    the old install is paused first (audited), so the runner starts no session while the others end; a failure before the fence leaves it paused")
        self.cmd(*self.oneoff(False, self.pause_argv()))

    def plan_sessions_end(self) -> None:
        self.out(f"    waits up to {SESSIONS_WAIT.seconds // 60} min for every AFClaude tmux session to be gone (the starting task-manager "
                 "ends its own after writing its hand-off and pushing); a review or request session gets one save prompt; still alive: abort before the fence")

    def plan_move_file(self) -> None:
        self.out(f"    a random password is picked into {self.run_path(PASSWORD_FILE)} (0600, D-397; never in argv, env or logs)")
        self.cmd(*self.oneoff(False, self.move_argv(), [self.run_mount("rw")]))

    def plan_verify(self) -> None:
        self.cmd(*self.oneoff(False, self.verify_argv() if self.state.get("bundle") else ["backup.py", "verify", "<move file>", *self.pw_args()],
                              [self.run_mount("ro")]))

    def plan_old_down(self) -> None:
        for c in self.old_services():
            self.out(f"    $ docker stop {c} && docker rm {c}")
        self.cmd(self.quickview_cmd(self.old, "down"))

    def plan_checkout(self) -> None:
        for p in self.projects() or [{"slug": "<slug>", "remote": "<remote>", "branch": "<branch>"}]:
            self.cmd(["git", "clone", "--branch", p["branch"], p["remote"], os.path.join(self.new_root, p["slug"])])
        self.cmd(["git", "-C", self.new_checkout(), "config", "core.hooksPath", ".githooks"])
        self.cmd([shutil.which(sync_venv.PYTHON) or sync_venv.PYTHON, "-I", "-m", "venv", os.path.join(self.new_checkout(), ".venv")])
        self.out(f"    writes {self.new_env_file()} (the old one's lines, AFCLAUDE_DATA/AFCLAUDE_HOST_REPO/AFCLAUDE_READERS=bridge flipped) and "
                 f"{os.path.join(self.new_checkout(), 'quickview', '.env')} (AFCLAUDE_DATA)")

    def plan_setup(self) -> None:
        self.cmd(*self.oneoff(True, self.setup_argv(), [self.run_mount("ro")]))
        self.out(f"    setup alone restores (B7, X5's claude-restore, X2's apply) and leaves the install paused; then the password file "
                 f"{self.run_path(PASSWORD_FILE)} is deleted (D-397)")

    def plan_validate_a(self) -> None:
        self.cmd(*self.oneoff(True, self.validate_argv("a"), [self.run_mount("ro")]))

    def plan_services_up(self) -> None:
        self.cmd([os.path.join(self.new_checkout(), ".venv", "bin", "python"), os.path.join(self.new_checkout(), "tools", "deploy.py"), "--cutover"])
        self.cmd(self.quickview_cmd(self.new_checkout(), "up", "-d"), {"AFCLAUDE_DATA": self.new_data})
        self.cmd(WRAPPER_PROBE)

    def plan_login(self) -> None:
        if self.mode == "rehearse":
            self.out("    the throwaway login is moved (never copied) into the rehearsal's Claude folder and proved with one tiny model call; it is moved "
                     "back after validation part B, or whenever the rehearsal stops")
            return
        self.out("    carried credentials: proved with one tiny model call, then straight on; otherwise one push with the sign-in line, then the folder "
                 f"is looked at every minute (up to {LOGIN_WAIT.total_seconds() / 3600:.0f} h, one reminder; the install stays paused) and a new login "
                 "proved the same way")
        self.out(f"    sign-in line: {self.login_line()}")

    def plan_validate_b(self) -> None:
        self.cmd(*self.oneoff(True, self.validate_argv("b"), [self.run_mount("ro")]))
        if self.mode == "rehearse":
            self.out("    then the bundle, the password file and both target folders are emptied again (pass or fail) and the result is recorded")

    def plan_continue_line(self) -> None:
        self.out("    one start-insert record per task-manager in the new database (an audited action; keepalive's start adds it next to the inbox "
                 f"notes and clears it): {self.continue_line()}")
        self.cmd(*self.oneoff(True, self.start_insert_argv("<task-manager session>"), [self.run_mount("ro")]))

    def plan_ready(self) -> None:
        self.out(f"    push: ready, finish the setup (`{SETUP_REST}`: the steps the answers file can't give), resume "
                 "(`automation resume`); the runner's next start resumes the task-manager")

    # --- running the phases ------------------------------------------------------------------------------------

    def go(self, continue_run: bool = False, foreground: bool = True) -> int:
        """-> the exit code. Dry-run: preflight + the plan; --apply: the phases (detached unless `foreground`)."""
        label = {"cutover": "cut-over", "rehearse": "dress rehearsal"}[self.mode]
        self.continuing = continue_run
        self.out(f"5e {label}: " + ("APPLY" if self.apply else "DRY RUN (nothing is changed; --apply does it)"))
        try:
            clear = self.preflight()
        except (CutoverError, ValueError, OSError, sqlite3.Error) as e:
            self.out(f"{label} refused: {e}")
            return 1
        if not self.apply:
            self.plan_steps()
            self.out("")
            self.out("Preflight OK: --apply would run the steps above." if clear else
                     f"Preflight found {len(self.problems)} problem(s) (above): --apply would refuse.")
            return 0 if clear else 1
        if not clear:
            self.out(f"{label} refused (preflight above); nothing was touched")
            return 1
        return self.start(continue_run, foreground)

    def tmux_argv(self, *tail: str) -> List[str]:
        return ["tmux", "-S", self.run_path(TMUX_SOCKET), *tail]

    def start(self, continue_run: bool, foreground: bool) -> int:
        """Refuse a second run; start detached on a private tmux socket (never the default one), or run here."""
        lock = RunLock(self.run_path(LOCK_FILE))
        os.makedirs(self.rundir, mode=0o700, exist_ok=True)
        if not foreground:
            if lock.held_elsewhere():
                self.out("refused: a cut-over run is already going; `status` shows where it is")
                return 1
            r = self.read(self.tmux_argv("has-session", "-t", f"={TMUX_SESSION}"))
            if r.returncode == 0:
                self.out(f"refused: the tmux session {TMUX_SESSION} on {self.run_path(TMUX_SOCKET)} exists (a run is going)")
                return 1
            # `env -u`: the tmux server may hold an environment of its own, not the one this client hands it
            cmd = ["env", *[x for v in SESSION_ENV for x in ("-u", v)], sys.executable, os.path.abspath(__file__), self.mode, "--apply",
                   "--foreground", "--new-data", self.new_data, "--new-root", self.new_root, "--rundir", self.rundir]
            if continue_run:
                cmd.append("--continue-run")
            if self.task_manager:
                cmd += ["--task-manager", self.task_manager]
            self.step(self.tmux_argv("new-session", "-d", "-s", TMUX_SESSION, shlex.join(cmd)), "starting the driver in tmux", timeout=60)
            self.out(f"started detached: tmux -S {self.run_path(TMUX_SOCKET)} attach -t {TMUX_SESSION}; progress: `cutover_5e.py status`; "
                     f"log: {self.log_path}")
            return 0
        try:
            lock.acquire()
        except CutoverError as e:
            self.out(f"refused: {e}")
            return 1
        self.lock = lock
        try:
            if self.mode != "rehearse":
                return self.run_phases(continue_run)
            with ended_by_signals():
                try:
                    return self.run_phases(continue_run)
                finally:
                    try:
                        self.return_login()    # done by the last phase or by `failed` already; here for whatever neither saw
                    except (CutoverError, OSError) as e:
                        self.out(f"!! the throwaway login: {e}")
        finally:
            lock.release()

    def begin_state(self, continue_run: bool) -> None:
        old = self.load_state()
        if continue_run and self.mode == "rehearse":
            raise CutoverError("a rehearsal is run again from scratch, never continued: it would not count toward the clean runs in a row")
        if continue_run:
            if not old or not (old.get("phases") or {}).get(FENCE_PHASE, {}).get("status") == "done" or old.get("rolled_back"):
                raise CutoverError("--continue-run needs a run whose move file was made and that was not rolled back: start a new one without it")
            paths = old.get("paths") or {}
            mine = {"new_data": self.new_data, "new_root": self.new_root, "rundir": self.rundir}
            moved = [f"{k}: the run used {paths.get(k)}, now {v}" for k, v in mine.items() if os.path.normpath(str(paths.get(k))) != os.path.normpath(v)]
            if moved:
                raise CutoverError("the folders are not the ones this run was started with (" + "; ".join(moved) + "): the fence's --destination "
                                   "and the restore must meet in the same folders; undo the `plan --save` change, or roll this run back")
            if not self.old_fenced():
                raise CutoverError("--continue-run is refused: the old install is not fenced any more (a rollback got that far), and starting "
                                   "the new one would make two installs: finish going back by hand (new services down, old services up)")
            self.state = old
            self.state.pop("failed", None)
            return
        if old and not old.get("finished") and not old.get("rolled_back") and self.old_fenced():
            raise CutoverError("the old install is fenced by an earlier run: continue it (`cutover --apply --continue-run`) or roll it back "
                               "(`rollback`); a new run would move twice")
        if old:
            os.replace(self.run_path(STATE_FILE), self.run_path(f"state.{stamp(self.now()).replace(':', '')}.json"))
        self.state = {"version": self.version(), "run_id": stamp(self.now()), "mode": self.mode, "answers": self.answers(),
                      "paths": {"new_data": self.new_data, "new_root": self.new_root, "rundir": self.rundir},
                      "projects": self.projects(), "phases": {}, "resumed": False, "finished": False, "task_manager": self.task_manager}

    def old_fenced(self) -> bool:
        import store
        db = os.path.join(self.old_data(), deploy.DB_NAME)
        return store.fence_read(db) is not None

    def run_phases(self, continue_run: bool) -> int:
        phases = REHEARSAL_PHASES if self.mode == "rehearse" else PHASES
        try:
            self.begin_state(continue_run)
            os.makedirs(self.run_path(MOVE_DIR), mode=0o700, exist_ok=True)
            sel = self.state["answers"].get("selection_file")
            if sel and os.path.abspath(str(sel)) != self.run_path(os.path.basename(str(sel))):
                shutil.copy2(str(sel), self.run_path(os.path.basename(str(sel))))
        except (CutoverError, OSError, ValueError) as e:
            self.out(f"refused: {e}")
            return 1
        self.phase_set("preflight", "done", "all checks passed")
        self.push("AFClaude is moving to its new folders now. Nothing is needed from you until a message says so.")
        for ph in phases:
            if self.phase_done(ph):
                continue
            self.out(f"== {ph}: {PHASE_TEXT[ph]}")
            self.phase_set(ph, "running")
            try:
                getattr(self, f"do_{ph}")()
            except BaseException as e:  # noqa: BLE001 - whatever it is: record, alert, push, stop (D-235); Ctrl-C re-raised
                self.failed(ph, str(e) if isinstance(e, CutoverError) else f"{type(e).__name__}: {e}")
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                return 1
            self.phase_set(ph, "done", self.state.get("last_detail", ""))
        self.finish()
        return 0

    def do_preflight(self) -> None:
        return

    def do_pause(self) -> None:
        """First, before anything waits: the old install is paused (audited, the same pause a move makes), so the runner cannot start a fill-up, a
        top-up, a run-now, a request session or a keep-alive continue while the sessions end. A failure from here on leaves it paused."""
        argv, env = self.oneoff(False, self.pause_argv())
        self.step(argv, "pausing the old install", timeout=STEP_LIMIT, env=env)
        self.state["paused_by_driver"] = True

    def do_sessions_end(self) -> None:
        """§3.4 step 2: every AFClaude tmux session must be gone (the starting task-manager ends its own right after it started the driver);
        a review or request session still alive gets the save prompt once; still alive after the wait: abort before the fence."""
        deadline = self.clock() + SESSIONS_WAIT.total_seconds()
        prompted = False
        while True:
            rows = self.live_sessions()
            if not rows:
                self.projects_unchanged()
                return
            others = [s for s in rows if s["session_id"] != self.task_manager]
            if others and not prompted:
                for s in others:
                    if s["kind"] in ("review", "request"):
                        self.ask_save(s)
                prompted = True
            if self.clock() >= deadline:
                raise CutoverError(f"AFClaude session(s) still alive after {SESSIONS_WAIT.seconds // 60} minutes: "
                                   + ", ".join(f"{s['kind']} {s['tmux']}" for s in rows))
            self.sleep(15)

    def projects_unchanged(self) -> None:
        """The last look before the fence: what the preflight recorded of each project is still what its checkout holds and what a clone of the
        remote gives. The task-manager's own last commit or push (or one from another host) after the preflight would otherwise stop the
        checkout phase, with the old install already down."""
        for p in self.projects():
            path, sha = str(p["old_path"]), str(p["sha"])
            if self.git_out(path, "status", "--porcelain", "--untracked-files=no"):
                raise CutoverError(f"{path} has uncommitted changes since the preflight: commit and push them, then start again (nothing was moved)")
            ref = f"refs/heads/{p['branch']}"
            for what, got in (("its checkout", self.git_out(path, "rev-parse", "HEAD")),
                              ("its remote", (self.git_out(path, "ls-remote", "origin", ref).split() or ["nothing"])[0])):
                if got != sha:
                    raise CutoverError(f"project {p['name']} changed since the preflight: {what} is at {got[:7]}, not {sha[:7]}. Start again "
                                       "(nothing was moved)")

    def make_password(self) -> None:
        path = self.run_path(PASSWORD_FILE)
        if os.path.lexists(path):
            raise CutoverError(f"{path} exists already: an earlier run left its password file (the move file it protects: {self.run_path(MOVE_DIR)})")
        bundle_crypt.write_password_file(path, bundle_crypt.new_password())

    def do_move_file(self) -> None:
        self.make_password()
        before = set(glob.glob(self.run_path(MOVE_DIR, "afclaude-*")))
        argv, env = self.oneoff(False, self.move_argv(), [self.run_mount("rw")])
        r = self.step(argv, "the move (pause, drain, fence, the bundle)" if self.mode == "cutover" else "the rehearsal's bundle", timeout=MOVE_LIMIT, env=env)
        for line in (r.stderr or "").splitlines() if r is not None else []:     # said again: the logged output is cut off
            if line.startswith(export.CLEANUP_NOTE):
                self.out(f"  {line}")
        new = sorted(set(glob.glob(self.run_path(MOVE_DIR, "afclaude-*"))) - before)
        if len(new) != 1:
            raise CutoverError(f"expected one new move file in {self.run_path(MOVE_DIR)}, found {len(new)}")
        self.state["bundle"] = new[0]
        if self.mode == "cutover":
            self.state["fenced"] = True
            self.push("AFClaude's old copy is now closed (read-only for good) and the move file is made. Nothing is needed from you; "
                      "the new copy is being set up.")

    def do_verify(self) -> None:
        argv, env = self.oneoff(False, self.verify_argv(), [self.run_mount("ro")])
        self.step(argv, "the move file's check", timeout=STEP_LIMIT, env=env)

    def do_old_down(self) -> None:
        for c in self.old_services():
            self.out(f"  removing {c}")
            deploy.remove_container(c, run=self.run, project=deploy.compose_project())
        self.step(self.quickview_cmd(self.old, "down"), "taking the old quickview down", timeout=STEP_LIMIT)

    def do_checkout(self) -> None:
        """Idempotent for --continue-run: a clone already at the recorded commit stays, a partial one (our own output under the new root) is
        removed and made again."""
        for p in self.projects():
            dest = os.path.join(self.new_root, p["slug"])
            if self.apply and os.path.isdir(dest):
                try:
                    have = self.git_out(dest, "rev-parse", "HEAD")
                except CutoverError:
                    have = ""
                if have == p["sha"]:
                    self.out(f"  {dest} is already at {p['sha'][:7]}")
                    continue
                shutil.rmtree(dest)
            self.step(["git", "clone", "--branch", p["branch"], p["remote"], dest], f"cloning {p['name']}", timeout=STEP_LIMIT)
            got = self.git_out(dest, "rev-parse", "HEAD") if self.apply else p["sha"]
            if got != p["sha"]:
                raise CutoverError(f"the clone of {p['name']} is at {got[:7]}, the old checkout was at {p['sha'][:7]}: push or fix the remote")
        co = self.new_checkout()
        self.step(["git", "-C", co, "config", "core.hooksPath", ".githooks"], "setting core.hooksPath", timeout=60)
        self.step([self.venv_python(), "-I", "-m", "venv", os.path.join(co, ".venv")], "making the venv", timeout=VENV_LIMIT)
        self.step([os.path.join(co, ".venv", "bin", "python"), os.path.join(co, "tools", "sync_venv.py")],
                  "installing the venv's requirements", timeout=VENV_LIMIT)
        self.write_env_files()

    def write_env_files(self) -> None:
        if not self.apply:
            return
        co = self.new_checkout()
        flips = {"AFCLAUDE_HOST_REPO": co, "AFCLAUDE_DATA": self.new_data, "AFCLAUDE_READERS": "bridge", "AFCLAUDE_LAYOUT": "services",
                 "AFCLAUDE_SCHEDULER": "runner"}
        pairs = ((os.path.join(self.old, "docker", ".env"), self.new_env_file(), flips),
                 (os.path.join(self.old, "quickview", ".env"), os.path.join(co, "quickview", ".env"), {"AFCLAUDE_DATA": self.new_data}))
        for src, dst, fl in pairs:
            text = ""
            if os.path.isfile(src):
                with open(src, encoding="utf-8") as fh:
                    text = fh.read()
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            cutover_5b.replace_file(dst, env_text_for(text, fl))
            os.chmod(dst, stat.S_IRUSR | stat.S_IWUSR)
            self.out(f"  wrote {dst} ({', '.join(fl)})")

    def setup_answers_text(self) -> str:
        """The versioned answers file of X3b (docs/phase5e_plan.md §5): no prompt, the plan as recorded by `plan --save` (D-229), the time zone as
        carried in the bundle (the key is left out), the password as the file's container path."""
        ans = self.state.get("answers") or {}
        return json.dumps({"version": 1, "data_dir": CONTAINER_DATA, "working_root": self.new_root, "claude_config_mode": "separate",
                           "claude_plan": ans.get("claude_plan"),
                           "restore": {"bundle": self.bundle_in_container(), "password_file": f"{CONTAINER_RUN}/{PASSWORD_FILE}",
                                       "undo_history": "take"},
                           "credentials": "none" if self.mode == "rehearse" else ans.get("credentials")}, indent=2, sort_keys=True) + "\n"

    def do_setup(self) -> None:
        """One step (X3b): B7's restore, X5's path-map claude-restore, X2's apply and the settle; every step it makes is recorded in the new database,
        so a re-run (--continue-run) continues where it stopped. The install is left paused; the password file goes once every step is done (D-397)."""
        if self.apply:
            cutover_5b.replace_file(self.run_path(SETUP_ANSWERS), self.setup_answers_text())
        argv, env = self.oneoff(True, self.setup_argv(), [self.run_mount("ro")])
        r = self.act(argv, timeout=RESTORE_LIMIT, env=env)
        if r is None:
            return
        if r.returncode != 0:
            raise CutoverError(f"the setup with the restore on the new install failed (rc {r.returncode}): `{self.named(argv)}`: {self.setup_failure(r)}")
        try:
            doc = json.loads(r.stdout)
            steps = list(doc["steps"])
            paused = doc["paused"]
        except (ValueError, KeyError, TypeError) as e:
            raise CutoverError(f"setup did not answer the JSON of X3b's contract ({type(e).__name__}: {e}): {(r.stdout or '')[:200]!r}")
        notdone = [f"{x.get('name')}: {x.get('status')}" for x in steps if x.get("status") != "done"]
        if paused is not True or notdone:
            raise CutoverError("setup stopped before the end or left the install running: " + ("; ".join(notdone) or f"paused={paused!r}"))
        rec = doc.get("restore_record")
        if not isinstance(rec, dict) or isinstance(rec.get("install_epoch"), bool) or not isinstance(rec.get("install_epoch"), int):
            raise CutoverError("setup's answer has no restore_record.install_epoch (X3b's contract): the later check that the new install was "
                               f"not restored again cannot work without it; got {rec!r}"[:300])
        self.state["restore_record"] = rec
        if self.apply and self.state["restore_record"] is not None:
            cutover_5b.replace_file(self.run_path(RESTORE_RECORD), json.dumps(self.state["restore_record"], indent=2, sort_keys=True) + "\n")
        self.delete_password()

    @staticmethod
    def setup_failure(r: "subprocess.CompletedProcess[str]") -> str:
        """Why setup failed: the `error` of its JSON answer (the step that failed and the reason), else the END of stderr (under --json the
        start of it is progress output)."""
        try:
            doc = json.loads(r.stdout or "")
            if isinstance(doc, dict) and doc.get("error"):
                return str(doc["error"])[:600]
        except ValueError:
            pass
        return ((r.stderr or r.stdout) or "").strip()[-400:]

    def delete_password(self) -> None:
        """D-397: the password file lives only until the move is done (the setup, with the restore, worked), or is dropped when nothing was
        moved; the rehearsal's goes with its bundle."""
        path = self.run_path(PASSWORD_FILE)
        if self.apply and os.path.lexists(path):
            os.unlink(path)
            self.out("  the password file is deleted (D-397)")

    def validate(self, part: str) -> None:
        """`afclaude validate --part X --json` (X6): {"part", "ok", "items": [{"item", "name", "ok", "detail"}]}; exit 1 on a failed item. The items
        are stored in the state first and each failed one is named (a non-zero exit with no JSON is the failure of the run itself)."""
        argv, env = self.oneoff(True, self.validate_argv(part), [self.run_mount("ro")])
        r = self.act(argv, timeout=CHECK_LIMIT * 4, env=env)
        if r is None:
            return
        try:
            doc = json.loads(r.stdout)
            items = list(doc["items"])
        except (ValueError, KeyError, TypeError) as e:
            raise CutoverError(f"validation part {part.upper()} did not answer the JSON of X6's contract (rc {r.returncode}; {type(e).__name__}: {e}): "
                               f"{((r.stderr or r.stdout) or '').strip()[:300]}")
        self.state.setdefault("validation", {})[part] = items
        bad = [f"item {i.get('item')} {i.get('name')}: {i.get('detail')}" for i in items if not i.get("ok")]
        if bad or doc.get("ok") is False or r.returncode != 0:
            raise CutoverError(f"validation part {part.upper()} failed (rc {r.returncode}): " + "; ".join(bad or ["not ok"]))

    def do_validate_a(self) -> None:
        self.validate("a")

    def allowed_targets(self) -> "tuple[set[str], str]":
        """The only folders the driver ever empties: the two D-396 targets (derived next to the old working root, or recorded with `plan --save`,
        or the ones this run's state names) and this run's folder. -> ({the two target folders}, the run folder)."""
        d, w = derive_folders(str(self.facts["working_root"]))
        rec, st = self.answers(), (self.state.get("paths") or {})
        data = {os.path.normpath(str(x)) for x in (d, rec.get("new_data"), st.get("new_data")) if x}
        root = {os.path.normpath(str(x)) for x in (w, rec.get("new_root"), st.get("new_root")) if x}
        return data | root, os.path.normpath(os.path.join(self.old_data(), RUN_NAME))

    def assert_targets(self) -> None:
        """Refuse to empty anything but the D-396 targets: not the old data folder, the old checkout or working root, not a symlink, not a
        folder this run was not given (check_paths and the allowed list)."""
        before = len(self.problems)
        self.check_paths()
        if len(self.problems) > before:
            raise CutoverError("the target folders are not safe to empty: " + "; ".join(self.problems[before:]))
        allowed, _ = self.allowed_targets()
        for p in (self.new_root, self.new_data):
            if p not in allowed:
                raise CutoverError(f"{p} is not one of AFClaude's two folders of D-396 (derived next to the workspace folder, or recorded with "
                                   "`plan --save --new-data/--new-root`): nothing was emptied")
            if os.path.islink(p):
                raise CutoverError(f"{p} is a symbolic link: nothing was emptied")

    def wipe_targets(self) -> None:
        """Empty the two target folders again (D-396); the data folder keeps its bridge/ key copy (the owner's install put it there)."""
        self.assert_targets()
        if not self.apply:
            return
        try:
            lent = self.throwaway().lent()
        except throwaway_login.LoginError as e:
            raise CutoverError(f"nothing was emptied: {e}") from e
        if lent is not None:
            raise CutoverError(f"the throwaway login is still in {lent['dst']}: nothing was emptied")
        for p, keep in ((self.new_root, ()), (self.new_data, ("bridge",))):
            if os.path.isdir(p):
                for n in os.listdir(p):
                    if n not in keep:
                        q = os.path.join(p, n)
                        if os.path.isdir(q) and not os.path.islink(q):
                            shutil.rmtree(q)
                        else:
                            os.unlink(q)

    def rehearsal_cleanup(self) -> None:
        """A rehearsal leaves nothing behind, pass or fail (plan §5 E6 risk): the bundle (the plain database and the master key are in it), the
        password file and both target folders (the restored copy)."""
        if not self.apply:
            return
        self.delete_password()
        for f in glob.glob(self.run_path(MOVE_DIR, "afclaude-*")) + [self.run_path(RESTORE_RECORD)]:
            if os.path.lexists(f):
                os.unlink(f)
        self.wipe_targets()

    def do_cleanup(self) -> None:
        """The rehearsal's last phase, not an afterthought of a pass: a copy that could not be deleted is a failure with an alert (D-235)."""
        self.rehearsal_cleanup()

    def do_services_up(self) -> None:
        co = self.new_checkout()
        self.step([os.path.join(co, ".venv", "bin", "python"), os.path.join(co, "tools", "deploy.py"), "--cutover"], "starting the new services (paused)",
                  timeout=BUILD_LIMIT, env=self.side_env(True), cwd=co)
        self.step(self.quickview_cmd(co, "up", "-d"), "starting the new quickview", timeout=STEP_LIMIT, env={"AFCLAUDE_DATA": self.new_data})
        self.wait_healthy()
        self.check_wrapper()

    def check_wrapper(self) -> None:
        """Every session's MCP server and hooks are the host's `afclaude` command, which runs in the MCP container. The validation runs inside a
        container and can't try it, so it is tried here, as a session finds it (the kit's PATH, no AFCLAUDE_* variable: the command refuses
        those). `afclaude status` only reads, and names the restored working folder only when it reaches the new install (§3.7 item 4)."""
        env = {**{k: v for k, v in self.environ.items() if not k.startswith("AFCLAUDE_")}, "PATH": KIT_PATH}
        self.out(f"    $ {self.render(WRAPPER_PROBE)}")
        try:
            r = self.run(WRAPPER_PROBE, capture_output=True, text=True, timeout=STEP_LIMIT, env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise CutoverError(f"the host's afclaude command does not work ({type(e).__name__}: {e}): AFClaude's sessions would have neither its "
                               f"tools nor its hooks. Install the host kit again ({self.install_line()}), then --continue-run")
        if r.returncode != 0 or f"restore: into {self.new_root} " not in (r.stdout or ""):
            raise CutoverError(f"the host's afclaude command does not reach the new install (rc {r.returncode}): "
                               f"{((r.stderr or r.stdout) or '').strip()[:300]}")

    def wait_healthy(self) -> None:
        log: List[str] = []
        names = [n for n in self.new_services() if not n.endswith("-mcp")] if not deploy.mcp_enabled() else self.new_services()
        ok = deploy.wait_healthy(names, HEALTH_WAIT, state=lambda c: deploy.health_state(c, self.run), sleep=self.sleep, clock=self.clock,
                                 out=log.append)
        if not ok:
            raise CutoverError("the new services are not healthy: " + " ".join(log)[:500])

    def login_refused(self) -> str:
        """'' when AFClaude's new Claude folder really works (LOGIN_TEST answered), else what Claude said about the login. A call that fails for
        another reason proves neither: it is tried again (LOGIN_TEST_TRIES), then the run stops (D-235). A used-up usage limit proves the login (the
        limit is the account's), so the cut-over goes on; a rehearsal stops at once, its validation b needs real turns."""
        env = {**{k: v for k, v in self.environ.items() if k not in LOGIN_ENV_OUT}, "CLAUDE_CONFIG_DIR": self.config_dir(), "DISABLE_AUTOUPDATER": "1"}
        why = ""
        for n in range(LOGIN_TEST_TRIES):
            if n:
                self.out(f"  the test call failed for another reason than the login ({why}); trying again")
                self.sleep(LOGIN_POLL)
            self.out(f"    $ {self.render(LOGIN_TEST, {'CLAUDE_CONFIG_DIR': self.config_dir()})}")
            try:
                r = self.run(LOGIN_TEST, input=LOGIN_TEST_TEXT, capture_output=True, text=True, timeout=LOGIN_TEST_LIMIT, env=env, cwd=self.new_root)
            except (OSError, subprocess.TimeoutExpired) as e:
                why = f"{type(e).__name__}: {e}"[:300]
                continue
            if claude_auth.succeeded(r.returncode, r.stdout or ""):
                return ""
            refused = claude_auth.detect(r.returncode, r.stdout or "", r.stderr or "")
            if refused:
                return refused
            limit = claude_auth.usage_limited(r.returncode, r.stdout or "", r.stderr or "")
            if limit and self.mode == "rehearse":
                raise CutoverError(f"the throwaway login works, but its account's usage limit is reached ({limit}): rehearse again after its reset")
            if limit:
                self.out(f"  signed in; only the account's usage limit is reached ({limit})")
                return ""
            why = f"rc {r.returncode}: {((r.stderr or '') + (r.stdout or '')).strip()[:300]}"
        raise CutoverError(f"whether AFClaude's new Claude folder is signed in can't be told: the test call failed {LOGIN_TEST_TRIES} times ({why})")

    def new_login(self) -> throwaway_login.Login:
        """What the new folder's login file says; a file caught half-written is read once more, then it is an error."""
        try:
            return throwaway_login.read_login(self.config_dir())
        except throwaway_login.LoginError:
            self.sleep(2)
        try:
            return throwaway_login.read_login(self.config_dir())
        except throwaway_login.LoginError as e:
            raise CutoverError(str(e)) from e

    def borrow_login(self) -> None:
        """E6: X0 part 2's throwaway login stands in for guide step 6, without touching the owner's or AFClaude's: the rehearsal's bundle carried
        none (move_argv). It is moved in here and moved back by `return_login`."""
        src = str((self.state.get("answers") or {}).get("x0_throwaway_dir") or "")
        try:
            self.throwaway().lend(src, self.config_dir())
        except (throwaway_login.LoginError, OSError) as e:
            raise CutoverError(f"the throwaway login could not be moved in: {e}") from e

    def do_login(self) -> None:
        """The sign-in of AFClaude's new Claude folder. The cut-over with credentials `none` waits for the owner here: the new services run (paused),
        the old install is closed, so nothing works on either side however long it takes. The folder's file is looked at every minute without a
        model call; a login that appears is proved with one real call (login_refused)."""
        if self.mode == "rehearse":
            self.borrow_login()
            refused = self.login_refused()
            if refused:
                raise CutoverError(f"Claude refused the throwaway login: {refused}")
            self.state["last_detail"] = "the throwaway login, moved in, works"
            return
        carried = (self.state.get("answers") or {}).get("credentials") == "carry"
        start = self.clock()
        asked = reminded = False
        tried = None
        while True:
            login = self.new_login()
            refused = ""
            if login.live and login.marks != tried:
                refused = self.login_refused()
                if not refused:
                    self.state["last_detail"] = "signed in by the owner" if asked else "signed in"
                    return
                tried = login.marks
            if carried:
                raise CutoverError("the login was to be carried in the move file but AFClaude's new Claude folder is not signed in"
                                   + (f" (Claude said: {refused})" if refused else "") + f". Sign in on the server ({self.login_line()}), then --continue-run")
            waited = self.clock() - start
            if waited >= LOGIN_WAIT.total_seconds():
                raise CutoverError("nobody signed in within 24 hours")
            if refused and asked:
                self.tell_on_page(f"login-refused:{stamp(self.now())}", "Claude did not accept the sign-in of AFClaude's new copy",
                                  f"Please sign in again in a terminal on the server with this line:\n\n{self.login_line()}")
                self.push(f"Claude did not accept the sign-in of AFClaude's new copy ({refused}). Please sign in again on the server: " + self.login_line())
            elif not asked:
                asked = True
                self.tell_on_page(f"login:{stamp(self.now())}", "AFClaude's new copy needs you to sign in to Claude once",
                                  "AFClaude is moving to its new folders and waits for you: its new copy may not use your Claude account until you "
                                  f"sign in. In a terminal on the server, run this line and follow it:\n\n{self.login_line()}\n\nIt waits up to 24 "
                                  "hours, paused, and goes on by itself after the sign-in. You can dismiss this message then.")
                self.push("AFClaude's new copy needs you to sign in once so it can use your Claude account. On the server run: "
                          + self.login_line() + " (it waits up to 24 hours and stays paused meanwhile). A second message about an "
                          "expired Claude login may come from the new copy: this line is the answer to it, not `/login`.")
            elif not reminded and waited >= LOGIN_REMIND.total_seconds():
                reminded = True
                self.push("Reminder: AFClaude's new copy is still waiting for the sign-in. On the server run: " + self.login_line())
            self.sleep(LOGIN_POLL)

    def do_validate_b(self) -> None:
        self.validate("b")
        if self.mode == "rehearse":
            self.return_login()            # part of the rehearsal: one that can't give the login back has not passed

    def new_task_managers(self) -> List[str]:
        facts = self.new_db_facts()
        return [str(s) for s in (facts or {}).get("task_managers", [])]

    def do_continue_line(self) -> None:
        """The one-time start insert (not the hand-off: a run start injects none, and a cut hand-off loses notes first): per task-manager one
        audited record in the NEW database, `tasks.py start-insert add` (contract in docs/phase5e_plan.md §5: runner_state key
        `start_insert:<session>`, JSON {text, source, created_at, consumed_at}). Its consumer is a separate step: keepalive's start joins the text
        next to the inbox notes and marks it consumed. A task-manager-less new database is a failure: there would be nobody to tell."""
        line = self.continue_line()
        sids = self.new_task_managers()
        if self.apply and not sids:
            raise CutoverError("the new database has no task-manager session (a project's manager_session): there is nobody to give the one-off "
                               "line to, and the first continue would start without it")
        for sid in sids:
            argv, env = self.oneoff(True, self.start_insert_argv(sid), [self.run_mount("ro")])
            self.step(argv, f"writing the start insert of {sid[:8]}", timeout=STEP_LIMIT, env=env)
        self.state["continue_line"] = line

    def do_ready(self) -> None:
        self.tell_on_page(f"ready:{stamp(self.now())}", "AFClaude's new copy is ready: two steps for you",
                          f"AFClaude has moved to its new folders and is paused.\n\n1) In a terminal on the server, run this line and answer its few "
                          f"questions (no session starts before that):\n\n{SETUP_REST}\n\n2) Then start the work again with this line:\n\n"
                          f"{RESUME_NEW}")
        self.push(f"AFClaude's new copy is ready and paused. 1) Finish its setup at a terminal: `{SETUP_REST}` (a few questions; without it "
                  f"no session starts). 2) Resume it: `{self.resume_line(self.new_checkout())}`. To get the old copy back instead, run "
                  f"`{self.cmd_line('rollback')}` at a terminal before both steps.")

    # --- failure and the end --------------------------------------------------------------------------------------

    def cmd_line(self, sub: str) -> str:
        """The driver's command with the OLD checkout's absolute path (where the owner runs it; from elsewhere `--rundir` names the run folder)."""
        return f"python3 {os.path.join(self.old, 'tools', 'cutover_5e.py')} {sub}"

    def resume_line(self, checkout: str) -> str:
        """The command that lifts the pause of that checkout's install (the quickview only shows the pause: it has no button for it)."""
        return f"python3 {os.path.join(checkout, 'tasks.py')} automation resume"

    def failed(self, phase: str, reason: str) -> None:
        fenced = self.mode == "cutover" and (bool(self.state.get("fenced")) or (phase == FENCE_PHASE and self.safe_old_fenced()))
        if self.mode == "rehearse":
            where = "The rehearsal stopped; its bundle, password file and the restored copy are deleted again, the log stays."
            nxt = f"fix the cause (a merged change), then run `{self.cmd_line('rehearse --apply')}` again from scratch."
            try:
                self.return_login()        # before anything else: what follows can fail, and it empties the folder the login is in
            except Exception as e:  # noqa: BLE001 - named in the alert below (D-235); a login that is still in there stops the emptying
                where += f" The throwaway login: {e}."
            self.record_rehearsal(False)
            try:
                self.rehearsal_cleanup()
            except Exception as e:  # noqa: BLE001 - named in the alert below, never allowed to hide it (D-235)
                if self.login_out():
                    where = (f"The rehearsal stopped. The restored copy was NOT deleted, because the throwaway login is still in it ({e}). "
                             f"Don't empty {self.new_root} by hand: `{self.cmd_line('clean --apply')}` moves the login back first.")
                else:
                    where += (f" (the clean-up failed: {type(e).__name__}: {e}: delete the bundle and password file in {self.run_path(MOVE_DIR)} "
                              f"and empty {self.new_data} and {self.new_root} by hand)")
        elif phase == "pause":
            where = "The old install may NOT be paused; nothing was moved."
            nxt = f"check `python3 {os.path.join(self.old, 'tasks.py')} automation`, pause or resume as you see fit, then start again."
        elif fenced and phase == FENCE_PHASE:
            where = "The move itself stopped, and the old copy may be closed (fenced); the new copy was not started."
            nxt = (f"`{self.cmd_line('status')}` shows whether the old copy is closed. If it is, at a terminal `{self.cmd_line('rollback')}` opens "
                   "it again (a half-made move file is not continued by the driver: after the rollback start a new run); if it is not, resume the "
                   f"old copy (`python3 {os.path.join(self.old, 'tasks.py')} automation resume`) and start again.")
            self.state["fenced"] = True
        elif fenced:
            where = "The old copy is closed (fenced) and the new copy is not finished (paused)."
            nxt = (f"either `{self.cmd_line('cutover --apply --continue-run')}` after the cause is fixed, or, at a terminal and only before "
                   f"you resumed the new copy, `{self.cmd_line('rollback')}` to get the old copy back.")
            self.state["fenced"] = True
        else:
            where = "Nothing was moved: the old copy is paused by the driver (not closed)."
            nxt = (f"after looking at the cause, resume the old copy (`python3 {os.path.join(self.old, 'tasks.py')} automation resume`) or fix it "
                   "and start again.")
            self.delete_password()          # D-397: nothing was moved, so no move file needs it; the next attempt picks a new one
        self.state["failed"] = {"phase": phase, "reason": reason, "state": where, "next_step": nxt}
        self.phase_set(phase, "failed", reason)
        self.out(f"FAILED in {phase}: {reason}")
        self.out(f"  {where} Next: {nxt}")
        if self.apply:
            text = alert_text(reason, f". {where} Next: {nxt}")
            try:
                self.alert(f"5e cut-over failed in {phase}", text)
            except Exception as e:  # noqa: BLE001 - after the fence the old database refuses writes: said, and put where the next install reads it
                self.notes.append(f"the alert could not be written ({type(e).__name__}: {e})")
                self.out(f"!! the alert could not be written ({type(e).__name__}: {e}); it is in the state file, the log and the push")
            if self.state.get("fenced") and self.mode == "cutover":
                self.alert_new_install(f"5e cut-over failed in {phase}", text)
                self.tell_on_page(f"failed:{stamp(self.now())}", "AFClaude's move to its new folders stopped",
                                  f"It stopped at this step: {PHASE_TEXT[phase]}. AFClaude does not work until this is solved. The window the move "
                                  "was started in shows the cause and what to do next; the task-manager's alerts have the same text.")
        self.push(f"AFClaude's move to the new folders stopped at '{PHASE_TEXT[phase]}': {reason[:200]}. {where} What to do: {nxt}")

    def alert_new_install(self, subject: str, text: str) -> None:
        """After the fence the old install's alerts are closed: when the new database exists (the restore worked), the same alert goes into ITS
        alerts doc (a one-off `tasks.py doc append alerts` on the new side), so the owner sees it where AFClaude runs next. Not possible
        before the restore: the push and the state file carry it then."""
        try:
            if self.new_db_facts() is None:
                return
            argv, env = self.oneoff(True, ["tasks.py", "doc", "append", "--cutover", "--project", self.aff_name(), "alerts",
                                           f"- **{subject}**\n  {text[:ALERT_CHARS]}"])
            self.step(argv, "writing the alert into the new install", timeout=STEP_LIMIT, env=env)
        except Exception as e:  # noqa: BLE001 - the push and the state file still carry it; said, not swallowed
            self.out(f"!! the alert could not be written into the new install: {type(e).__name__}: {e}")

    def aff_name(self) -> str:
        p = self.aff_project()
        return str(p["name"]) if p else "AFClaude"

    def safe_old_fenced(self) -> bool:
        try:
            return self.old_fenced()
        except Exception:  # noqa: BLE001 - cannot tell: treat as fenced, the safe side (D-235)
            return True

    def record_rehearsal(self, passed: bool) -> None:
        if not self.apply:
            return
        old = self.rehearsals()
        head = str(self.state.get("version"))
        streak = (int(old.get("streak", 0)) + 1 if old.get("commit") == head else 1) if passed else 0
        cutover_5b.replace_file(self.run_path(REHEARSAL_FILE), json.dumps({"commit": head, "passed": passed, "streak": streak,
                                                                           "at": stamp(self.now())}, indent=2) + "\n")

    def finish(self) -> None:
        if self.mode == "rehearse":
            self.record_rehearsal(True)
            self.out("Dress rehearsal passed: the bundle, the password file and the target folders are deleted again; the result is recorded.")
            return
        self.state["finished"] = True
        self.save_state()
        self.out("Cut-over done: the new copy is ready and paused; the old copy stays closed.")
        self.out(f"  Before the resume, finish the new copy's setup (no session starts until then): {SETUP_REST}")
        for n in self.notes:
            self.out(f"  !! {n}")
        self.out("  Right after you resumed the new copy (from then on there is no way back to the old one), run this once on the server. It ends "
                 "the export of your default Claude folder (login, settings, memory notes) and AFClaude's access to the old folders; the "
                 f"conversations stay readable for the dashboard:\n  {self.narrow_line()}")
        self.out(f"  Move file: {self.state.get('bundle')} (holds the login if carried: delete it after the first good night, plan §3.9)")

    # --- status, rollback, clean -------------------------------------------------------------------------------

    def status(self) -> int:
        if not self.rundir:
            self.rundir = os.path.normpath(os.path.join(self.old_data(), RUN_NAME))
        self.log_path = os.path.join(self.rundir, LOG_FILE)
        st = self.load_state()
        if st is None:
            self.out(f"no cut-over run recorded in {self.rundir}")
            return 1
        passed = st.get("mode") == "rehearse" and (st.get("phases") or {}).get("cleanup", {}).get("status") == "done"
        self.out(f"run {st.get('run_id')} ({st.get('mode')}): " + ("passed" if passed else "finished" if st.get("finished") else "rolled back" if st.get("rolled_back") else "not finished"))
        for ph in (*PHASES, "cleanup"):
            rec = (st.get("phases") or {}).get(ph)
            if rec:
                self.out(f"  {ph:15} {rec['status']:8} {rec['at']} {rec.get('detail') or ''}")
        if st.get("failed"):
            f = st["failed"]
            self.out(f"FAILED in {f['phase']}: {f['reason']}\n  {f['state']} Next: {f['next_step']}")
        if RunLock(os.path.join(self.rundir, LOCK_FILE)).held_elsewhere():
            self.out("a run is going now")
        if os.path.isfile(self.log_path):
            with open(self.log_path, encoding="utf-8") as fh:
                tail = fh.read().splitlines()[-10:]
            self.out("log tail:\n  " + "\n  ".join(tail))
        return 0

    def resumed_reason(self) -> str:
        """Why the new install counts as used ('' = never): the state says so (a latch, set the first time this found a reason), automation is
        not paused or was resumed, the install was restored again since setup (its install_epoch moved: a later restore resets
        meta.restored_at, so the audit window below would be empty), or the audit log holds writes after the restore that are neither setup's
        (`install.*`, X3b's contract), the driver's own (`start_insert.*`), a pause, nor a runner's own upkeep: an owner answer, an inbox message, a
        task change are work the old copy lacks and a rollback would lose. A database that cannot be read raises (D-235)."""
        if self.state.get("resumed"):
            return f"it was found used earlier: {self.state['resumed']}"
        facts = self.new_db_facts()
        if facts is None:
            return ""
        why = ""
        rec = self.state.get("restore_record")
        want = rec.get("install_epoch") if isinstance(rec, dict) else None
        if facts.get("paused") is False:
            why = "automation was resumed"
        elif facts.get("resumed"):
            why = "automation was resumed once (and paused again)"
        elif want is not None and facts.get("install_epoch") != want:
            why = f"it was restored again since the setup (install epoch {facts.get('install_epoch')}, the setup recorded {want})"
        elif facts.get("writes"):
            why = "it has writes since the restore: " + ", ".join(sorted(set(facts["writes"]))[:8])
        elif facts.get("doc_imports"):
            changed = self.changed_doc_folders()
            if changed:
                why = "doc files were changed in its folders and imported: " + ", ".join(changed)
        return why

    def changed_doc_folders(self) -> List[str]:
        """The new checkouts whose doc files are not the ones the clone made (another commit checked out, or a doc file edited, new or ignored).
        An import from an unchanged checkout only took in what the old checkout has too: a rollback loses nothing. A folder git cannot read
        raises (D-235)."""
        changed: List[str] = []
        for p in self.cloned_projects():
            dest = os.path.join(self.new_root, str(p["slug"]))
            if self.git_out(dest, "rev-parse", "HEAD") != p["sha"] or self.git_out(dest, "status", "--porcelain", "--ignored", "--", *DOC_FILES):
                changed.append(str(p["slug"]))
        return changed

    def latch_resumed(self, why: str) -> None:
        """Remember in the state file that the new install was found used, so a later restore on it (which resets the audit window) cannot make
        it look unused again."""
        if why and self.state and not self.state.get("resumed") and os.path.isfile(self.run_path(STATE_FILE)):
            self.state["resumed"] = why
            cutover_5b.replace_file(self.run_path(STATE_FILE), json.dumps(self.state, indent=2, sort_keys=True, default=str) + "\n")

    def new_resumed(self) -> bool:
        return bool(self.resumed_reason())

    def new_side_running(self) -> List[str]:
        """The containers of the NEW side that run now: the driver's own named one-offs (`afclaude-cutover-5e-new-*`) and the services whose data
        mount is the new data folder (the new and the old services carry the same names). Read-only; a docker that cannot answer raises."""
        found: List[str] = []
        r = self.read(["docker", "ps", "--filter", f"name=^{TMUX_SESSION}-new-", "--format", "{{.Names}}"], timeout=60)
        if r.returncode != 0:
            raise CutoverError(f"`docker ps` failed (rc {r.returncode}): the containers of the new side cannot be listed")
        found += (r.stdout or "").split()
        for c in self.new_services():
            r = self.read(["docker", "inspect", "--format", "{{.State.Running}} {{range .Mounts}}{{.Source}} {{end}}", c], timeout=60)
            if r.returncode == 0:
                running, _, mounts = (r.stdout or "").strip().partition(" ")
                if running == "true" and os.path.normpath(self.new_data) in [os.path.normpath(m) for m in mounts.split()]:
                    found.append(c)
        return found

    def rollback(self) -> int:
        """§3.6: after the fence, while the new install was never resumed; the owner, at a terminal (D-383)."""
        try:
            self.derive()
            st = self.load_state()
            self.state = st or {}
            if not self.is_human_owner():
                raise CutoverError("rollback is refused here: only a human owner ends a move fence (D-383), from a plain shell, not from a "
                                   "Claude session or an agent")
            if not self.isatty():
                raise CutoverError("rollback is refused without a terminal: it needs you at a keyboard (D-383)")
            if not st or not self.old_fenced():
                raise CutoverError("nothing to roll back: the old install is not fenced")
            if RunLock(self.run_path(LOCK_FILE)).held_elsewhere():
                raise CutoverError("a cut-over run is going (for instance in its 24 hour wait for the sign-in): let it stop, or end it with "
                                   f"`tmux -S {self.run_path(TMUX_SOCKET)} kill-session -t {TMUX_SESSION}`, then run the rollback again (`status` "
                                   "shows where it is)")
            why = self.resumed_reason()
            if why:
                self.latch_resumed(why)
                raise CutoverError(f"the new install was resumed or used ({why}): it has work the old copy lacks, so there is no rollback; fix "
                                   f"forward (`{self.cmd_line('cutover --apply --continue-run')}`) or move again")
        except (CutoverError, OSError, sqlite3.Error) as e:
            self.out(f"rollback refused: {e}")
            return 1
        if self.ask("Roll back: the new copy is taken down and the OLD copy is opened again (unfenced). Type yes to do it: ").strip().lower() != "yes":
            self.out("rollback not confirmed: nothing changed")
            return 1
        self.apply = True
        self.log_path = os.path.join(self.rundir, LOG_FILE)
        self.unfence_started = False
        try:
            self.do_rollback()
        except UsedMeanwhile as e:
            self.alert("5e rollback refused", f"{e} Do not unfence the old copy; fix forward (`{self.cmd_line('cutover --apply --continue-run')}`) or "
                       "move again.")
            self.push("AFClaude was not rolled back: the new copy got new work while the rollback was asked for. The old copy stays closed; "
                      "follow the alert.")
            self.out(f"rollback refused: {e}")
            return 1
        except BaseException as e:  # noqa: BLE001 - a failed rollback is the loudest alert there is (D-235)
            if self.unfence_started:
                self.alert("5e rollback failed", f"{type(e).__name__}: {e}. The old copy may still be fenced and the new one down: run the "
                           f"steps of `{self.cmd_line('rollback')}` by hand (new services down, `backup.py unfence --new-server-not-running`, old "
                           "services up).")
                self.push(f"The rollback of AFClaude's move stopped: {e}. The old copy is probably still closed: follow the alert (it names the steps).")
            else:                               # nothing checked for use after the new services went: never send anyone to unfence
                self.alert("5e rollback failed", f"{type(e).__name__}: {e}. The old copy is still closed (its fence was not touched) and the new "
                           f"services may be down. Fix the cause and run `{self.cmd_line('rollback')}` again: it checks again whether the new "
                           "install was used. Do not unfence by hand.")
                self.push(f"The rollback of AFClaude's move stopped: {e}. The old copy is still closed: follow the alert.")
            self.out(f"ROLLBACK FAILED: {e}")
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            return 1
        return 0

    def mark_new_side_down(self) -> dict[str, Any]:
        """The rollback takes the new services away: the state file must stop saying they were started and validated (or finished), or a
        --continue-run would skip them and report a finished move with nothing running. -> what it said, for put_new_side_back."""
        phases = self.state.setdefault("phases", {})
        before: dict[str, Any] = {"finished": self.state.get("finished", False), "phases": {n: phases[n] for n in NEW_SIDE_PHASES if n in phases}}
        for n, rec in before["phases"].items():
            phases[n] = dict(rec, status="reset", at=stamp(self.now()), detail="the rollback took the new services down")
        self.state["finished"] = False
        self.save_state()
        return before

    def put_new_side_back(self, before: Mapping[str, Any]) -> None:
        """Services and quickview run again: the state says what it said before the rollback took them down."""
        self.state["phases"].update(before["phases"])
        self.state["finished"] = before["finished"]
        self.save_state()

    def refuse_if_used_meanwhile(self, before: Mapping[str, Any]) -> None:
        """The new services are gone, the fence still holds: look once more whether the new install was used (an answer, a resume or a
        message may have arrived since the check before the question). If so, start them again and refuse (UsedMeanwhile)."""
        why = self.resumed_reason()
        if not why:
            return
        self.latch_resumed(why)
        try:
            self.do_services_up()
        except (CutoverError, OSError, subprocess.SubprocessError) as e:
            up = (f"Starting the new copy again did NOT finish: {e}. After the cause is fixed, `{self.cmd_line('cutover --apply --continue-run')}` "
                  "starts what is missing (services and quickview).")
        else:
            self.put_new_side_back(before)
            up = "Its services and quickview were started again."
        raise UsedMeanwhile(f"the new install was used while the rollback was asked for ({why}): it has work the old copy lacks, so there "
                            f"is no rollback and the old copy stays closed. {up}")

    def do_rollback(self) -> None:
        before = self.mark_new_side_down()             # before the first removal: whatever fails from here on, they count as not started
        for c in self.new_services():
            self.out(f"  removing {c}")
            deploy.remove_container(c, run=self.run, project=deploy.compose_project())
        if os.path.isdir(self.new_checkout()):
            self.step(self.quickview_cmd(self.new_checkout(), "down"), "taking the new quickview down", timeout=STEP_LIMIT,
                      env={"AFCLAUDE_DATA": self.new_data})
        self.refuse_if_used_meanwhile(before)
        self.unfence_started = True
        argv, env = self.oneoff(False, ["backup.py", "unfence", "--new-server-not-running"])
        self.step(argv, "ending the move fence on the old database", timeout=STEP_LIMIT, env=env)
        self.step(self.compose(self.old, "up", "-d"), "starting the old services", timeout=BUILD_LIMIT, env=self.side_env(False))
        self.step(self.quickview_cmd(self.old, "up", "-d"), "starting the old quickview", timeout=STEP_LIMIT)
        names = [n for n in self.old_services() if not n.endswith("-mcp")] if not deploy.mcp_enabled() else self.old_services()
        log: List[str] = []
        if not deploy.wait_healthy(names, HEALTH_WAIT, state=lambda c: deploy.health_state(c, self.run), sleep=self.sleep, clock=self.clock,
                                   out=log.append):
            raise CutoverError("the old services are not healthy after the rollback: " + " ".join(log)[:300])
        for path in (self.run_path(PASSWORD_FILE), self.state.get("bundle")):
            if path and os.path.lexists(str(path)):
                os.unlink(str(path))
        self.state["rolled_back"] = True
        self.save_state()
        self.out("rolled back: the old copy runs again, automation is left paused for you to resume; the new folders stay for a look "
                 f"(`{self.cmd_line('clean --apply')}` empties them before the next attempt); the move file and its password are deleted")
        self.push("AFClaude is back on its old copy and paused. Resume it when you are ready: "
                  f"`{self.resume_line(self.old)}`. The new folders "
                  "are kept for a look until the next attempt.")

    def restored_files(self) -> dict[str, str]:
        """{path: sha256} of what the restore wrote under the new root (meta.restore_files of the new database); empty without a database."""
        import actions
        db = os.path.join(self.new_data, deploy.DB_NAME)
        if not os.path.exists(db):
            return {}
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            files = actions.restore_files(conn)
        finally:
            conn.close()
        return {os.path.join(self.new_root, n[len("root/"):]): sha for n, sha in files.items() if n.startswith("root/")}

    def only_restored(self, path: str, written_by_restore: Callable[[str], bool]) -> bool:
        """Is `path` a file the restore wrote, still as it wrote it, or a folder that holds such files and nothing else?"""
        if os.path.islink(path):
            return False
        if not os.path.isdir(path):
            return written_by_restore(path)
        names = os.listdir(path)
        return bool(names) and all(self.only_restored(os.path.join(path, n), written_by_restore) for n in names)

    def checkout_edits(self) -> List[str]:
        """What the new root holds that deleting it would lose. At its top only the cloned checkouts, AFClaude's Claude folder (the
        setup's) and what the restore wrote are expected: anything else is named, with git or without. In a checkout: another commit than
        the cloned one (checked out, on a branch or stashed) and every `git status` entry, untracked files included (git-ignored files made
        by hand there are not looked at). A file the restore wrote, still as it wrote it, is not work (the move file and the old install
        have it); one changed since is, ignored by git or not. A checkout that cannot be compared (no recorded commit, git failing) is
        named or raises: nothing is deleted unchecked (D-235)."""
        cloned = {str(p["slug"]): str(p["sha"]) for p in (self.state or {}).get("projects") or []}
        cache: List[dict[str, str]] = []

        def restored_here() -> dict[str, str]:
            if not cache:                                      # read only once something is there to compare
                cache.append(self.restored_files())
            return cache[0]

        def written_by_restore(path: str) -> bool:
            return path in restored_here() and os.path.isfile(path) and backup._sha256(path) == restored_here()[path]

        found: List[str] = []
        for name in sorted(os.listdir(self.new_root)) if os.path.isdir(self.new_root) else []:
            dest = os.path.join(self.new_root, name)
            folder = os.path.isdir(dest) and not os.path.islink(dest)
            if folder and name == workroot.CONFIG_SUBDIR:
                continue
            if not folder or name not in cloned:
                if folder and os.path.lexists(os.path.join(dest, ".git")):
                    found.append(f"{dest}: a git checkout this run has no record of cloning")
                elif not self.only_restored(dest, written_by_restore):
                    found.append(f"{dest}: not made by the clone, the restore or the setup")
                continue

            refs = self.git_out(dest, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/stash")
            if self.git_out(dest, "rev-parse", "HEAD") != cloned[name] or any(r.split()[0] != cloned[name] for r in refs.splitlines()):
                found.append(f"{dest}: a commit other than the cloned {cloned[name][:7]} (checked out, on a branch or stashed)")
            r = self.read(["git", "-C", dest, "status", "--porcelain", "-z", "--untracked-files=all"], env={"GIT_OPTIONAL_LOCKS": "0"})
            if r.returncode != 0:
                raise CutoverError(f"git status in {dest} failed: {(r.stderr or r.stdout).strip()[:200]}")
            entries = iter((r.stdout or "").split("\0"))
            seen = set()
            for e in entries:
                if len(e) < 4:
                    continue
                path = os.path.join(dest, e[3:])
                if "R" in e[:2] or "C" in e[:2]:
                    next(entries, None)                        # the original name of a rename or copy
                seen.add(path)
                if not written_by_restore(path):
                    found.append(f"{path} ({e[:2].strip()})")
            found += [f"{p} (changed since the restore)" for p in sorted(restored_here())
                      if p.startswith(dest + os.sep) and p not in seen and os.path.isfile(p) and not written_by_restore(p)]
        return found

    def clean(self) -> int:
        """Empty the two target folders (D-396: AFClaude may empty them) before another attempt: only those two (assert_targets: not the old data
        folder, checkout or working root, nothing the run was not given), never while a run goes or a container of the new side runs, never
        once this run's state reached the fence and was not rolled back (a finished cut-over included: the new folders are then the install that
        will run, the old one is closed for good), never while the old database is fenced, and never after the new install was resumed or
        used. A rolled-back run, or no cut-over at all, may be cleaned, unless the new root holds work the deletion would lose
        (checkout_edits)."""
        try:
            self.derive()
            self.state = self.load_state() or {}
            if RunLock(self.run_path(LOCK_FILE)).held_elsewhere():
                raise CutoverError("a cut-over run is going")
            if self.apply:
                self.recover_login()           # first: an interrupted rehearsal's login is not emptied away with its folder
                if self.login_out():
                    raise CutoverError("; ".join(self.problems))
                self.problems.clear()          # a login that is lost for good (said above) keeps nobody from emptying the folders
            elif self.login_out():
                self.out("the throwaway login of an interrupted rehearsal is in the folders: --apply moves it back first")
            st = self.state
            reached = (st.get("phases") or {}).get(FENCE_PHASE, {}).get("status") == "done" or bool(st.get("fenced"))
            if st and st.get("mode") != "rehearse" and reached and not st.get("rolled_back"):
                raise CutoverError("this cut-over reached the fence" + (" and finished" if st.get("finished") else " and did not finish") + ": the old "
                                   "install is closed and the new folders are the install that runs (or is being built). Only after a rollback "
                                   f"(`{self.cmd_line('rollback')}`) are they emptied")
            if self.old_fenced():
                raise CutoverError("the old database is fenced (a move was made): its new folders are not the driver's to empty; roll the move "
                                   f"back first (`{self.cmd_line('rollback')}`)")
            running = self.new_side_running()
            if running:
                raise CutoverError("a container of the new side runs (" + ", ".join(running) + "): nothing is emptied under it")
            why = self.resumed_reason()
            if why:
                if self.apply:
                    self.latch_resumed(why)
                raise CutoverError(f"the new install was resumed or used ({why}): its folders hold live work and are not emptied by the driver")
            self.assert_targets()
            edits = self.checkout_edits()
            if edits:
                raise CutoverError("the new folders hold work that emptying them would lose: " + "; ".join(edits[:10])
                                   + (f"; and {len(edits) - 10} more" if len(edits) > 10 else "") + ". Save it or remove it, then run clean again")
        except (CutoverError, OSError, ValueError, sqlite3.Error) as e:
            self.out(f"clean refused: {e}")
            return 1
        self.out(f"would empty {self.new_root} and {self.new_data} (the data folder keeps bridge/)" if not self.apply else "emptying the target folders")
        self.wipe_targets()
        return 0


PHASE_TEXT = {
    "preflight": "read-only checks", "pause": "pause the old install (nothing may start while sessions end)", "sessions_end": "wait for every AFClaude session to end",
    "move_file": "pause, drain, fence the old install and write the password-protected move file",
    "verify": "check the move file", "old_down": "old services and quickview down",
    "checkout": "clone the projects, venv, both .env files of the new checkout",
    "setup": "setup with the restore on the new install", "validate_a": "validation part A",
    "services_up": "start the new services (paused) and quickview", "login": "Claude sign-in of the new folder",
    "validate_b": "validation part B", "continue_line": "the one-off line for the task-manager", "ready": "tell the owner to resume",
    "cleanup": "delete the rehearsal's move file and password and empty the new folders again",
}


# the setup's steps after --stop-before services (login, trust, machine, time zone, finish) ask the owner; the launch gate refuses every session
# until `finish` is recorded. In the runner container: the only one with the host bridge
SETUP_REST = "docker exec -it afclaude-runner afclaude setup"
RESUME_NEW = "afclaude tasks automation resume"      # the same by the new install's own command: a notice may not name a script (D-345)

# what a PAUSED install's runners write on their own (seen in the live audit log); anything else a runner writes (`run.open` by the hook,
# `inbox.deliver`, `typed.record`, `handoff.consume`, `session.cleared`, `job.started`) is a trace of a session and counts as use
UPKEEP_ACTIONS = frozenset({"prompt.defaults_sync", "prompt_var.migrate", "backup.record", "backup.prune", "log.prune", "runner.prune",
                            "runner_state.save", "doc.append", "backup.problem_set", "backup.problem_clear", "masterkey.check", "notice.post_once",
                            "inbox.triage_hold", "refusal.followed"})    # refusal.import is a session's trace: it counts
DOC_FILES = ("PROGRESS.md", "GOALS.md", "EXCEPTIONS.md")     # what the runner's import reads from a project's folder (project_docs)
AUDIT_PAUSES = ("automation.set", "automation.set_project")     # after = {"value": bool, ...} (install-wide), {"paused": bool, ...} (one project)


def db_facts(db: str) -> dict[str, Any]:
    """From a database, read-only (a separate connection, never the app's own): the working root, the projects with a path, each project's
    task-manager session (manager_session), whether automation is paused (None when unset) and was ever resumed since the restore, the install
    epoch, and the audit actions written since the restore (`writes`: work a rollback would lose). Not counted: setup's own (`install.*`, X3b's
    contract: setup's writes after the restore are those only), the driver's (`start_insert.*`), a PAUSE (the real audit shape: `automation.set`
    after `{"value": true}`, `automation.set_project` after `{"paused": true}`: the runner pauses a failing install itself, D-235) and a runner's
    own upkeep (UPKEEP_ACTIONS by an actor `runner:*`: backups, prunes, prompt sync while the install sits paused; the traces of a session, such
    as `run.open` by the hook, count: the owner can start one by hand in the new folder without a resume). The runner's import of the doc files
    (`doc.sync` by runner:import) is only reported (`doc_imports`): whether it took in new work depends on the files, which the caller looks at.
    A database that cannot be read is an error (D-235)."""
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    except sqlite3.Error as e:
        raise CutoverError(f"{db} cannot be opened: {e}") from e
    try:
        def setting(key: str) -> Any:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return None if row is None else json.loads(row[0])
        try:
            projects = [{"name": n, "path": p} for n, p in conn.execute("SELECT name, path FROM projects WHERE path IS NOT NULL AND path != '' "
                                                                          "ORDER BY rank")]
            tms = [r[0] for r in conn.execute("SELECT manager_session FROM projects WHERE manager_session IS NOT NULL AND manager_session != ''")]
            paused = setting("automation_paused")
            plan = setting("claude_plan")
            writes: List[str] = []
            resumed = False
            doc_imports = 0
            row = conn.execute("SELECT value FROM meta WHERE key = 'restored_at'").fetchone()
            since = row[0] if row is not None and row[0] else ""      # no restore stamp: everything counts (the safe side)
            epoch_row = conn.execute("SELECT value FROM meta WHERE key = 'install_epoch'").fetchone()
            for action, actor, after in conn.execute("SELECT action, actor, after FROM audit_log WHERE ts > ? ORDER BY id", (since,)):
                if action.startswith(("install.", "start_insert.")):
                    continue
                if action in AUDIT_PAUSES:
                    try:
                        a = json.loads(after) if after else {}
                    except ValueError:
                        a = None
                    if isinstance(a, dict):
                        # `after` holds the CHANGED fields only: a pause that was already set (a new reason) has no flag at all
                        flag = a.get("value") if action == "automation.set" else a.get("paused")
                        resumed = resumed or flag is False
                        continue
                if str(actor).startswith("runner:") and action in UPKEEP_ACTIONS:
                    continue
                if actor == phone_push.ACTOR and action == "typed.record":      # an alert's phone message (its own helper session)
                    continue
                if actor == "runner:import" and action == "doc.sync":
                    doc_imports += 1
                    continue
                writes.append(action)
        except sqlite3.Error as e:
            raise CutoverError(f"{db} could not be read for the 'used' check ({type(e).__name__}: {e}): it is not taken for unused") from e
        epoch: Any = None
        if epoch_row is not None and epoch_row[0] not in (None, ""):
            try:
                epoch = int(json.loads(epoch_row[0]))
            except (ValueError, TypeError):
                epoch = str(epoch_row[0])
        return {"working_root": setting("working_root"), "projects": projects, "task_managers": tms,
                "paused": None if paused is None else bool(paused), "resumed": resumed, "install_epoch": epoch, "writes": writes,
                "doc_imports": doc_imports, "claude_plan": plan}
    finally:
        conn.close()


def proposed_plan(value: Any) -> Optional[str]:
    """The old database's `claude_plan` when it is a real plan (`unset` and an absent row are no answer)."""
    return value if isinstance(value, str) and value in plans.CHOICES else None


def save_answers(rundir: str, **new: Any) -> dict[str, Any]:
    """`plan --save`: the owner's recorded answers (X0's credentials verdict, the confirmed selection) into the run folder."""
    os.makedirs(rundir, mode=0o700, exist_ok=True)
    path = os.path.join(rundir, ANSWERS_FILE)
    doc: dict[str, Any] = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    doc.update({k: v for k, v in new.items() if v is not None})
    cutover_5b.replace_file(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return doc


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="The phase 5e cut-over to new folders on this host (dry-run unless --apply).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "preflight", "rehearse", "cutover", "status", "rollback", "clean"):
        p = sub.add_parser(name)
        p.add_argument("--new-data", default=None, help="the new data folder (default: the recorded one, else AFClaude-data next to the workspace folder, D-396)")
        p.add_argument("--new-root", default=None, help="the new working folder (default: the recorded one, else AFClaude-work next to the workspace folder)")
        p.add_argument("--rundir", default=None, help="the run folder (state file, log, move file; default: cutover-5e inside the old data folder)")
        p.add_argument("--task-manager", default=None, help="the session id of the task-manager that starts the driver (default: $CLAUDE_CODE_SESSION_ID)")
        if name in ("rehearse", "cutover", "clean"):
            p.add_argument("--apply", action="store_true", help="do it (the default prints the preflight and the steps only)")
        if name in ("rehearse", "cutover"):
            p.add_argument("--foreground", action="store_true", help="run here instead of detached in tmux on the private socket")
            p.add_argument("--continue-run", action="store_true", help="continue a run that failed after the fence at its first unfinished phase")
        if name == "plan":
            p.add_argument("--save", action="store_true", help="record the answers below in the run folder")
            p.add_argument("--credentials", choices=CREDENTIALS, default=None, help="X0's verdict: carry the Claude login in the move file, or none")
            p.add_argument("--claude-plan", choices=plans.CHOICES, default=None, help="the owner's Claude plan (D-229); default: the old database's "
                           "setting when it has one, else required")
            p.add_argument("--selection-digest", default=None, help="the digest of the selection the owner confirmed")
            p.add_argument("--selection-file", default=None, help="the confirmed selection summary (a JSON file whose digest must equal --selection-digest)")
            p.add_argument("--x0-throwaway-dir", default=None, help="X0 part 2's throwaway Claude folder (kept signed in and idle): a REHEARSAL moves "
                           "its login into its own Claude folder and back (never the owner's or AFClaude's login)")
            p.add_argument("--x0-login-copy", choices=("safe", "unsafe"), default=None, help="X0 part 2's verdict: two folders can (safe) or can't "
                           "(unsafe) share one login; `unsafe` refuses a cut-over that carries the login")
    a = ap.parse_args(argv)
    mode = "rehearse" if a.cmd == "rehearse" else "cutover"
    c = Cutover(subprocess.run, apply=bool(getattr(a, "apply", False)), mode=mode, new_root=a.new_root, new_data=a.new_data, rundir=a.rundir,
                task_manager=a.task_manager)
    if a.cmd == "status":
        return c.status()
    if a.cmd == "rollback":
        return c.rollback()
    if a.cmd == "clean":
        return c.clean()
    if a.cmd == "plan":
        try:
            c.derive()
        except CutoverError as e:
            print(f"plan refused: {e}")
            return 1
        if a.save:
            plan = a.claude_plan or c.answers().get("claude_plan") or proposed_plan(c.facts.get("claude_plan"))
            if plan is None:
                print("plan refused: no Claude plan (D-229): the old database has none set and none was given: `plan --save --claude-plan "
                      + "|".join(plans.CHOICES) + "` (the owner's plan; nothing is defaulted, the old database is not changed)")
                return 1
            save_answers(c.rundir, claude_plan=plan, credentials=a.credentials, selection_digest=a.selection_digest, selection_file=a.selection_file,
                         x0_login_copy=a.x0_login_copy, x0_throwaway_dir=a.x0_throwaway_dir, new_data=a.new_data, new_root=a.new_root)
        d, w = derive_folders(str(c.facts["working_root"]))
        c.out(f"new data folder {c.new_data}\nnew working folder {c.new_root}\nclaude config dir {c.config_dir()}\nrun folder {c.rundir}")
        c.out(f"D-396 names {d} and {w}; the preflight needs the two folders you chose recorded: plan --save --new-data DIR --new-root DIR (D-187)")
        gone = c.unmakeable()
        if gone:
            c.out(f"the owner's folder line (once, before the install line; this user cannot make folders there):\n  {c.folder_line(gone)}")
        if not c.mcp_configured():
            c.out("not ready: docker/.env lacks COMPOSE_PROFILES=mcp (AFClaude's step, with a deploy, before the MCP line and the dress rehearsal)")
        c.out(f"the owner's install line (once, before the dress rehearsal; complete as it is, the rest is taken from the install that is there):\n  {c.install_line()}")
        c.out("after it host.json lists the workspace folder and the new one, the old and the new data folder and checkout, and the container can read "
              "your whole default Claude folder, login included: the move needs it. The conversations stay readable for the dashboard; the rest (login, settings, "
              "memory notes) closes by itself 14 days after the install, or with the narrowing "
              f"line right after the move: {c.narrow_line()}")
        c.out("answers recorded: " + json.dumps(c.answers(), sort_keys=True))
        c.out(f"disk: peak about {PEAK_BYTES / 1024 ** 3:.0f} GB on the volume of the new folders; the old folders stay untouched")
        return 0
    if a.cmd == "preflight":
        return 0 if c.preflight() else 1
    return c.go(continue_run=a.continue_run, foreground=a.foreground)


if __name__ == "__main__":
    sys.exit(main())
