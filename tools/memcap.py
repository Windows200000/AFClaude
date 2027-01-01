#!/usr/bin/env python3
"""Run a command under a memory and a time limit, so that a runaway test can't freeze the host.

    python3 tools/memcap.py [--mem 3G] [--time 600] -- COMMAND [ARG ...]

About every 0.5 s the memory of all descendants of the command is summed: their own pages, shared memory and what
is swapped, not the pages of files, which the kernel can drop; what they share counts once. Above
the limit (--mem, env MEMCAP_MEM; default 3G) or after the time limit (--time seconds, env MEMCAP_TIME;
default 600) they are all ended, the biggest ones are named with their arguments on stderr, and the exit
code is 97 (memory) or 98 (time); 96 means memcap itself failed. Otherwise the command's exit code,
output and ending signal are passed on. What the command leaves running is ended too.

Two processes: the front one only forwards signals and waits; the supervisor, in a session of its own,
starts the command and is its subreaper, so a descendant that calls setsid or loses its parent stays one
of the supervisor's descendants (and nothing else ever is one). The supervisor also ends everything when
the front one disappears, so a caller that SIGKILLs its process group leaves nothing behind.
Linux only, stdlib only, Python 3.9.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import resource
import select
import signal
import subprocess
import sys
import time
import traceback
from typing import Dict, List, NamedTuple, NoReturn, Optional

EXIT_FAILED = 96
EXIT_MEMORY = 97
EXIT_TIME = 98

INTERVAL = 0.5
LEFTOVER_GRACE = 1.0
END_WAIT = 30.0
PR_SET_CHILD_SUBREAPER = 36
FORWARDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
UNITS = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}


class Proc(NamedTuple):
    pid: int
    state: str
    size: int  # read_size, bytes


class Stat(NamedTuple):
    pid: int
    comm: str
    state: str
    ppid: int
    sid: int
    start: int  # clock ticks since boot: pid and start together name one process, a reused pid has another start
    env_start: int  # address of its environment: another one after every exec; 0 when not readable for this user


def parse_size(text: str) -> int:
    """"200M", "3G", "1.5g"; a bare number is MB."""
    text = text.strip().upper().rstrip("B")
    unit = UNITS.get(text[-1:])
    number = float(text[:-1] if unit else text)
    if not number > 0:
        raise ValueError(f"the memory limit must be positive: {text!r}")
    return int(number * (unit or UNITS["M"]))


def parse_seconds(text: str) -> float:
    seconds = float(text)
    if not seconds > 0:
        raise ValueError(f"the time limit must be positive: {text!r}")
    return seconds


# --- reading /proc (memory_guard.py uses these too; `proc`: another folder in its tests) ---

def read_bytes(path: str) -> bytes:
    """The whole file; b"" when its process ended in between, or is one this user can't look into: one such process (ssh-agent, a
    program under sudo) must never make the look at all the others fail. What tells them (stat, status, limits) is open to everybody."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return b""
    try:
        data = b""
        while True:
            part = os.read(fd, 4096)
            if not part:
                return data
            data += part
    except (ProcessLookupError, PermissionError):
        return b""
    finally:
        os.close(fd)


def _read(path: str) -> str:
    return read_bytes(path).decode("utf-8", "replace")


def read_stat(pid: int, proc: str = "/proc") -> Optional[Stat]:
    """One process now; None when it is gone."""
    head, _, tail = _read(f"{proc}/{pid}/stat").rpartition(")")
    if not head:
        return None
    fields = tail.split()  # fields[0] is field 3 of proc(5)
    return Stat(pid, head.partition("(")[2], fields[0], int(fields[1]), int(fields[3]), int(fields[19]), int(fields[47]))


def read_all(proc: str = "/proc") -> Dict[int, Stat]:
    """Every process, by pid."""
    found: Dict[int, Stat] = {}
    for name in os.listdir(proc):
        if name.isdigit():
            stat = read_stat(int(name), proc)
            if stat is not None:
                found[stat.pid] = stat
    return found


