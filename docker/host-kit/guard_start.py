#!/usr/bin/env python3
"""Starts the memory guard (memory_guard.py) of this host and keeps it running (D-659, D-663, D-667;
docs/memory_protection_plan.md, stage 4 part b). Part of the host kit: it runs, and starts, only what the owner's
install put into the kit's version folder (D-338), with the folders host.json names.

    guard_start.py ensure --config-dir DIR   before a session with that Claude folder: when it returns 0, a guard of this
                                             kit runs, watches DIR and has just reported (ka_resume.sh; the session does
                                             not start otherwise, D-235)
    guard_start.py ensure                    the same for all folders host.json names (the bridge's `guard-ensure`: the runner,
                                             when the heartbeat is old while a session runs)
    guard_start.py check                     could the guard run here? Starts nothing (the kit's install)
    guard_start.py stop                      end the guard of this install (by hand, e.g. after going back to an older kit)
    guard_start.py keep FD ARG ...           the keeper; only `ensure` starts it

One guard for all of host.json's `config_dirs`, in the first data folder (`data`): the one the limits of the tool commands
come from too (afclaude_host.py). Folders in `data_dirs` get no guard and no heartbeat of their own.

`ensure` is quick when all is well: the guard of this very kit runs with the arguments host.json asks for now, and its
heartbeat is fresh. Anything else (no guard, one of another kit version or with other folders, one that hangs) is replaced,
and only after the new one has shown that it can run (`--check`): one that can't leaves the old one running.
The keeper is a process of its own: no terminal, no child of the session or its tmux server, none of their environment. It
starts the guard again when that fails (PAUSES between the tries; then it gives up until the next `ensure`), and ends one that
does nothing any more (stopped, hanging) after about HANGING seconds.

<share>/afclaude/memory_guard.log (and .1): what the guard and the keeper print, LOG_MAX each.
Exit codes: 0 good, 1 no guard (the reason in one line on stderr), 2 wrong arguments.
Python 3.9, standard library only.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Sequence

KIT_DIR = os.path.dirname(os.path.realpath(__file__))     # the version folder, not `current`: an upgrade shows in the path
sys.path.insert(0, KIT_DIR)                               # python3 -I leaves it out

try:
    import host_exec
    import memory_guard      # (it makes memcap importable, in a checkout too)
    import memcap
except (ImportError, SyntaxError) as _err:
    sys.exit(f"the memory guard does not run: the kit in {KIT_DIR} is broken: {_err}")

GUARD, KEEPER = "memory_guard.py", "guard_start.py"
KITS = os.path.dirname(KIT_DIR)
BASE = os.path.dirname(KITS)                              # <share>/afclaude: not writable for a container
LOG = os.path.join(BASE, "memory_guard.log")
LOCK = os.path.join(BASE, "memory_guard.start.lock")      # one `ensure` at a time
PYTHON = [sys.executable or "python3", "-I", "-B"]        # -B: nothing is written into the kit

BUDGET = 60.0              # all of `ensure`; the callers of ka_resume.sh wait 120 s
FRESH = 15.0               # a heartbeat (every 5 s) this old still counts
PATIENCE = 6.0             # for the next heartbeat of a guard that is there
STOP_WAIT = 10.0
KILL_WAIT = 5.0
PAUSES = (1.0, 2.0, 5.0, 15.0, 30.0)                      # before each new try; after the last one the keeper gives up
STEADY = 600.0             # a guard that ran this long starts the count again
LOOK = 5.0                 # how often the keeper looks at its guard
HANGING = 15.0             # the guard's loop sleeps ten times a second: without one new sleep for so long it hangs
LOG_MAX = 256 * 1024
BEAT_MAX = 1024 * 1024


class NoGuard(Exception):
    """Why no guard runs, in one line."""


class Running(NamedTuple):
    pid: int
    start: int
    script: str
    args: List[str]        # after the script


def wanted_args(conf: host_exec.Config) -> List[str]:
    """The guard's arguments for host.json as it is now; a listed folder that is not made yet comes in with its first launch."""
    default = os.path.realpath(os.path.join(host_exec.HOME, ".claude"))
    folders = sorted({os.path.realpath(d) for _, d in conf.config_dirs} - {default})
    args = ["--data", conf.data]
    for folder in folders:
        if os.path.isdir(folder):
            args += ["--config-dir", folder]
    return args


