#!/usr/bin/env python3
"""The phase 5e cut-over of this install to new folders on the SAME host (docs/phase5e_plan.md §3.4, §3.6, §5 E4; D-396, D-397,
D-381, D-375, D-379, D-380, D-383, D-173, D-165, D-161, D-187, D-338, D-399/D-309, D-345/D-347, D-234/D-235). A checked driver, DRY-RUN
by default, modelled on tools/cutover_5b.py:

    python3 tools/cutover_5e.py plan [--save ...]      the folders, the owner's recorded answers, the host.json install line, disk
    python3 tools/cutover_5e.py preflight              read-only checks; any failure is exit 1 and nothing is touched
    python3 tools/cutover_5e.py rehearse [--apply]     E6: no fence, no session end, no services: bundle -> clone -> restore -> setup
                                                       -> validation A, then the target folders emptied again
    python3 tools/cutover_5e.py cutover [--apply]      without --apply: the preflight and every step. With it: detached in its own
                                                       tmux session on a PRIVATE socket (--foreground runs it here); a second --apply
                                                       is refused while one runs (flock) or its tmux session exists
    python3 tools/cutover_5e.py status                 the state file and the tail of the log
    python3 tools/cutover_5e.py rollback               after the fence while the new install was never resumed: owner, at a terminal

The two new folders are derived at run time from the live working root (never a baked-in host path): `AFClaude-data` and `AFClaude-work`
next to the workspace folder (D-396); the run folder `AFClaude-cutover` next to them holds the state file, the log, the move file and the
private password file (D-397: picked here, kept only until the restore worked, then deleted; never in argv, env or logs).

Phases (state file, in order): preflight, sessions_end, move_file (the fence is placed in here), verify, old_down, checkout, restore, setup,
validate_a, services_up, login, validate_b, continue_line, ready. Before the fence a failure leaves the old install PAUSED with nothing moved;
after it the old install stays FENCED and the new one paused (nothing is undone by the driver itself: the next step is `cutover --apply
--continue-run` or the owner's `rollback`). Only a human owner unfences (D-383). Every failure is an alert plus a push in plain words naming
the state and the next step (D-345): the driver outlives the task-manager that started it and has nobody else to tell (D-399).

A dry-run runs only read-only commands (`is_read_only`, `Cutover.read` refuses the rest: tested). Every docker, compose, git, tmux and claude
call goes through ONE injectable runner (`Cutover.run`, no default); tests stub it.

Interfaces of steps not merged yet are STUBBED and checked in the preflight by `missing_interfaces()` (the cut-over refuses until they
exist, D-235): `afclaude setup --answers FILE --until provision` (X3), `backup.py restore --working-root` (X5), `afclaude validate --part a|b`
(X6), host.json `data_dirs` and the installer's `--add-root/--add-data/--add-config-dir` (E3, plan §3.3).
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import glob
import io
import json
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, List, Mapping, Optional, Sequence

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bundle_crypt  # noqa: E402  (D-397: the password and its private file)
import cutover_5b  # noqa: E402  (the read-only whitelist, atomic file writes and .env edits: one implementation)
import deploy  # noqa: E402
import identity  # noqa: E402
import schedule  # noqa: E402
import workroot  # noqa: E402

Run = Callable[..., "subprocess.CompletedProcess[str]"]

DATA_NAME = "AFClaude-data"            # D-396, next to the workspace folder
WORK_NAME = "AFClaude-work"
RUN_NAME = "AFClaude-cutover"          # state file, log, move file, password file (a third folder: flagged to the owner)
STATE_FILE = "state.json"
LOG_FILE = "cutover.log"
LOCK_FILE = "run.lock"
REHEARSAL_FILE = "rehearsal.json"
ANSWERS_FILE = "answers.json"          # the owner's recorded answers (plan --save)
SETUP_ANSWERS = "setup-answers.json"
PASSWORD_FILE = "move.pw"
MOVE_DIR = "move"
TMUX_SOCKET = "tmux.sock"
TMUX_SESSION = "afclaude-cutover-5e"
CONTAINER_RUN = "/cutover"             # where the run folder is mounted in a one-off container
CONTAINER_DATA = "/app/data"
SERVICE = "afclaude-runner"
GUARD = timedelta(minutes=60)          # as cutover_5b: no session-window start within this of now
SESSIONS_WAIT = timedelta(minutes=15)  # §3.4 step 2
LOGIN_WAIT = timedelta(hours=24)       # §3.4 step 7
LOGIN_REMIND = timedelta(hours=12)
LOGIN_POLL = 60.0
HEALTH_WAIT = timedelta(minutes=6)
PEAK_BYTES = 6 * 1024 ** 3             # §3.9
REHEARSALS_NEEDED = 2                  # §4: E6 passed twice in a row on this commit
MOVE_LIMIT = 3600
RESTORE_LIMIT = 3600
STEP_LIMIT = 900
BUILD_LIMIT = 1800
VENV_LIMIT = 1200
CHECK_LIMIT = 300
PHASES = ("preflight", "sessions_end", "move_file", "verify", "old_down", "checkout", "restore", "setup", "validate_a",
          "services_up", "login", "validate_b", "continue_line", "ready")
REHEARSAL_PHASES = ("preflight", "move_file", "verify", "checkout", "restore", "setup", "validate_a")
FENCE_PHASE = "move_file"
CREDENTIALS = ("carry", "none")        # X0's verdict, recorded with `plan --save` (§3.2: --no-credentials is D-174's untick)
KIT_COMMANDS = ("kit-version", "host-config get")
ENV_KEYS_NEW = ("AFCLAUDE_HOST_REPO", "AFCLAUDE_DATA", "AFCLAUDE_READERS", "AFCLAUDE_LAYOUT", "AFCLAUDE_SCHEDULER")
INTERFACES = (          # (what, file, text that shows it exists, the step that builds it)
    ("`afclaude setup --answers FILE` (non-interactive setup)", "setup_cli.py", "--answers", "X3"),
    ("`backup.py restore --working-root` (the Claude part's path-map restore)", "backup.py", "--working-root", "X5"),
    ("`afclaude validate --part a|b` (post-restore validation)", "afclaude.py", "validate", "X6"),
    ("the installer's `--add-data` (host.json data_dirs)", "docker/install_host_bridge.sh", "--add-data", "E3"),
)


class CutoverError(RuntimeError):
    """A phase failed: the driver records it, alerts, pushes and stops (D-235)."""


def is_read_only(argv: List[str], env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether a call only reads (all a dry-run may run): cutover_5b's docker/compose/`git rev-parse`, and here also `git status`,
    `for-each-ref`, `worktree list`, `remote get-url`, `claude auth status`, `tmux -S SOCK has-session`, and the installed host
    kit's `kit-version` / `host-config get` (env SSH_ORIGINAL_COMMAND, as sshd runs it)."""
    if argv[:1] == ["git"]:
        if len(argv) >= 4 and argv[1] == "-C":
            sub = argv[3:]
            if sub[0] in ("rev-parse", "status", "for-each-ref"):
                return True
            return sub[:2] in (["worktree", "list"], ["remote", "get-url"])
        return False
    if argv[:3] == ["claude", "auth", "status"]:
        return len(argv) == 3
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
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise CutoverError(f"a cut-over run is already going (it holds {self.path}): `status` shows where it is; a second "
                               "--apply is refused")
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self.fd = fd

    def held_elsewhere(self) -> bool:
        if not os.path.exists(self.path):
            return False
        fd = os.open(self.path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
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


def derive_folders(working_root: str) -> "tuple[str, str, str]":
    """(new data folder, new working root, run folder), next to the workspace folder (D-396): derived, never baked in."""
    parent = os.path.dirname(os.path.normpath(working_root))
    return (os.path.join(parent, DATA_NAME), os.path.join(parent, WORK_NAME), os.path.join(parent, RUN_NAME))


def env_text_for(old_text: str, flips: Mapping[str, str]) -> str:
    """An install's .env text carried over with the flipped keys replaced (cutover_5b's editor, this driver's marker)."""
    return cutover_5b.set_env_lines(old_text, flips).replace("# phase 5b K7 cut-over (tools/cutover_5b.py)",
                                                               "# phase 5e cut-over (tools/cutover_5e.py)")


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
                 old_checkout: str = HERE,
                 isatty: Callable[[], bool] = lambda: sys.stdin.isatty() and sys.stdout.isatty(),
                 ask: Callable[[str], str] = input):
        if mode not in ("cutover", "rehearse"):
            raise ValueError(f"mode {mode!r}")
        self.run = run
        self.apply = apply
        self.mode = mode
        self.out_fn = out
        self.alert = alert
        self.push_fn = push
        self.sleep = sleep
        self.clock = clock
        self.now = now
        self.environ = dict(os.environ if environ is None else environ)
        self.task_manager = task_manager if task_manager is not None else self.environ.get("CLAUDE_CODE_SESSION_ID")
        self.old = os.path.abspath(old_checkout)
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

    def out(self, text: str) -> None:
        self.out_fn(text)
        if self.log_path and self.apply and os.path.isdir(os.path.dirname(self.log_path)):
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"{stamp(self.now())} {text}\n")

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
            raise CutoverError(f"`{self.render(argv)}` did not finish within {timeout} s")
        except OSError as e:
            raise CutoverError(f"`{self.render(argv)}`: {e}")
        if r.stdout or r.stderr:
            self.out("      " + ((r.stdout or "") + (r.stderr or "")).strip().replace("\n", "\n      ")[:2000])
        return r

    def step(self, argv: List[str], what: str, *, timeout: int, env: Optional[Mapping[str, str]] = None,
             cwd: Optional[str] = None) -> "Optional[subprocess.CompletedProcess[str]]":
        r = self.act(argv, timeout=timeout, env=env, cwd=cwd)
        if r is not None and r.returncode != 0:
            raise CutoverError(f"{what} failed (rc {r.returncode}): `{self.render(argv)}`: {((r.stderr or r.stdout) or '').strip()[:300]}")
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
        return deploy.check_host_kit("services")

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
        """The AFClaude tmux sessions alive now (move.live_sessions on the old database: a bridge that cannot answer is an error)."""
        import move
        import store
        conn = store.connect(os.path.join(self.old_data(), deploy.DB_NAME))
        try:
            return list(move.live_sessions(conn))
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
        return not identity.in_claude_session(self.environ)

    def push(self, text: str) -> None:
        """A milestone to the owner in plain words (D-345). A failed push is noted, never swallowed and never a reason to stop a move
        that is half done (the alert path tells the owner too)."""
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
        if isinstance(res, str) and res.startswith("push failed"):
            self.notes.append(res)
            self.out(f"!! {res}")

    def missing_interfaces(self) -> List[str]:
        """The stubbed interfaces of steps not merged yet (INTERFACES): each one is named with the step that builds it."""
        missing = []
        for what, rel, needle, step in INTERFACES:
            try:
                with open(os.path.join(self.old, rel), encoding="utf-8") as fh:
                    present = needle in fh.read()
            except OSError:
                present = False
            if not present:
                missing.append(f"{what}: not in this checkout yet ({step})")
        return missing

    # --- paths -----------------------------------------------------------------------------------------------------

    def config_dir(self) -> str:
        return workroot.afclaude_config_dir(self.new_root)

    def projects(self) -> List[dict[str, Any]]:
        return list(self.facts.get("projects", []))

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
        """`docker compose run --rm --no-deps --entrypoint python3 afclaude-runner <argv>` on the OLD or the NEW side: a one-off container
        of the image on that side's data folder, with the run folder mounted (the move file, the private password file)."""
        checkout = self.new_checkout() if new else self.old
        vols: List[str] = []
        for host_path, cont_path, mode in mounts:
            vols += ["-v", f"{host_path}:{cont_path}:{mode}"]
        return (self.compose(checkout, "run", "--rm", "--no-deps", "--entrypoint", "python3", *vols, SERVICE, *argv), self.side_env(new))

    def run_mount(self, mode: str) -> "tuple[str, str, str]":
        return (self.rundir, CONTAINER_RUN, mode)

    def move_argv(self) -> List[str]:
        ans = self.state.get("answers") or {}
        argv = ["backup.py", "create"]
        if self.mode == "rehearse":
            return argv + ["--out", f"{CONTAINER_RUN}/{MOVE_DIR}", "--with-wal-archive"]      # stub: E6's copy instead of --move
        argv += ["--move", "--out", f"{CONTAINER_RUN}/{MOVE_DIR}", "--undo-history", "take", "--with-claude",
                 "--password-file", f"{CONTAINER_RUN}/{PASSWORD_FILE}", "--destination", self.new_data]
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

    def restore_argv(self) -> List[str]:
        return ["backup.py", "restore", self.bundle_in_container(), "--into", CONTAINER_DATA, *self.pw_args(), "--working-root", self.new_root]

    def pw_args(self) -> List[str]:
        """The password file's CONTAINER path (never the password): a rehearsal's copy is a plain bundle, a move file is always protected."""
        return ["--password-file", f"{CONTAINER_RUN}/{PASSWORD_FILE}"] if self.mode == "cutover" else []

    def setup_argv(self) -> List[str]:
        return ["afclaude.py", "setup", "--answers", f"{CONTAINER_RUN}/{SETUP_ANSWERS}", "--until", "provision"]

    def validate_argv(self, part: str) -> List[str]:
        return ["afclaude.py", "validate", "--part", part]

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
        return ("docker/install_host_bridge.sh " + f"--add-root {shlex.quote(self.new_root)} --add-data {shlex.quote(self.new_data)} "
                f"--add-config-dir afc={shlex.quote(self.config_dir())}   (keeps the other keys, E3; add the --from and --bin you gave it "
                "before; the roots then are the workspace folder and the new one, the data folders the old and the new)")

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
        d, w, r = derive_folders(root)
        self.new_data = self.new_data or d
        self.new_root = self.new_root or w
        self.rundir = self.rundir or r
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
        self.check_interfaces()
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
        self.check_disk()
        good, why = self.captured(self.guard_ok)
        (self.ok if good else self.fail)("session-window start guard", why or f"no start within {GUARD.total_seconds() / 60:.0f} min")
        self.check_host_json()
        self.check_code()
        self.check_projects()
        if self.mode == "cutover":
            self.check_sessions()
            self.check_answers()
        self.check_rehearsal()
        return not self.problems

    def check_paths(self) -> None:
        root, old_root = self.new_root, str(self.facts["working_root"])
        for what, p in (("new working folder", root), ("new data folder", self.new_data), ("run folder", self.rundir)):
            if not os.path.isabs(p):
                self.fail(what, f"{p!r} is not an absolute path")
        if inside(root, old_root) or inside(old_root, root):
            self.fail("new working folder", f"{root} and the old working folder {old_root} contain one another: the old folder's "
                      "CLAUDE.md would restrict every AFClaude session below it (5d §3.7); choose a folder next to it")
        for what, p in (("new data folder", self.new_data), ("run folder", self.rundir)):
            if inside(p, old_root):
                self.fail(what, f"{p} is inside the old working folder {old_root}")
            for other, q in (("old checkout", self.old), ("old data folder", self.old_data())):
                if inside(p, q) or inside(q, p):
                    self.fail(what, f"{p} and the {other} {q} contain one another")
        for a, b, na, nb in ((root, self.new_data, "working", "data"), (root, self.rundir, "working", "run"),
                             (self.new_data, self.rundir, "data", "run")):
            if inside(a, b) or inside(b, a):
                self.fail("folders", f"the new {na} folder and the {nb} folder contain one another")
        if inside(root, self.old) or inside(self.old, root):
            self.fail("new working folder", f"{root} and the old checkout {self.old} contain one another")
        if not self.problems:
            self.ok("folders", f"{self.new_data} (data), {root} (working), {self.rundir} (run); none inside the old folders")

    def check_interfaces(self) -> None:
        missing = self.missing_interfaces()
        if missing:
            for m in missing:
                self.fail("interface", m)
        else:
            self.ok("interfaces", "setup --answers, restore --working-root, validate, the installer's --add-data are all there")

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

    def check_disk(self) -> None:
        for p in (self.new_data, self.new_root):
            if self.on_system_disk(p):
                self.fail("disk", f"{p} is on the system disk: the new folders go on the volume AFClaude uses today (D-396)")
        free = self.disk_free(self.new_data)
        if free < PEAK_BYTES:
            self.fail("disk", f"{free / 1024 ** 3:.1f} GB free for the new folders, the peak needs about {PEAK_BYTES / 1024 ** 3:.0f} GB (§3.9)")
        else:
            self.ok("disk", f"{free / 1024 ** 3:.1f} GB free, peak about {PEAK_BYTES / 1024 ** 3:.0f} GB, not the system disk")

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
        if os.path.normpath(self.old_data()) not in datas:
            lack.append(f"the old data folder {self.old_data()}")
        if lack:
            self.fail("host.json", "does not list " + ", ".join(lack) + f". Only the owner's installer writes it (D-338): {self.install_line()}")
        else:
            self.ok("host.json", "lists the new root, data folder and config dir beside the old ones")

    def git_out(self, path: str, *args: str) -> str:
        r = self.read(["git", "-C", path, *args])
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
                for line in self.git_out(path, "for-each-ref", "--no-merged=HEAD", "--format=%(refname:short) %(upstream:short) %(upstream:track)",
                                         "refs/heads").splitlines():
                    parts = line.split(None, 2)
                    if len(parts) < 2 or (len(parts) == 3 and "ahead" in parts[2]):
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
            self.fail("sessions", "AFClaude session(s) still running besides the task-manager that starts the driver: "
                      + ", ".join(f"{s['kind']} {s['tmux']}" for s in live))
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

    def check_answers(self) -> None:
        ans = self.answers()
        self.state["answers"] = ans
        if ans.get("credentials") not in CREDENTIALS:
            self.fail("credentials", f"X0's verdict is not recorded: `cutover_5e.py plan --save --credentials {'|'.join(CREDENTIALS)}`")
        sel = ans.get("selection_file")
        if not ans.get("selection_digest") and not sel:
            self.fail("selection", "the owner's confirmed selection is not recorded: `plan --save --selection-digest D` or `--selection-file F` (§3.2)")
        elif sel and not os.path.isfile(str(sel)):
            self.fail("selection", f"{sel} is not a file")
        if not self.problems or all(not p.startswith(("credentials", "selection")) for p in self.problems):
            self.ok("answers", f"credentials: {ans.get('credentials')}; the confirmed selection is recorded")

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

    def plan_sessions_end(self) -> None:
        self.out(f"    waits up to {SESSIONS_WAIT.seconds // 60} min for every AFClaude tmux session to be gone (the starting task-manager "
                 "ends its own after writing its hand-off and pushing); a review or request session gets one save prompt; still alive: abort before the fence")

    def plan_move_file(self) -> None:
        if self.mode == "cutover":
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
        self.cmd([sys.executable, "-m", "venv", os.path.join(self.new_checkout(), ".venv")])
        self.out(f"    writes {self.new_env_file()} (the old one's lines, AFCLAUDE_DATA/AFCLAUDE_HOST_REPO/AFCLAUDE_READERS=bridge flipped) and "
                 f"{os.path.join(self.new_checkout(), 'quickview', '.env')} (AFCLAUDE_DATA)")

    def plan_restore(self) -> None:
        self.cmd(*self.oneoff(True, self.restore_argv() if self.state.get("bundle") else ["backup.py", "restore", "<move file>", "--into", CONTAINER_DATA,
                                                                                         *self.pw_args(), "--working-root", self.new_root],
                              [self.run_mount("ro")]))

    def plan_setup(self) -> None:
        self.cmd(*self.oneoff(True, self.setup_argv(), [self.run_mount("ro")]))
        if self.mode == "cutover":
            self.out(f"    then the password file {self.run_path(PASSWORD_FILE)} is deleted (D-397)")

    def plan_validate_a(self) -> None:
        self.cmd(*self.oneoff(True, self.validate_argv("a"), [self.run_mount("ro")]))
        if self.mode == "rehearse":
            self.out("    then the target folders are emptied again (the data folder keeps its bridge/ key copy) and the result is recorded")

    def plan_services_up(self) -> None:
        self.cmd([os.path.join(self.new_checkout(), ".venv", "bin", "python"), os.path.join(self.new_checkout(), "tools", "deploy.py")])
        self.cmd(self.quickview_cmd(self.new_checkout(), "up", "-d"), {"AFCLAUDE_DATA": self.new_data})

    def plan_login(self) -> None:
        self.out("    carried credentials: straight on; otherwise one push with the sign-in line, then `claude auth status` is polled "
                 f"(up to {LOGIN_WAIT.total_seconds() / 3600:.0f} h, one reminder; the install stays paused)")
        self.out(f"    sign-in line: {self.login_line()}")

    def plan_validate_b(self) -> None:
        self.cmd(*self.oneoff(True, self.validate_argv("b"), [self.run_mount("ro")]))

    def plan_continue_line(self) -> None:
        self.out(f"    the one-off line is appended to each task-manager's latest hand-off (notes) in the new database: {self.continue_line()}")

    def plan_ready(self) -> None:
        self.out("    push: ready, resume (one tap on the quickview or `automation resume`); the runner's next start resumes the task-manager")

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
            cmd = [sys.executable, os.path.abspath(__file__), self.mode, "--apply", "--foreground", "--new-data", self.new_data,
                   "--new-root", self.new_root, "--rundir", self.rundir]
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
            return self.run_phases(continue_run)
        finally:
            lock.release()

    def begin_state(self, continue_run: bool) -> None:
        old = self.load_state()
        if continue_run:
            if not old or not (old.get("phases") or {}).get(FENCE_PHASE, {}).get("status") == "done" or old.get("rolled_back"):
                raise CutoverError("--continue-run needs a run whose move file was made and that was not rolled back: start a new one without it")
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
        self.push(f"AFClaude is moving to its new folders now ({self.mode}). Nothing is needed from you until a message says so.")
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

    def do_sessions_end(self) -> None:
        """§3.4 step 2: every AFClaude tmux session must be gone (the starting task-manager ends its own right after it started the driver);
        a review or request session still alive gets the save prompt once; still alive after the wait: abort before the fence."""
        deadline = self.clock() + SESSIONS_WAIT.total_seconds()
        prompted = False
        while True:
            rows = self.live_sessions()
            if not rows:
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

    def make_password(self) -> None:
        path = self.run_path(PASSWORD_FILE)
        if os.path.lexists(path):
            raise CutoverError(f"{path} exists already: an earlier run left its password file (the move file it protects: {self.run_path(MOVE_DIR)})")
        bundle_crypt.write_password_file(path, bundle_crypt.new_password())

    def do_move_file(self) -> None:
        if self.mode == "cutover":
            self.make_password()
        before = set(glob.glob(self.run_path(MOVE_DIR, "afclaude-*")))
        argv, env = self.oneoff(False, self.move_argv(), [self.run_mount("rw")])
        self.step(argv, "the move (pause, drain, fence, the bundle)", timeout=MOVE_LIMIT, env=env)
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
        for p in self.projects():
            dest = os.path.join(self.new_root, p["slug"])
            self.step(["git", "clone", "--branch", p["branch"], p["remote"], dest], f"cloning {p['name']}", timeout=STEP_LIMIT)
            got = self.git_out(dest, "rev-parse", "HEAD") if self.apply else p["sha"]
            if got != p["sha"]:
                raise CutoverError(f"the clone of {p['name']} is at {got[:7]}, the old checkout was at {p['sha'][:7]}: push or fix the remote")
        co = self.new_checkout()
        self.step(["git", "-C", co, "config", "core.hooksPath", ".githooks"], "setting core.hooksPath", timeout=60)
        self.step([sys.executable, "-m", "venv", os.path.join(co, ".venv")], "making the venv", timeout=VENV_LIMIT)
        self.step([os.path.join(co, ".venv", "bin", "pip"), "install", "-q", "-r", os.path.join(co, "requirements-dev.txt"), "-r",
                   os.path.join(co, "requirements-dashboard.txt")], "installing the venv's requirements", timeout=VENV_LIMIT)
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
        ans = self.state.get("answers") or {}
        return json.dumps({"data_dir": CONTAINER_DATA, "mode": "restore", "bundle": self.bundle_in_container(),
                           "password_file": f"{CONTAINER_RUN}/{PASSWORD_FILE}" if self.mode == "cutover" else None, "working_root": self.new_root,
                           "claude_config_mode": "separate", "claude_plan": "carried", "time_zone": "carried",
                           "credentials": ans.get("credentials")}, indent=2, sort_keys=True) + "\n"

    def do_restore(self) -> None:
        argv, env = self.oneoff(True, self.restore_argv(), [self.run_mount("ro")])
        self.step(argv, "the restore into the new folders", timeout=RESTORE_LIMIT, env=env)
        self.state["last_detail"] = "restored (paused, D-173)"

    def do_setup(self) -> None:
        if self.apply:
            cutover_5b.replace_file(self.run_path(SETUP_ANSWERS), self.setup_answers_text())
        argv, env = self.oneoff(True, self.setup_argv(), [self.run_mount("ro")])
        self.step(argv, "the setup steps on the new install", timeout=RESTORE_LIMIT, env=env)
        self.delete_password()

    def drop_password(self) -> None:
        path = self.run_path(PASSWORD_FILE)
        if self.mode == "cutover" and self.apply and os.path.lexists(path):
            os.unlink(path)

    def delete_password(self) -> None:
        """D-397: the password file lives only until the move is done (the restore and the setup worked)."""
        path = self.run_path(PASSWORD_FILE)
        if self.mode == "cutover" and self.apply and os.path.lexists(path):
            os.unlink(path)
            self.out("  the password file is deleted (D-397)")

    def do_validate_a(self) -> None:
        argv, env = self.oneoff(True, self.validate_argv("a"), [self.run_mount("ro")])
        self.step(argv, "validation part A", timeout=CHECK_LIMIT * 4, env=env)
        if self.mode == "rehearse":
            self.wipe_targets()

    def wipe_targets(self) -> None:
        """Empty the two target folders again (D-396); the data folder keeps its bridge/ key copy (the owner's install put it there)."""
        if not self.apply:
            return
        for p, keep in ((self.new_root, ()), (self.new_data, ("bridge",))):
            if os.path.isdir(p):
                for n in os.listdir(p):
                    if n not in keep:
                        q = os.path.join(p, n)
                        if os.path.isdir(q) and not os.path.islink(q):
                            shutil.rmtree(q)
                        else:
                            os.unlink(q)

    def do_services_up(self) -> None:
        co = self.new_checkout()
        self.step([os.path.join(co, ".venv", "bin", "python"), os.path.join(co, "tools", "deploy.py")], "starting the new services (paused)",
                  timeout=BUILD_LIMIT, env=self.side_env(True), cwd=co)
        self.step(self.quickview_cmd(co, "up", "-d"), "starting the new quickview", timeout=STEP_LIMIT, env={"AFCLAUDE_DATA": self.new_data})
        self.wait_healthy()

    def wait_healthy(self) -> None:
        log: List[str] = []
        names = [n for n in self.new_services() if not n.endswith("-mcp")] if not deploy.mcp_enabled() else self.new_services()
        ok = deploy.wait_healthy(names, HEALTH_WAIT, state=lambda c: deploy.health_state(c, self.run), sleep=self.sleep, clock=self.clock,
                                 out=log.append)
        if not ok:
            raise CutoverError("the new services are not healthy: " + " ".join(log)[:500])

    def login_ok(self) -> bool:
        r = self.read(["claude", "auth", "status"], env={"CLAUDE_CONFIG_DIR": self.config_dir()})
        return r.returncode == 0

    def do_login(self) -> None:
        if self.login_ok():
            self.state["last_detail"] = "signed in"
            return
        if (self.state.get("answers") or {}).get("credentials") == "carry":
            raise CutoverError("the login was to be carried in the move file but AFClaude's new Claude folder is not signed in")
        self.push("AFClaude's new copy needs you to sign in once so it can use your Claude account. On the server run: "
                  + self.login_line() + " (it waits up to 24 hours and stays paused meanwhile).")
        start = self.clock()
        reminded = False
        while not self.login_ok():
            waited = self.clock() - start
            if waited >= LOGIN_WAIT.total_seconds():
                raise CutoverError("nobody signed in within 24 hours")
            if not reminded and waited >= LOGIN_REMIND.total_seconds():
                reminded = True
                self.push("Reminder: AFClaude's new copy is still waiting for the sign-in. On the server run: " + self.login_line())
            self.sleep(LOGIN_POLL)
        self.state["last_detail"] = "signed in by the owner"

    def do_validate_b(self) -> None:
        argv, env = self.oneoff(True, self.validate_argv("b"), [self.run_mount("ro")])
        self.step(argv, "validation part B", timeout=CHECK_LIMIT * 4, env=env)

    def new_task_managers(self) -> List[str]:
        facts = self.new_db_facts()
        return [str(s) for s in (facts or {}).get("task_managers", [])]

    def do_continue_line(self) -> None:
        """Append the one-off line to each task-manager's latest hand-off (`notes`), through the new install's own tasks.py in a one-off
        container: the runner's next start continues the session with that hand-off (§3.4 step 8)."""
        line = self.continue_line()
        for sid in self.new_task_managers():
            argv, env = self.oneoff(True, ["tasks.py", "handoff", "show", "--session", sid, "--json"], [self.run_mount("ro")])
            r = self.step(argv, f"reading the hand-off of {sid[:8]}", timeout=STEP_LIMIT, env=env)
            if r is None:
                continue
            try:
                row = json.loads(r.stdout)
                body = dict(row["body"])
            except (ValueError, KeyError, TypeError) as e:
                raise CutoverError(f"the hand-off of {sid[:8]} could not be read ({type(e).__name__}: {e}); paste the line by hand: {line}")
            body["notes"] = ((str(body.get("notes")) + "\n") if body.get("notes") else "") + line
            argv, env = self.oneoff(True, ["tasks.py", "handoff", "write", "--session", sid, "--json", json.dumps(body)], [self.run_mount("ro")])
            self.step(argv, f"writing the hand-off of {sid[:8]}", timeout=STEP_LIMIT, env=env)
        self.state["continue_line"] = line

    def do_ready(self) -> None:
        self.push("AFClaude's new copy is ready and paused. When you are ready, tap resume on the quickview (or run `python3 tasks.py "
                  "automation resume` in the new checkout). The old copy stays closed; if you want the old one back before you resume, "
                  "run `python3 tools/cutover_5e.py rollback` in the old checkout at a terminal.")

    # --- failure and the end --------------------------------------------------------------------------------------

    def failed(self, phase: str, reason: str) -> None:
        fenced = self.mode == "cutover" and (bool(self.state.get("fenced")) or (phase == FENCE_PHASE and self.safe_old_fenced()))
        if self.mode == "rehearse":
            where = "The rehearsal stopped; the target folders keep what was made for a look (`cutover_5e.py clean --apply` empties them)."
            nxt = "fix the cause (a merged change), then run `rehearse --apply` again from scratch."
            self.record_rehearsal(False)
        elif fenced and phase == FENCE_PHASE:
            where = "The move itself stopped, and the old copy may be closed (fenced); the new copy was not started."
            nxt = (f"look at the alert and at {self.run_path(MOVE_DIR)}: if a move file is there the owner can finish with it (ask the task-manager), "
                   "otherwise, at a terminal, `python3 tools/cutover_5e.py rollback` opens the old copy again.")
            self.state["fenced"] = True
        elif fenced:
            where = "The old copy is closed (fenced) and the new copy is not finished (paused)."
            nxt = ("either `python3 tools/cutover_5e.py cutover --apply --continue-run` after the cause is fixed, or, at a terminal and only before "
                   "you resumed the new copy, `python3 tools/cutover_5e.py rollback` to get the old copy back.")
            self.state["fenced"] = True
        else:
            where = "Nothing was moved: the old copy is paused (not closed)."
            nxt = "after looking at the cause, resume the old copy (`python3 tasks.py automation resume`) or fix it and start again."
            self.drop_password()          # D-397: nothing was moved, so no move file needs it; the next attempt picks a new one
        self.state["failed"] = {"phase": phase, "reason": reason, "state": where, "next_step": nxt}
        self.phase_set(phase, "failed", reason)
        self.out(f"FAILED in {phase}: {reason}")
        self.out(f"  {where} Next: {nxt}")
        if self.apply:
            self.alert(f"5e cut-over failed in {phase}", f"{reason}. {where} Next: {nxt}")
        self.push(f"AFClaude's move to the new folders stopped at '{PHASE_TEXT[phase]}': {reason[:200]}. {where} What to do: {nxt}")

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
            self.out("Dress rehearsal passed: the target folders are empty again; the result is recorded.")
            return
        self.state["finished"] = True
        self.save_state()
        self.out("Cut-over done: the new copy is ready and paused; the old copy stays closed.")
        for n in self.notes:
            self.out(f"  !! {n}")
        self.out(f"  Move file: {self.state.get('bundle')} (holds the login if carried: delete it after the first good night, plan §3.9)")

    # --- status, rollback, clean -------------------------------------------------------------------------------

    def status(self) -> int:
        self.rundir = self.rundir or self.derive_rundir()
        self.log_path = os.path.join(self.rundir, LOG_FILE)
        st = self.load_state()
        if st is None:
            self.out(f"no cut-over run recorded in {self.rundir}")
            return 1
        self.out(f"run {st.get('run_id')} ({st.get('mode')}): " + ("finished" if st.get("finished") else "rolled back" if st.get("rolled_back") else "not finished"))
        for ph in PHASES:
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

    def derive_rundir(self) -> str:
        facts = self.old_db_facts()
        return derive_folders(str(facts["working_root"]))[2]

    def new_resumed(self) -> bool:
        if self.state.get("resumed"):
            return True
        facts = self.new_db_facts()
        return facts is not None and facts.get("paused") is False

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
                raise CutoverError("a cut-over run is going: wait for it to stop (`status`)")
            if self.new_resumed():
                raise CutoverError("the new install was resumed: it has work the old copy lacks, so there is no rollback; fix forward "
                                   "(`cutover --apply --continue-run`) or move again")
        except (CutoverError, OSError, sqlite3.Error) as e:
            self.out(f"rollback refused: {e}")
            return 1
        if self.ask("Roll back: the new copy is taken down and the OLD copy is opened again (unfenced). Type yes to do it: ").strip().lower() != "yes":
            self.out("rollback not confirmed: nothing changed")
            return 1
        self.apply = True
        self.log_path = os.path.join(self.rundir, LOG_FILE)
        try:
            self.do_rollback()
        except BaseException as e:  # noqa: BLE001 - a failed rollback is the loudest alert there is (D-235)
            self.alert("5e rollback failed", f"{type(e).__name__}: {e}. The old copy may still be fenced and the new one down: run the "
                       "steps of `cutover_5e.py rollback` by hand (new services down, `backup.py unfence --new-server-not-running`, old services up).")
            self.push(f"The rollback of AFClaude's move stopped: {e}. The old copy is probably still closed: ask the task-manager or follow the alert.")
            self.out(f"ROLLBACK FAILED: {e}")
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            return 1
        return 0

    def do_rollback(self) -> None:
        for c in self.new_services():
            self.out(f"  removing {c}")
            deploy.remove_container(c, run=self.run, project=deploy.compose_project())
        if os.path.isdir(self.new_checkout()):
            self.step(self.quickview_cmd(self.new_checkout(), "down"), "taking the new quickview down", timeout=STEP_LIMIT,
                      env={"AFCLAUDE_DATA": self.new_data})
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
                 "(`cutover_5e.py clean --apply` empties them before the next attempt); the move file and its password are deleted")
        self.push("AFClaude is back on its old copy and paused. Resume it when you are ready (tap resume on the quickview). The new folders "
                  "are kept for a look until the next attempt.")

    def clean(self) -> int:
        """Empty the two target folders (D-396: AFClaude may empty them) before another attempt; never after the new install was resumed."""
        try:
            self.derive()
            self.state = self.load_state() or {}
            if RunLock(self.run_path(LOCK_FILE)).held_elsewhere():
                raise CutoverError("a cut-over run is going")
            if self.new_resumed():
                raise CutoverError("the new install was resumed: its folders hold live work and are not emptied by the driver")
        except (CutoverError, OSError, sqlite3.Error) as e:
            self.out(f"clean refused: {e}")
            return 1
        self.out(f"would empty {self.new_root} and {self.new_data} (the data folder keeps bridge/)" if not self.apply else "emptying the target folders")
        self.wipe_targets()
        return 0