def _kilobytes(path: str) -> Dict[str, int]:
    """The "Name:  123 kB" lines of a file of /proc, in bytes."""
    found: Dict[str, int] = {}
    for line in _read(path).splitlines():
        words = line.split()
        if len(words) == 3 and words[2] == "kB":
            found[words[0]] = int(words[1]) * 1024
    return found


def read_size(pid: int, proc: str = "/proc") -> int:
    """The memory it uses, in bytes; 0 when it is gone: its own pages, shared memory and both when swapped. Not the pages of files
    (a big mapped file): the kernel takes them back whenever it needs them."""
    now = _kilobytes(f"{proc}/{pid}/status")
    if "RssAnon:" not in now:        # a kernel before 4.5 doesn't tell them apart
        return now.get("VmRSS:", 0) + now.get("VmSwap:", 0)
    return now["RssAnon:"] + now.get("RssShmem:", 0) + now.get("VmSwap:", 0)


def counted_twice(pid: int, proc: str = "/proc") -> int:
    """How much of read_size belongs to others that share those pages (after a fork, or shared memory): with that taken off, a page
    counts once among all that have it. Slower than read_size: for asking before something is ended. 0 when not readable."""
    now = _kilobytes(f"{proc}/{pid}/smaps_rollup")
    if "Pss:" not in now:
        return 0
    own = now["Pss_Anon:"] + now.get("Pss_Shmem:", 0) if "Pss_Anon:" in now else now["Pss:"]      # before Linux 5.9 only Pss, with files
    return max(0, read_size(pid, proc) - own - now.get("SwapPss:", 0))


def children_of(procs: Dict[int, Stat]) -> Dict[int, List[int]]:
    children: Dict[int, List[int]] = {}
    for stat in procs.values():
        children.setdefault(stat.ppid, []).append(stat.pid)
    return children


def descendants(root: int) -> List[Proc]:
    """Every process below `root`, from /proc."""
    procs = read_all()
    children = children_of(procs)
    found: List[Proc] = []
    todo = list(children.get(root, []))
    while todo:
        pid = todo.pop()
        todo.extend(children.get(pid, []))
        found.append(Proc(pid, procs[pid].state, read_size(pid)))
    return found


def _describe(proc: Proc) -> str:
    args = _read(f"/proc/{proc.pid}/cmdline").replace("\0", " ").strip() or "(gone or no arguments)"
    return f"  pid {proc.pid}, {proc.size / UNITS['M']:.0f} MB: {args[:600]}"


def _say(text: str) -> None:
    sys.stderr.write(f"memcap: {text}\n")
    sys.stderr.flush()


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        pass


def _reap(main_pid: int) -> Optional[int]:
    """Collect every ended child; the command's return code (negative: signal) if it was one of them."""
    code = None
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return code
        if pid == 0:
            return code
        if pid == main_pid:
            code = -os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)


def end_all() -> None:
    """Stop, then SIGKILL every descendant of this process (stopped first: none can fork away meanwhile)."""
    me = os.getpid()
    stopped: set[int] = set()
    while True:
        new = [p.pid for p in descendants(me) if p.pid not in stopped]
        if not new:
            break
        for pid in new:
            _signal(pid, signal.SIGSTOP)
        stopped.update(new)
    deadline = time.monotonic() + END_WAIT
    while True:
        left = descendants(me)
        if not left:
            return
        if time.monotonic() > deadline:
            raise RuntimeError("could not end: " + ", ".join(str(p.pid) for p in left))
        for proc in left:
            _signal(proc.pid, signal.SIGKILL)
        time.sleep(0.05)
        _reap(0)


def _front_is_gone(pipe: int, wait: float) -> bool:
    return bool(select.select([pipe], [], [], wait)[0])  # nothing is ever written: readable = EOF