def folders_of(args: Sequence[str]) -> List[str]:
    return [b for a, b in zip(args, args[1:]) if a == "--config-dir"]


# --- what runs ---

def running(name: str) -> List[Running]:
    """The python processes of this user that run a script of that name."""
    found = []
    for pid, stat in memcap.read_all().items():
        if "python" not in stat.comm or stat.state in "ZX":
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue
            argv = [os.fsdecode(a) for a in memcap.read_bytes(f"/proc/{pid}/cmdline").split(b"\0")[:-1]]
        except (FileNotFoundError, ProcessLookupError):
            continue
        rest = argv[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        if rest and os.path.basename(rest[0]) == name:
            found.append(Running(pid, stat.start, rest[0], rest[1:]))
    return found


def ours() -> List[Running]:
    """The keepers and guards of this install, of any kit version: the keepers first."""
    keepers = [p for p in running(KEEPER) if p.args[:1] == ["keep"]]
    return [p for p in keepers + running(GUARD) if os.path.dirname(os.path.dirname(p.script)) == KITS]


def read_beat(data: str) -> Dict[str, Any]:
    """The heartbeat, {} without a usable one. A container writes in that folder: no link is followed, nothing blocks."""
    try:
        fd = os.open(os.path.join(data, "memory_guard.json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return {}
    with os.fdopen(fd, "rb") as fh:
        try:
            beat = json.loads(fh.read(BEAT_MAX) or b"")
        except (OSError, ValueError, RecursionError):
            return {}
    return beat if isinstance(beat, dict) else {}


def is_fresh(beat: Dict[str, Any]) -> bool:
    try:
        at = datetime.fromisoformat(str(beat.get("at")).replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - at).total_seconds()
    except (ValueError, TypeError):
        return False
    return -FRESH <= age <= FRESH and not beat.get("stopped")


def reporting(args: List[str]) -> Optional[Dict[str, Any]]:
    """The fresh heartbeat of a guard that watches what `args` asks for, else None. The process it names must be one: a
    file alone says nothing. A guard somebody else started counts when it does the same job."""
    beat = read_beat(args[1])
    if not is_fresh(beat):
        return None
    for guard in running(GUARD):
        if guard.pid == beat.get("pid") and guard.args[:2] == args[:2] and "--dry-run" not in guard.args \
                and set(folders_of(args)) <= set(folders_of(guard.args)):
            return beat
    return None


def is_current(args: List[str]) -> bool:
    """One keeper and one guard of this kit version, with exactly these arguments, and nothing of another one."""
    mine = ours()
    return [os.path.basename(p.script) for p in mine] == [KEEPER, GUARD] and mine[1].args == args \
        and all(os.path.dirname(p.script) == KIT_DIR for p in mine)


# --- ensure ---

def last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


def check(args: List[str], timeout: float) -> None:
    """The guard of this kit, once and without taking over: raises NoGuard with its reason."""
    try:
        r = subprocess.run([*PYTHON, os.path.join(KIT_DIR, GUARD), *args, "--check"], env=clean_env(), cwd="/", stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace", timeout=max(1.0, timeout))
    except subprocess.TimeoutExpired:
        raise NoGuard("its test run did not end in time")
    if r.returncode != 0:
        raise NoGuard(last_line(r.stderr) or f"its test run ended with exit code {r.returncode}")


def still(proc: Running) -> bool:
    now = memcap.read_stat(proc.pid)
    return now is not None and now.start == proc.start and now.state not in "ZX"


def send(proc: Running, sig: int) -> None:
    """Signal this very process: the handle comes first, then the check (as in memory_guard.Guard._signal)."""
    try:
        fd = memory_guard._open_pidfd(proc.pid)
    except ProcessLookupError:
        return
    try:
        if still(proc):
            memory_guard._send(fd, proc.pid, sig)
    except ProcessLookupError:
        pass
    finally:
        if fd >= 0:
            os.close(fd)


def stop_ours() -> int:
    """End the keepers and guards of this install; -> how many there were."""
    found = ours()
    for sig, wait in ((signal.SIGTERM, STOP_WAIT), (signal.SIGKILL, KILL_WAIT)):
        for proc in found:       # a keeper first: it ends its guard itself and starts no other
            send(proc, sig)
        end = time.monotonic() + wait
        while any(still(p) for p in found) and time.monotonic() < end:
            time.sleep(0.05)
    left = [p.pid for p in ours()]
    if left:
        raise NoGuard(f"the old one could not be ended (pid {', '.join(map(str, left))})")
    return len(found)


def clean_env() -> Dict[str, str]:
    """Nothing of the session: with its marks the guard would take its own keeper for one of the session's commands."""
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": host_exec.HOME, "LANG": "C.UTF-8"}


def start(args: List[str], deadline: float) -> None:
    """Start the keeper and wait for the first heartbeat; raises NoGuard."""
    reader, writer = os.pipe()
    try:
        # the keeper forks once and its parent ends at once, so it is nobody's child when the guard first looks
        first = subprocess.run([*PYTHON, os.path.join(KIT_DIR, KEEPER), "keep", str(writer), *args], env=clean_env(), cwd="/",
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace",
                               pass_fds=(writer,), start_new_session=True, timeout=max(1.0, deadline - time.monotonic()))
        os.close(writer)
        writer = -1
        if first.returncode != 0:
            raise NoGuard(last_line(first.stderr) or f"its keeper ended with exit code {first.returncode}")
        said, open_ = "", True
        while time.monotonic() < deadline:
            if reporting(args) is not None:
                return
            if open_ and select.select([reader], [], [], 0.05)[0]:
                data = os.read(reader, 4096)
                open_ = bool(data)
                if not open_:                     # the keeper has ended: only a guard that is not its own can report now
                    deadline = min(deadline, time.monotonic() + PATIENCE)
                said = last_line(data.decode("utf-8", "replace")) or said
            elif not open_:
                if not running(GUARD):
                    break
                time.sleep(0.05)
        raise NoGuard(said or "it did not report in time")
    except subprocess.TimeoutExpired:
        raise NoGuard("its keeper did not start in time")
    finally:
        os.close(reader)
        if writer >= 0:
            os.close(writer)


def take_lock(deadline: float) -> int:
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() > deadline:
                os.close(fd)
                raise NoGuard("another start of it did not end in time")
            time.sleep(0.1)


def ensure(args: List[str]) -> str:
    """-> what was done, "" when all was well; raises NoGuard."""
    deadline = time.monotonic() + BUDGET
    lock = take_lock(deadline)
    try:
        patience = time.monotonic() + PATIENCE
        while is_current(args):
            beat = reporting(args)
            if beat is not None and not beat.get("limits_error"):
                return ""
            if time.monotonic() > patience:
                if beat is not None:       # it guards with the limits from before, but no command of a session would run
                    raise NoGuard(str(beat["limits_error"]))
                break
            time.sleep(0.2)
        check(args, deadline - time.monotonic())
        before = stop_ours()
        start(args, deadline)
        return "memory guard replaced" if before else "memory guard started"
    finally:
        os.close(lock)


# --- the keeper ---

def sleeps(pid: int) -> int:
    """How often it has gone to sleep by itself (voluntary context switches)."""
    for line in memcap.read_bytes(f"/proc/{pid}/status").splitlines():
        if line.startswith(b"voluntary_ctxt_switches:"):
            return int(line.split()[1])
    return -1


class Keeper:
    def __init__(self, args: List[str], tell: int) -> None:
        self.args, self.tell_fd = args, tell
        self.stopping = False
        self.log = os.open(LOG, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        self.wake, wake = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        signal.set_wakeup_fd(wake)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self.stop)
        signal.signal(signal.SIGCHLD, lambda _sig, _frame: None)

    def stop(self, _sig: int, _frame: object) -> None:
        self.stopping = True

    def say(self, text: str) -> None:
        try:
            os.write(self.log, f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} {text}\n".encode())
        except OSError:      # a full disk loses the line, not the guard: that is what the keeper is for
            pass

    def tell(self, text: str) -> None:
        """To the `ensure` that waits, if one still does."""
        try:
            os.write(self.tell_fd, (text + "\n").encode())
        except BrokenPipeError:
            pass

    def trim(self) -> None:
        """Above LOG_MAX the end of the log goes to .1; the file stays the same one, the guard writes on into it."""
        size = os.fstat(self.log).st_size
        if size <= LOG_MAX:
            return
        try:
            with open(LOG + ".1", "wb") as old:
                old.write(os.pread(self.log, LOG_MAX, size - LOG_MAX))
        except OSError:      # a full disk: then the more
            pass
        os.ftruncate(self.log, 0)

    def rest(self, seconds: float) -> None:
        """Until a signal comes, at most so long."""
        if select.select([self.wake], [], [], seconds)[0]:
            try:
                os.read(self.wake, 512)
            except BlockingIOError:
                pass

    def one_run(self) -> "tuple[int, str]":
        """Run the guard until it ends: its exit code and its last line."""
        self.trim()
        before = os.fstat(self.log).st_size
        child = subprocess.Popen([*PYTHON, os.path.join(KIT_DIR, GUARD), *self.args], env=clean_env(), cwd="/", stdin=subprocess.DEVNULL,
                                 stdout=self.log, stderr=self.log)
        asked = 0.0
        turns, turned, looked = -1, time.monotonic(), time.monotonic()
        while child.poll() is None:
            now, last = time.monotonic(), turns
            turns = sleeps(child.pid)
            if turns != last or now - looked > 2 * LOOK:       # or the keeper itself was held up: a slow host, not a guard that hangs
                turned = now
            looked = now
            if not self.stopping and now - turned > HANGING:
                self.say(f"keeper: the guard did nothing for {now - turned:.0f} s, ended")
                child.kill()
            if self.stopping and not asked:
                asked = time.monotonic()
                child.terminate()
            elif asked and time.monotonic() - asked > STOP_WAIT - 2:
                child.kill()
            self.trim()
            self.rest(0.5 if asked else LOOK)
        size = os.fstat(self.log).st_size
        said = os.pread(self.log, 8192, max(before if before <= size else 0, size - 8192))
        return child.returncode, last_line(said.decode("utf-8", "replace"))

    def run(self) -> int:
        failed = 0
        while True:
            began = time.monotonic()
            code, said = self.one_run()
            if self.stopping:
                self.say("keeper: stopped")
                return 0
            if code == 0 and said.endswith("already running"):
                self.say("keeper: another guard runs in this data folder, nothing to do")
                self.tell("another guard holds its data folder")
                return 0
            why = said or (f"ended by signal {-code}" if code < 0 else f"ended with exit code {code}")
            if code == 2:
                self.say("keeper: wrong arguments or limits, not started again")
                self.tell(why)
                return 2
            failed = 1 if time.monotonic() - began > STEADY else failed + 1
            if failed > len(PAUSES):
                self.say(f"keeper: exit code {code}, given up after {failed} tries")
                self.tell(why)
                return 1
            self.say(f"keeper: exit code {code}, again in {PAUSES[failed - 1]:g} s")
            self.tell(why)
            self.rest_all(PAUSES[failed - 1])
            if self.stopping:
                self.say("keeper: stopped")
                return 0

    def rest_all(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self.stopping and time.monotonic() < end:
            self.rest(end - time.monotonic())


def keep(tell: int, args: List[str]) -> int:
    os.set_inheritable(tell, False)
    os.umask(0o077)
    memory_guard.normal_oom_score()
    keeper = Keeper(args, tell)
    if os.fork():
        os._exit(0)
    os.dup2(os.open(os.devnull, os.O_RDWR | os.O_CLOEXEC), 2)      # `ensure` reads the first process's stderr to its end
    return keeper.run()


def main(argv: List[str]) -> int:
    if len(argv) > 2 and argv[0] == "keep" and argv[1].isdigit():
        return keep(int(argv[1]), argv[2:])
    if argv not in (["ensure"], ["check"], ["stop"]) and not (len(argv) == 3 and argv[:2] == ["ensure", "--config-dir"]):
        print("guard_start: ensure [--config-dir DIR] | check | stop", file=sys.stderr)
        return 2
    try:
        if argv == ["stop"]:
            print(f"guard_start: {'ended' if stop_ours() else 'no guard of this install runs'}")
            return 0
        args = wanted_args(host_exec.load_config(host_exec.HOST_JSON))
        if argv == ["check"]:
            if folders_of(args):
                check(args, BUDGET)
            return 0
        if not folders_of(args):
            raise NoGuard("host.json lists no Claude folder of AFClaude that exists")
        if len(argv) == 3 and os.path.realpath(argv[2]) not in folders_of(args):
            raise NoGuard(f"{argv[2]} is not a Claude folder host.json lists")
        done = ensure(args)
        if done:
            print(done, file=sys.stderr)
        return 0
    except (NoGuard, host_exec.ConfigError) as err:
        print(f"the memory guard does not run: {err}", file=sys.stderr)
    except OSError as err:
        print(f"the memory guard does not run: {type(err).__name__}: {err}"
              + (" (is the disk full?)" if err.errno == errno.ENOSPC else ""), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