PHASE_TEXT = {
    "preflight": "read-only checks", "sessions_end": "wait for every AFClaude session to end",
    "move_file": "pause, drain, fence the old install and write the password-protected move file",
    "verify": "check the move file", "old_down": "old services and quickview down",
    "checkout": "clone the projects, venv, both .env files of the new checkout", "restore": "restore into the new folders",
    "setup": "setup steps on the new install", "validate_a": "validation part A",
    "services_up": "start the new services (paused) and quickview", "login": "Claude sign-in of the new folder",
    "validate_b": "validation part B", "continue_line": "the one-off line for the task-manager", "ready": "tell the owner to resume",
}


def db_facts(db: str) -> dict[str, Any]:
    """From a database, read-only (a separate connection, never the app's own): the working root, the projects with a path, the live
    task-manager session ids, whether automation is paused (None when unset)."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        def setting(key: str) -> Any:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return None if row is None else json.loads(row[0])
        projects = [{"name": n, "path": p} for n, p in conn.execute("SELECT name, path FROM projects WHERE path IS NOT NULL AND path != '' "
                                                                      "ORDER BY rank")]
        tms = [r[0] for r in conn.execute("SELECT session_id FROM driven_sessions WHERE kind = 'task-manager' AND ended_at IS NULL")]
        paused = setting("automation_paused")
        return {"working_root": setting("working_root"), "projects": projects, "task_managers": tms,
                "paused": None if paused is None else bool(paused)}
    finally:
        conn.close()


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
        p.add_argument("--new-data", default=None, help="the new data folder (default: AFClaude-data next to the workspace folder, D-396)")
        p.add_argument("--new-root", default=None, help="the new working folder (default: AFClaude-work next to the workspace folder)")
        p.add_argument("--rundir", default=None, help="the run folder (state file, log, move file; default: AFClaude-cutover next to them)")
        p.add_argument("--task-manager", default=None, help="the session id of the task-manager that starts the driver (default: $CLAUDE_CODE_SESSION_ID)")
        if name in ("rehearse", "cutover", "clean"):
            p.add_argument("--apply", action="store_true", help="do it (the default prints the preflight and the steps only)")
        if name in ("rehearse", "cutover"):
            p.add_argument("--foreground", action="store_true", help="run here instead of detached in tmux on the private socket")
            p.add_argument("--continue-run", action="store_true", help="continue a run that failed after the fence at its first unfinished phase")
        if name == "plan":
            p.add_argument("--save", action="store_true", help="record the answers below in the run folder")
            p.add_argument("--credentials", choices=CREDENTIALS, default=None, help="X0's verdict: carry the Claude login in the move file, or none")
            p.add_argument("--selection-digest", default=None, help="the digest of the selection the owner confirmed")
            p.add_argument("--selection-file", default=None, help="the confirmed selection summary (a JSON file)")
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
            save_answers(c.rundir, credentials=a.credentials, selection_digest=a.selection_digest, selection_file=a.selection_file)
        c.out(f"new data folder {c.new_data}\nnew working folder {c.new_root}\nclaude config dir {c.config_dir()}\nrun folder {c.rundir}")
        c.out(f"the owner's install line (once, before the dress rehearsal):\n  {c.install_line()}")
        c.out("answers recorded: " + json.dumps(c.answers(), sort_keys=True))
        c.out(f"disk: peak about {PEAK_BYTES / 1024 ** 3:.0f} GB on the volume of the new folders; the old folders stay untouched")
        return 0
    if a.cmd == "preflight":
        return 0 if c.preflight() else 1
    return c.go(continue_run=a.continue_run, foreground=a.foreground)


if __name__ == "__main__":
    sys.exit(main())