def supervise(command: List[str], limit: int, seconds: float, pipe: int) -> int:
    """Run the command and watch it; returns its return code or one of memcap's exit codes."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER) failed")

    main_pid = 0
    pending: List[int] = []
    ended = False

    def forward(sig: int, _frame: object) -> None:
        if not main_pid:
            pending.append(sig)
        elif not ended:
            try:
                os.killpg(main_pid, sig)
            except ProcessLookupError:
                pass

    for sig in FORWARDED:
        signal.signal(sig, forward)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, FORWARDED)
    try:
        main_pid = subprocess.Popen(command, start_new_session=True).pid
    except OSError as err:
        _say(f"cannot run {command[0]!r}: {err.strerror}")
        return 127 if isinstance(err, FileNotFoundError) else 126
    for num in pending:
        forward(num, None)

    start = time.monotonic()
    while True:
        gone = _front_is_gone(pipe, INTERVAL)
        code = _reap(main_pid)
        if code is not None:
            ended = True
            break
        if gone:
            _say("its caller is gone; ending the command")
            end_all()
            return EXIT_FAILED
        procs = descendants(os.getpid())
        total = sum(p.size for p in procs)
        if total > limit:
            total -= sum(min(p.size, counted_twice(p.pid)) for p in procs)
        elapsed = time.monotonic() - start
        if total > limit:
            why, result = f"memory {total / UNITS['M']:.0f} MB is above the limit of {limit / UNITS['M']:.0f} MB", EXIT_MEMORY
        elif elapsed > seconds:
            why, result = f"still running after {elapsed:.0f} s (limit {seconds:g} s)", EXIT_TIME
        else:
            continue
        # described before they are ended, printed after: a blocked stderr must not delay the end
        biggest = [_describe(p) for p in sorted(procs, key=lambda p: p.size, reverse=True)[:3]]
        end_all()
        _say("\n".join([f"ENDED the command: {why}.", "The biggest processes:", *biggest,
                        "Look for an endless loop or unbounded growth before running it again."]))
        return result

    # what the command left behind gets a moment to end by itself
    deadline = time.monotonic() + LEFTOVER_GRACE
    while time.monotonic() < deadline and descendants(os.getpid()):
        time.sleep(0.05)
        _reap(0)
    left = [p for p in descendants(os.getpid()) if p.state != "Z"]
    if left:
        lines = [_describe(p) for p in left[:5]]
        end_all()
        _say("\n".join([f"ended {len(left)} process(es) the command left running:", *lines]))
    return code


def _exit_like(code: int) -> NoReturn:
    """Exit with `code`, or die of the same signal when it is negative."""
    sys.stdout.flush()
    sys.stderr.flush()
    if code < 0:
        sig = -code
        resource.setrlimit(resource.RLIMIT_CORE, (0, resource.getrlimit(resource.RLIMIT_CORE)[1]))
        if sig != signal.SIGKILL:
            signal.signal(sig, signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, [sig])
        os.kill(os.getpid(), sig)
        os._exit(128 + sig)
    os._exit(code)


def main(argv: Optional[List[str]] = None) -> NoReturn:
    parser = argparse.ArgumentParser(prog="memcap.py", description="Run a command under a memory and time limit.")
    parser.add_argument("--mem", default=os.environ.get("MEMCAP_MEM", "3G"), help="limit, e.g. 500M or 3G (default %(default)s)")
    parser.add_argument("--time", default=os.environ.get("MEMCAP_TIME", "600"), help="limit in seconds (default %(default)s)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command")
    try:
        limit, seconds = parse_size(args.mem), parse_seconds(args.time)
    except ValueError as err:
        parser.error(str(err))

    read_end, write_end = os.pipe()
    signal.pthread_sigmask(signal.SIG_BLOCK, FORWARDED)  # until each side has its handlers
    supervisor = os.fork()
    if supervisor == 0:
        code = EXIT_FAILED
        try:
            os.close(write_end)
            os.setsid()
            code = supervise(command, limit, seconds, read_end)
        except BaseException:
            _say("failed:\n" + traceback.format_exc())
            end_all()
        finally:
            _exit_like(code)

    os.close(read_end)
    for sig in FORWARDED:
        signal.signal(sig, lambda num, _frame: _signal(supervisor, num))
    signal.pthread_sigmask(signal.SIG_UNBLOCK, FORWARDED)
    status = os.waitpid(supervisor, 0)[1]
    _exit_like(-os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status))


if __name__ == "__main__":
    main()
