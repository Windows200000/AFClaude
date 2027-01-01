#!/usr/bin/env python3
"""The memory guard: ends runaway commands of the sessions AFClaude started, before the host runs out of memory
(D-659, D-663, D-667; docs/memory_protection_plan.md, layer A). One per data folder, unprivileged, host python3 (3.9),
standard library only. Part of the host kit: guard_start.py (docker/host-kit) starts it before a session and keeps it running.

    python3 memory_guard.py --data DIR --config-dir DIR [--config-dir DIR ...] [--dry-run | --check]

Every 0.1 s it reads the host's available memory, every 0.5 s (at once when that is below the floor or falls fast) the processes. It
ends (SIGKILL) the biggest command when one session's commands or all sessions together are above their cap or the
available memory is below the floor, and the command with the most processes when a session has too many. A command is
what claude started directly (one Bash call, one MCP server, one hook) with everything below it.

Whose process is it? A session AFClaude started is a claude process whose own environment has both AFClaude's config
folder and the launch mark (ka_resume.sh sets both, after `env -i`), and nothing of a tool shell or a terminal. Its commands:
  - every process below it;
  - one that left the tree (setsid, double fork, `at`) and still has both marks in its environment;
  - one that left the tree without them, if a pass saw it, or a process above it, while it was still in the tree;
  - one that left it without them unseen (env -i, `systemd-run`), by the hard limits session_limit.sh set: no process can take
    them off or raise them, all it starts inherit them, and the number is one only AFClaude sets (SIGNED);
  - one in a tmux server that a session's command started, when nobody ever attached to that tmux session and it does not come
    from an ssh login: asked again right before it is ended. Anything else in such a server may be the owner's.
Two things a docker daemon runs are counted to a session, and never signalled (they are root's):
  - a container whose id tool_shim.py noted down when a session's command made it (<share>/afclaude/containers/), while that
    session runs: it is ended through docker, by that id;
  - the steps of an image build, while every program on this host that is building with docker belongs to a session: they
    count to the build command started last, and end with it.
What counts as used: memcap.read_size, so no pages of files. Before something is ended for a cap (not at the floor) shared pages are
counted once (_count_shared_once). What names no session, because it lost every mark, counts to the only one, else to the biggest.
Shared memory: a file in a tmpfs or a memfd counts to the command that has it open for writing. At the floor, with no command
big enough, the one that has just written what the shared memory grew by is ended. Files are never deleted.
Never signalled: claude, tmux, sshd, the guard itself and its keeper, pid 0 and 1, and everything below another tmux server, an
sshd or somebody else's claude, whatever its environment says. Not caught, therefore: a pane somebody attached to (reported:
`outside`), cron, a unit file of systemd's, `at` with a cleared environment, a container made past tool_shim.py.

In the data folder:
  memory_guard_limits.json   read, optional: {"session_mb", "total_mb", "floor_mb", "procs"}, each optional; read again on change
  memory_guard.json          the heartbeat, every 5 s, only after a pass that worked: it goes stale when the loop hangs or fails
  memory_guard_events.jsonl  one line per event ("id", "at", "kind", ...): started, ended, would_end (--dry-run), not_ended,
                             no_victim, outside, error, stopped; ended and would_end name the limit, the session and the
                             command; not_ended and error are the guard failing; above 1 MB it moves to memory_guard_events.jsonl.1
  memory_guard.lock          held while it runs; a second guard says so and exits 0
A container can write in that folder too: no link in it is followed and nothing in it blocks.
--check: one look at limits, folder and processes without the lock; nothing is ended or written.
Exit codes: 0 stopped or already running, 1 failed, 2 wrong arguments or limits.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import fcntl
import json
import os
import shutil
import signal
import socket
import stat as st_mode
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE if os.path.exists(os.path.join(HERE, "memcap.py")) else os.path.join(HERE, "tools"))    # kit, checkout

import memcap  # noqa: E402
from memcap import Stat  # noqa: E402

MB = 1024 ** 2
TICK = 0.1                 # the available memory
SCAN = 0.5                 # the processes of the sessions and new ones
FULL_SCAN = 2.0            # all processes (one may have become a session by exec), or at once when FULL_DROP is used up since
FULL_DROP = 200 * MB       # so much less available since the last look: the next one comes at once
BEAT = 5.0
END_WAIT = 10.0            # so long the memory of a victim counts as about to be free; after that the next one is looked for
END_TOLD = 60.0            # a victim still there after this is reported (a pause): a big one on a host that swaps needs a while
STOP_WAIT = 2.0            # at most this long for stopping a command that keeps forking
FAILING_EXIT = 60.0        # no look at the processes worked for this long: exit 1
REPEAT = 600.0             # a condition that lasts is an event again after this
EVENTS_MAX = 1 * MB
FLOOR_VICTIM_MIN = 50 * MB  # at the floor, ending anything smaller helps nobody

LAUNCH_MARK = "CLAUDE_GUARD_DISABLE"             # =1: ka_resume.sh sets it, for the sessions it starts only
TERMINALS = ("TMUX", "STY", "SSH_CONNECTION")    # somebody's terminal: never a command of a session (ka_resume.sh: env -i)
WALLS = ("tmux", "sshd")                         # comm starts with; also "tmux: server", "sshd-session"
SIGNED = 659                                     # the hard RLIMIT_DATA in KB modulo 1024 (afclaude_host.py: SIGNED)
EMBEDDED = ("rg", "ugrep", "bfs")                # search tools inside the claude binary, told apart by argv[0]
ENV_READ = frozenset(os.fsencode(n) for n in ("CLAUDE_CONFIG_DIR", "CLAUDECODE", "CLAUDE_PID", LAUNCH_MARK, *TERMINALS))
NO_LINK = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC    # how the files in the data folder are opened
PANES_FRESH = 10.0                               # tmux is asked again after this, and before one of its panes is ended
SHARED_GROWN = 64 * MB                           # from here on it is worth looking for files in shared memory
WRITTEN_MIN = 20 * MB                            # between two looks: a writer that keeps no file open
NOTES = os.path.join(os.path.dirname(os.path.dirname(HERE)), "containers")    # <share>/afclaude: tool_shim.py writes there
DOCKER_WAIT = 3.0
UNKNOWN = 1                                      # stands for the session of an orphan that doesn't name one
CGROUPS = "/sys/fs/cgroup"
PIDFD_OPEN = 434                                 # the same number everywhere; python3.9 on EL8 has no os.pidfd_open


class LimitsError(ValueError):
    pass


class Limits(NamedTuple):
    session: int
    total: int
    floor: int
    procs: int


class Facts(NamedTuple):
    """What a process says about itself; read once per exec."""
    marked: bool        # both marks
    terminal: bool
    tool: bool          # started by a claude (CLAUDECODE)
    claude: bool
    claude_pid: int     # the claude that started it, 0: none
    signed: bool = False    # has the hard limits of a tool shell; only looked at without the marks
    remote: bool = False    # from an ssh login
    tmux: str = ""          # $TMUX: the socket of the tmux server it runs in, and more


class Container(NamedTuple):
    """One a session's command made."""
    session: int
    pids: List[int]
    size: int
    socket: str
    name: str = ""      # what the session called it


class Args(NamedTuple):
    start: int
    comm: str
    words: List[str]


class View(NamedTuple):
    """One look at the processes."""
    procs: Dict[int, Stat]
    sessions: Dict[int, int]            # claude pid: size of claude itself
    group: Dict[int, int]               # every process of a session (claude itself not): the session's claude pid
    size: Dict[int, int]                # of those and of the containers' processes, in bytes
    units: Dict[Tuple[int, int], List[int]]   # (session, key): the pids of one command, what may be ended
    outside: List[int]                  # perhaps a session's: marked, but below a tmux server and the like
    panes: Dict[int, int]               # first process of a pane that is a session's: its tmux server
    containers: Dict[str, Container]
    builds: Dict[Tuple[int, int], int]  # the command that builds an image: the size of its steps
    steps: int                          # the size of all steps of image builds on this host, whoever's
    written: Dict[int, int]             # what a process has written since the last look, if shared memory grew


class Victim(NamedTuple):
    session: int
    key: int
    size: int
    pids: List[int]
    container: str = ""


class Broken(NamedTuple):
    limit: str
    allowed: int
    measured: int
    victim: Optional[Victim]


# --- the only two calls that touch another process ---

def _open_pidfd(pid: int) -> int:
    """A handle that stays with this very process, whatever happens to the number; -1: the kernel has none (before 5.3)."""
    fd = int(ctypes.CDLL(None, use_errno=True).syscall(PIDFD_OPEN, pid, 0))
    if fd >= 0:
        return fd
    code = ctypes.get_errno()
    if code == errno.ENOSYS:
        return -1
    raise OSError(code, os.strerror(code))


def _send(fd: int, pid: int, sig: int) -> None:
    if fd >= 0:
        signal.pidfd_send_signal(fd, sig)  # type: ignore[attr-defined,unused-ignore]  # 3.9+, not in every build
    else:
        os.kill(pid, sig)


def _docker_kill(path: str, container: str) -> int:
    """End a container through the daemon's socket; -> the HTTP status."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(DOCKER_WAIT)
        sock.connect(path)
        sock.sendall(f"POST /containers/{container}/kill HTTP/1.1\r\nHost: docker\r\nConnection: close\r\nContent-Length: 0\r\n\r\n".encode())
        head = sock.recv(4096)
    return int(head.split(b" ", 2)[1])


def _ask_tmux(path: str) -> str:
    """All panes of a tmux server: its pid, the pane's first process, when somebody last attached to the session ("": never)."""
    tmux = shutil.which("tmux", path="/usr/local/bin:/usr/bin:/bin")
    if tmux is None:
        return ""
    try:
        r = subprocess.run([tmux, "-S", path, "list-panes", "-a", "-F", "#{pid} #{pane_pid} #{session_last_attached}"], cwd="/",
                           env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):     # no answer is no proof: its panes are not touched, and reported
        return ""
    return r.stdout if r.returncode == 0 else ""


# --- limits ---

def default_limits(ram: int) -> Limits:
    return Limits(session=max(ram // 4, 2048 * MB), total=ram // 2, floor=ram // 8, procs=500)


def read_limits(path: str, ram: int) -> Limits:
    """The formulas of the plan, with what the file sets."""
    limits = default_limits(ram)
    try:
        with open(path, encoding="utf-8", opener=lambda p, flags: os.open(p, flags | NO_LINK)) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return limits
    except (OSError, ValueError) as err:
        raise LimitsError(f"{path}: {err}") from err
    if not isinstance(data, dict):
        raise LimitsError(f"{path}: not an object")
    least = {"session_mb": 64, "total_mb": 64, "floor_mb": 64, "procs": 20}
    for name, value in data.items():
        if name not in least:
            raise LimitsError(f"{path}: unknown limit {name!r}")
        if type(value) is not int or value < least[name]:
            raise LimitsError(f"{path}: {name} must be a whole number of at least {least[name]}, not {value!r}")
        field = name[:-3] if name.endswith("_mb") else name
        limits = limits._replace(**{field: value * MB if name.endswith("_mb") else value})
    if limits.floor > ram // 2:
        raise LimitsError(f"{path}: floor_mb is more than half of the memory")
    return limits


# --- the guard ---

class Guard:
    def __init__(self, data: str, folders: Sequence[str], *, dry_run: bool = False, proc: str = "/proc", notes: str = NOTES) -> None:
        self.data, self.dry_run, self.proc = data, dry_run, proc
        self.folders = {os.path.realpath(f) for f in folders}
        self.me, self.keeper, self.notes = os.getpid(), os.getppid(), notes
        self.shared = 0
        self._meminfo = os.open(f"{proc}/meminfo", os.O_RDONLY | os.O_CLOEXEC)
        self.ram, self.available = self._memory()
        self._shared_least = self._shared_last = self.shared
        self.limits_path = os.path.join(data, "memory_guard_limits.json")
        self._limits_stamp = self._stamp()
        self.limits = read_limits(self.limits_path, self.ram)
        self.limits_error = ""
        self.pidfd: Optional[bool] = None                         # None: not used yet
        self._facts: Dict[int, Tuple[Tuple[int, int, str], Facts]] = {}
        self._seen: Dict[int, Tuple[int, int]] = {}               # pid: (start, session) of all ever seen in a session
        self._dying: Dict[int, Tuple[int, float]] = {}            # pid: (start, since)
        self._stuck: Dict[int, int] = {}                          # pid: start; could not be ended
        self._foreign: Dict[int, Stat] = {}                       # nobody's at the last look
        self._args: Dict[int, Args] = {}
        self._panes: Dict[int, Tuple[float, Set[int]]] = {}       # tmux server: (when asked, panes nobody ever attached to)
        self._ending: Dict[str, float] = {}                       # container: since
        self._stuck_containers: Set[str] = set()
        self._build_ended = float("-inf")
        self._wchar: Dict[int, Tuple[int, int]] = {}              # pid: (start, bytes written so far)
        self._skip: Set[int] = set()                              # not to be chosen again from the current look
        self._told: Dict[str, float] = {}
        self._unwritten: List[str] = []
        self._events = 0
        self._last_beat = self._last_scan = self._last_full = float("-inf")
        self._full_available = self._scan_available = 0
        self._slowest = 0.0
        self._worked = time.monotonic()
        self._idle_floor = False
        self.stopping = False
        self.view = View({}, {}, {}, {}, {}, [], {}, {}, {}, 0, {})

    # reading

    def _memory(self) -> Tuple[int, int]:
        """(all, available) in bytes; also sets `shared`: all tmpfs files and other shared memory."""
        found = {b"Shmem:": 0}
        for line in os.pread(self._meminfo, 4096, 0).splitlines():
            if line.startswith((b"MemTotal:", b"MemAvailable:", b"Shmem:")):
                found[line[:line.index(b":") + 1]] = int(line.split()[1]) * 1024
        self.shared = found[b"Shmem:"]
        return found[b"MemTotal:"], found[b"MemAvailable:"]

    def _read_facts(self, stat: Stat) -> Facts:
        base = f"{self.proc}/{stat.pid}"
        try:
            pairs = [item.partition(b"=")[::2] for item in memcap.read_bytes(f"{base}/environ").split(b"\0")]
            env = {os.fsdecode(k): os.fsdecode(v) for k, v in pairs if k in ENV_READ}
            args = [os.fsdecode(a) for a in memcap.read_bytes(f"{base}/cmdline").split(b"\0")[:2]]
            exe = os.readlink(f"{base}/exe")
        except (FileNotFoundError, ProcessLookupError):
            return Facts(False, False, False, False, 0)
        except PermissionError:   # another user's, or one that hides itself: it can only count by its place in the tree
            return Facts(False, False, False, False, 0)
        claude_pid = env.get("CLAUDE_PID", "")
        marked = env.get(LAUNCH_MARK) == "1" and env.get("CLAUDE_CONFIG_DIR", "") in self.folders
        return Facts(marked=marked,
                     terminal=any(name in env for name in TERMINALS),
                     tool="CLAUDECODE" in env or "CLAUDE_PID" in env,
                     claude=_is_claude_program(stat.comm, exe, args),
                     claude_pid=int(claude_pid) if claude_pid.isdigit() else 0,
                     signed=not marked and self._signed(stat.pid),
                     remote="SSH_CONNECTION" in env, tmux=env.get("TMUX", ""))

    def _signed(self, pid: int) -> bool:
        """Has it the hard limits session_limit.sh sets, and nobody else."""
        lines = memcap.read_bytes(f"{self.proc}/{pid}/limits").splitlines()
        hard = {line[:25].strip(): line[25:].split()[1] for line in lines[1:] if len(line[25:].split()) > 1}
        data = hard.get(b"Max data size", b"")
        return data.isdigit() and int(data) % MB == SIGNED * 1024 and hard.get(b"Max core file size") == b"0"

    def _words(self, stat: Stat) -> List[str]:
        """Its command line, read once."""
        known = self._args.get(stat.pid)
        if known is None or (known.start, known.comm) != (stat.start, stat.comm):
            text = memcap.read_bytes(f"{self.proc}/{stat.pid}/cmdline")
            known = self._args[stat.pid] = Args(stat.start, stat.comm, [os.fsdecode(a) for a in text.split(b"\0")])
        return known.words

    def facts(self, stat: Stat) -> Facts:
        key = (stat.start, stat.env_start, stat.comm)
        known = self._facts.get(stat.pid)
        if known is None or known[0] != key:
            known = (key, self._read_facts(stat))
            self._facts[stat.pid] = known
        return known[1]

    def _is_claude(self, stat: Stat) -> bool:
        return stat.comm == "claude" or self.facts(stat).claude

    def _protected(self, stat: Stat) -> bool:
        return stat.pid <= 1 or stat.pid in (self.me, self.keeper) or stat.comm.startswith(WALLS) or self._is_claude(stat)

    def _read_procs(self, everything: bool) -> Dict[int, Stat]:
        """Every process; those that were nobody's at the last look only again with `everything` (or when their parent
        is gone): most of a host's processes, and none of a session's. A new process is always read."""
        if everything:
            return memcap.read_all(self.proc)
        pids = {int(name) for name in os.listdir(self.proc) if name.isdigit()}
        procs: Dict[int, Stat] = {}
        for pid in pids:
            known = self._foreign.get(pid)
            stat = known if known is not None and (known.ppid == 0 or known.ppid in pids) else memcap.read_stat(pid, self.proc)
            if stat is not None:
                procs[pid] = stat
        return procs

    def look(self, everything: bool = True) -> View:
        """The processes, sorted into sessions and commands."""
        procs = self._read_procs(everything)
        for old in [pid for pid in self._facts if pid not in procs]:
            del self._facts[old]
        self._args = {pid: args for pid, args in self._args.items() if pid in procs}
        self._panes = {pid: asked for pid, asked in self._panes.items() if pid in procs}
        panes: Dict[int, int] = {}
        children = memcap.children_of(procs)
        sessions: Dict[int, int] = {}
        group: Dict[int, int] = {}
        orphans: List[int] = []
        outside: List[int] = []
        order: List[int] = []
        # where a process stands: a session's pid, 0 (nobody's), -1 (behind a wall), -2 (an orphan's, its session comes below),
        # -3 (a tmux server a session's command started), -4 (in one of its panes that may be the owner's)
        place: Dict[int, int] = {}
        todo = [pid for pid, stat in procs.items() if stat.ppid not in procs]
        while todo:
            pid = todo.pop()
            stat, facts = procs[pid], self.facts(procs[pid])
            # a parent that ended during this look: what was above it is unknown, so it is nobody's until the next one
            lost_parent = stat.ppid != 0 and stat.ppid not in procs
            above = place.get(stat.ppid, -1 if lost_parent else 0)
            seen = self._seen.get(pid)
            claude, wall = self._is_claude(stat), stat.comm.startswith(WALLS)
            here = above
            mine = (facts.marked or facts.signed) and pid not in (self.me, self.keeper) and not wall
            if above <= 0 and above != -2:
                if claude and facts.marked and not facts.tool and not facts.terminal:
                    here = pid
                    sessions[pid] = 0
                elif above == -3:
                    if not wall and not facts.remote and pid in self._never_attached(stat.ppid, facts.tmux):
                        here = -2
                        orphans.append(pid)
                        panes[pid] = stat.ppid
                    else:
                        here = -4
                elif (above == 0 or lost_parent) and not wall and seen is not None and seen[0] == stat.start \
                        and pid not in (self.me, self.keeper):
                    here = seen[1]
                    orphans.append(pid)
                elif above == 0 and mine and not facts.terminal:
                    here = -2
                    orphans.append(pid)
                elif above == 0 and stat.comm.startswith("tmux") and not facts.terminal \
                        and (facts.signed or (facts.marked and facts.tool)):
                    here = -3
                elif mine and not claude and not lost_parent and above != -4:
                    outside.append(pid)
            if here == -4 and not claude and not wall:
                outside.append(pid)
            if here not in (0, -1, -3, -4) and here != pid:
                group[pid] = here
                order.append(pid)
            place[pid] = -3 if here == -3 else -1 if wall or (claude and here in (0, -1, -4)) else here
            todo.extend(children.get(pid, []))
        # an orphan and all below it belong to the session of the claude that started it, or to one that has ended
        for pid in order:
            if group[pid] == -2:
                above = group.get(procs[pid].ppid, -2)
                starter = self.facts(procs[pid]).claude_pid or UNKNOWN
                its = group.get(starter, starter)
                group[pid] = above if above != -2 else its if its != -2 else starter
        self._foreign = {pid: procs[pid] for pid, where in place.items() if where in (0, -1, -3, -4) and pid not in group}
        self._seen = {pid: (procs[pid].start, group[pid]) for pid in group}

        size = {pid: 0 if procs[pid].state in "ZX" else memcap.read_size(pid, self.proc) for pid in group}
        for pid in sessions:
            sessions[pid] = memcap.read_size(pid, self.proc)
        written = self._shared_memory(procs, order, size)
        self._give_the_unknown_a_session(sessions, group, size)
        units = self._units(procs, children, group, order, set(orphans))
        containers = self._containers(procs, children, sessions, group, size)
        builds, steps = self._builds(procs, children, units)
        return View(procs, sessions, group, size, units, outside, panes, containers, builds, steps, written)

    def _give_the_unknown_a_session(self, sessions: Dict[int, int], group: Dict[int, int], size: Dict[int, int]) -> None:
        """What names no session counts to the only one, else to the one whose commands use most: on its own it would be a cap more."""
        if UNKNOWN not in group.values() or not sessions:
            return
        used = dict.fromkeys(sorted(sessions), 0)
        for pid, session in group.items():
            if session in used:
                used[session] += size[pid]
        biggest = max(used, key=lambda s: used[s])
        for pid, session in group.items():
            if session == UNKNOWN:
                group[pid] = biggest

    def _never_attached(self, server: int, tmux: str) -> Set[int]:
        """The panes (first process) of the tmux sessions of this server nobody has ever attached to: a session's command can
        only make them, the owner works in one he has attached to."""
        path = tmux.partition(",")[0]
        now = time.monotonic()
        known = self._panes.get(server)
        if known is None or now - known[0] > PANES_FRESH:
            never: Set[int] = set()
            ever: Set[int] = set()
            for line in (_ask_tmux(path) if os.path.isabs(path) else "").splitlines():
                words = line.split()
                if len(words) in (2, 3) and words[0] == str(server) and words[1].isdigit():
                    (never if len(words) == 2 else ever).add(int(words[1]))
            known = self._panes[server] = (now, never - ever)
        return known[1]

    def _below(self, pid: int, children: Dict[int, List[int]]) -> List[int]:
        found: List[int] = []
        todo = list(children.get(pid, []))
        while todo:
            pid = todo.pop()
            found.append(pid)
            todo.extend(children.get(pid, []))
        return found

    def _containers(self, procs: Dict[int, Stat], children: Dict[int, List[int]], sessions: Dict[int, int], group: Dict[int, int],
                    size: Dict[int, int]) -> Dict[str, Container]:
        """Those with a note of tool_shim.py whose session still runs."""
        found: Dict[str, Container] = {}
        try:
            noted = set(os.listdir(self.notes))
        except FileNotFoundError:
            return found
        except OSError as err:
            self._event("error", key="notes", what=f"the notes of the containers can't be read: {err}")
            return found
        if not noted:
            return found
        for pid, stat in procs.items():
            if not stat.comm.startswith("containerd-shim"):
                continue
            words = self._words(stat)
            container = next((b for a, b in zip(words, words[1:]) if a == "-id"), "")
            if container not in noted:
                continue
            try:
                with open(os.path.join(self.notes, container), encoding="ascii") as fh:
                    doc = json.load(fh)
                maker, start, path, called = int(doc["session"]), int(doc["start"]), str(doc["socket"]), str(doc.get("name") or "")
            except FileNotFoundError:      # taken away just now: tool_shim.py removes the notes of old containers
                continue
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
                self._event("error", key=f"note {container}", what=f"the note of the container {container[:12]} can't be read: {err!r}")
                continue
            starter = procs.get(maker)
            if starter is None or starter.start != start:
                continue
            session = starter.pid if starter.pid in sessions else group.get(starter.pid, 0)
            if session in sessions:
                pids = self._below(pid, children)
                size.update({p: memcap.read_size(p, self.proc) for p in pids})
                found[container] = Container(session, pids, sum(size[p] for p in pids), path, called)
        return found

    def _builds(self, procs: Dict[int, Stat], children: Dict[int, List[int]],
                units: Dict[Tuple[int, int], List[int]]) -> Tuple[Dict[Tuple[int, int], int], int]:
        """The steps of image builds are the only children of dockerd that runc starts directly (a container has a shim)."""
        steps = [p for pid, stat in procs.items() if stat.comm == "dockerd" for run in children.get(pid, [])
                 if procs[run].comm.startswith("runc") for p in self._below(run, children)]
        total = sum(memcap.read_size(p, self.proc) for p in steps)
        if not total:
            return {}, 0
        unit_of = {pid: key for key, pids in units.items() for pid in pids}
        builders = [stat for stat in procs.values() if stat.comm in ("docker", "docker-buildx", "docker-compose") and stat.state not in "ZX"
                    and _is_building(stat.comm, self._words(stat))]
        if not builders or any(b.pid not in unit_of for b in builders):
            return {}, total
        return {unit_of[max(builders, key=lambda b: (b.start, b.pid)).pid]: total}, total

    def _container_memory(self, pid: int) -> Optional[int]:
        """What the container of this process uses, every page once: of its cgroup, since its processes are mostly another user's.
        None: not to be read."""
        for line in memcap.read_bytes(f"{self.proc}/{pid}/cgroup").decode("utf-8", "replace").splitlines():
            _, kinds, path = (line.split(":", 2) + ["", ""])[:3]
            if "memory" not in kinds.split(",") and line[:3] != "0::":
                continue
            folder = f"{CGROUPS}/memory{path}" if kinds else f"{CGROUPS}{path}"
            words = [row.split() for row in memcap.read_bytes(f"{folder}/memory.stat").splitlines()]
            stat = {w[0]: int(w[1]) for w in words if len(w) == 2 and w[1].isdigit()}
            if kinds and b"total_rss" in stat:
                return stat[b"total_rss"] + stat.get(b"total_shmem", 0) + stat.get(b"total_swap", 0)
            swap = memcap.read_bytes(f"{folder}/memory.swap.current").strip()
            if not kinds and b"anon" in stat:
                return stat[b"anon"] + stat.get(b"shmem", 0) + (int(swap) if swap.isdigit() else 0)
        return None

    def _count_shared_once(self, view: View) -> None:
        """Take off the sizes of this look what several processes share; a container's is asked as a whole."""
        for pid in view.group:
            view.size[pid] -= min(view.size[pid], memcap.counted_twice(pid, self.proc))
        for name, box in view.containers.items():
            used = self._container_memory(box.pids[0]) if box.pids else None
            if used is not None and used < box.size:
                view.containers[name] = box._replace(size=used)

    def _shared_memory(self, procs: Dict[int, Stat], order: List[int], size: Dict[int, int]) -> Dict[int, int]:
        """Add the open files in shared memory to the size of the process that writes them; -> what each has written since the
        last look, if shared memory grew by enough. Nothing to do while there is hardly more of it than there ever was."""
        self._shared_least = min(self._shared_least, self.shared)
        grown, self._shared_last = self.shared - self._shared_last, self.shared
        if self.shared - self._shared_least < SHARED_GROWN:
            self._wchar = {}
            return {}
        devices = self._shared_devices()
        counted: Set[Tuple[int, int]] = set()
        written: Dict[int, int] = {}
        before, self._wchar = self._wchar, {}
        for pid in order:
            held = self._held(pid, devices, counted)
            if held:
                status = memcap.read_bytes(f"{self.proc}/{pid}/status").splitlines()
                mapped = sum(int(line.split()[1]) * 1024 for line in status if line.startswith(b"RssShmem:"))
                size[pid] += held - min(held, mapped)
            total = next((int(line.split()[1]) for line in memcap.read_bytes(f"{self.proc}/{pid}/io").splitlines()
                          if line.startswith(b"wchar:")), -1)
            if total < 0:        # gone, or not for this user to read: what it has written is not known
                continue
            start = procs[pid].start
            self._wchar[pid] = (start, total)
            if grown >= WRITTEN_MIN and pid in before and before[pid][0] == start:
                written[pid] = total - before[pid][1]
        return written

    def _shared_devices(self) -> Set[int]:
        fd = os.memfd_create("guard")
        try:
            found = {os.fstat(fd).st_dev}
        finally:
            os.close(fd)
        for line in memcap.read_bytes("/proc/self/mounts").splitlines():
            words = line.split()
            if len(words) > 2 and words[2] == b"tmpfs":
                try:
                    found.add(os.stat(words[1]).st_dev)
                except OSError:      # another user's
                    pass
        return found

    def _held(self, pid: int, devices: Set[int], counted: Set[Tuple[int, int]]) -> int:
        """Bytes in shared memory files it has open for writing, each file counted once per look."""
        total = 0
        try:
            for fd in os.listdir(f"{self.proc}/{pid}/fd"):
                try:
                    info = os.stat(f"{self.proc}/{pid}/fd/{fd}")
                except OSError:      # closed meanwhile
                    continue
                if not st_mode.S_ISREG(info.st_mode) or info.st_dev not in devices or (info.st_dev, info.st_ino) in counted:
                    continue
                flags = next((line.split()[1] for line in memcap.read_bytes(f"{self.proc}/{pid}/fdinfo/{fd}").splitlines()
                              if line.startswith(b"flags:")), b"0")
                if int(flags, 8) & os.O_ACCMODE != os.O_RDONLY:
                    counted.add((info.st_dev, info.st_ino))
                    total += info.st_blocks * 512
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            pass
        return total

    def _units(self, procs: Dict[int, Stat], children: Dict[int, List[int]], group: Dict[int, int], order: List[int],
               orphans: Set[int]) -> Dict[Tuple[int, int], List[int]]:
        """The commands: the biggest trees with nothing protected in them."""
        clean: Dict[int, bool] = {}
        for pid in reversed(order):   # children come after their parent in `order`
            clean[pid] = (not self._protected(procs[pid])
                          and all(clean.get(c, not self._protected(procs[c])) for c in children.get(pid, [])))
        units: Dict[Tuple[int, int], List[int]] = {}
        key: Dict[int, int] = {}
        for pid in order:
            stat = procs[pid]
            if not clean[pid]:
                continue
            if stat.ppid in key and pid not in orphans:
                key[pid] = key[stat.ppid]
            elif pid in orphans:      # the leftovers of one Bash call share its process session, and so its command
                claude = procs.get(group[pid])
                key[pid] = stat.sid if stat.sid > 1 and (claude is None or stat.sid != claude.sid) else pid
            else:
                key[pid] = pid
            if stat.state not in "ZX":
                units.setdefault((group[pid], key[pid]), []).append(pid)
        return units

    # ending

    def _signal(self, stat: Stat, sig: int) -> bool:
        """Signal this very process if it is still the one that was looked at; False: it is gone or not to be touched.
        The handle comes first, then the check: from then on a reused pid can't be hit."""
        if stat.pid <= 1 or stat.pid == self.me:
            raise RuntimeError(f"refused to signal pid {stat.pid}")
        try:
            fd = _open_pidfd(stat.pid)
        except ProcessLookupError:
            return False
        try:
            self.pidfd = fd >= 0
            now = memcap.read_stat(stat.pid, self.proc)
            if now is None or now.start != stat.start or now.state in "ZX" or self._protected(now):
                return False
            _send(fd, stat.pid, sig)
            return True
        except ProcessLookupError:
            return False
        finally:
            if fd >= 0:
                os.close(fd)

    def _usable(self, pid: int, view: View) -> bool:
        start = view.procs[pid].start
        return pid not in self._skip and self._stuck.get(pid) != start and self._dying.get(pid, (None, 0.0))[0] != start

    def _victims(self, view: View) -> List[Victim]:
        found = []
        for (session, key), pids in view.units.items():
            left = [p for p in pids if self._usable(p, view)]
            if left:
                found.append(Victim(session, key, sum(view.size[p] for p in left) + view.builds.get((session, key), 0), left))
        for name, box in view.containers.items():
            if name not in self._ending and name not in self._stuck_containers and box.pids:
                found.append(Victim(box.session, box.pids[0], box.size, box.pids, name))
        return found

    def _broken(self, view: View, victims: List[Victim]) -> List[Broken]:
        """Every limit that is broken, the most urgent first."""
        limits = self.limits
        found: List[Broken] = []
        by_size = max(victims, key=lambda v: v.size, default=None)
        fresh = time.monotonic() - END_WAIT
        freed = sum(view.size.get(p, 0) for p, (_, since) in self._dying.items() if since > fresh) \
            + sum(box.size for name, box in view.containers.items() if self._ending.get(name, fresh) > fresh)
        builds = {key: used for key, used in view.builds.items() if any(self._usable(p, view) for p in view.units[key])}
        if time.monotonic() - self._build_ended < END_WAIT and not builds:
            freed += view.steps        # the build command has ended, its steps are about to
        if self.available + freed < limits.floor:
            enough = by_size if by_size and by_size.size >= FLOOR_VICTIM_MIN else None
            if enough is None and view.written:
                wrote = {id(v): sum(view.written.get(p, 0) for p in v.pids) for v in victims}
                writer = max(victims, key=lambda v: wrote[id(v)], default=None)
                enough = writer if writer and wrote[id(writer)] >= WRITTEN_MIN else None
            found.append(Broken("floor", limits.floor, self.available, enough))
        sizes: Dict[int, int] = {}
        counts: Dict[int, int] = {}
        for pid, session in view.group.items():
            if self._usable(pid, view) and view.procs[pid].state not in "ZX":
                sizes[session] = sizes.get(session, 0) + view.size[pid]
                counts[session] = counts.get(session, 0) + 1
        for (session, _key), used in builds.items():
            sizes[session] = sizes.get(session, 0) + used
        for name, box in view.containers.items():
            if name not in self._ending and name not in self._stuck_containers:
                sizes[box.session] = sizes.get(box.session, 0) + box.size
        for session, used in sizes.items():
            own = [v for v in victims if v.session == session]
            if used > limits.session:
                found.append(Broken("session", limits.session, used, max(own, key=lambda v: v.size, default=None)))
            if counts.get(session, 0) > limits.procs:
                found.append(Broken("procs", limits.procs, counts[session], max(own, key=lambda v: len(v.pids), default=None)))
        if sum(sizes.values()) > limits.total:
            found.append(Broken("total", limits.total, sum(sizes.values()), by_size))
        return found

    def act(self, view: View) -> None:
        """End commands until no limit is broken any more."""
        now = time.monotonic()
        for pid, (start, since) in list(self._dying.items()):
            stat = view.procs.get(pid)
            if stat is None or stat.start != start or stat.state in "ZX":
                del self._dying[pid]
            elif now - since > END_TOLD:
                del self._dying[pid]
                self._not_ended(stat, f"still there {END_TOLD:.0f} s after SIGKILL (state {stat.state})")
        for pid, start in list(self._stuck.items()):
            if pid not in view.procs or view.procs[pid].start != start:
                del self._stuck[pid]
        self._stuck_containers &= set(view.containers)
        for name, since in list(self._ending.items()):
            if name not in view.containers:
                del self._ending[name]
            elif now - since > END_TOLD:
                del self._ending[name]
                self._container_not_ended(name, f"still there {END_TOLD:.0f} s after docker was told to end it")

        self._idle_floor = False
        self._skip = set()
        shared_once = False     # asked when a cap is the reason, once per look
        floor_done = False      # one victim per pass at the floor: the next pass, 0.1 s later, sees what that has freed
        while True:
            broken = [b for b in self._broken(view, self._victims(view)) if not (floor_done and b.limit == "floor")]
            for item in broken:
                if item.limit in ("session", "total") and not shared_once:
                    shared_once = True
                    self._count_shared_once(view)
                    break     # and measure again
                about: Dict[str, Any] = {"limit": item.limit}
                if item.limit == "floor":
                    about["shared_mb"] = self.shared // MB
                about.update({"allowed": item.allowed, "measured": item.measured} if item.limit == "procs"
                             else {"allowed_mb": item.allowed // MB, "measured_mb": item.measured // MB})
                if item.victim is None:
                    if item.limit == "floor" and not self._told_lately("no_victim floor"):
                        about.update(self._biggest_other(view))
                    self._event("no_victim", key=f"no_victim {item.limit}", **about)
                elif self.dry_run:
                    self._event("would_end", key=f"would_end {item.victim.session} {item.victim.key}", **about,
                                **self._describe(view, item.victim))
                else:
                    self._end(view, item.victim, about)
                    floor_done = floor_done or item.limit == "floor"
                    break     # and measure again without it
                self._idle_floor = self._idle_floor or item.limit == "floor"
            else:
                return

    def _end(self, view: View, victim: Victim, about: Dict[str, Any]) -> None:
        """Stop the whole command first (then none of it can fork away), then kill it. Told afterwards: writing can block."""
        if victim.container:
            self._end_container(view, victim, about)
            return
        if not self._still_a_sessions(view, victim):
            self._skip.update(victim.pids)
            return
        if (victim.session, victim.key) in view.builds:
            self._build_ended = time.monotonic()
        targets: Dict[int, Stat] = {}
        failed: Dict[int, str] = {}
        described: Dict[str, Any] = {}
        new = [view.procs[p] for p in victim.pids]
        deadline = time.monotonic() + STOP_WAIT
        try:
            while new:
                for stat in new:
                    targets[stat.pid] = stat
                    self._try(stat, signal.SIGSTOP, failed)
                if not described:
                    described = self._describe(view, victim)
                if time.monotonic() > deadline:
                    break
                again = self.look(everything=False)
                new = [again.procs[p] for p in again.units.get((victim.session, victim.key), ())
                       if p not in targets or targets[p].start != again.procs[p].start]
        finally:      # whatever went wrong: nothing stays behind stopped
            now = time.monotonic()
            for stat in targets.values():
                if self._try(stat, signal.SIGKILL, failed):
                    self._dying[stat.pid] = (stat.start, now)
        for pid, why in failed.items():
            self._not_ended(targets[pid], why)
        self._skip.update(targets)    # also what ended by itself or is protected now: not chosen again from this look
        if any(pid in self._dying for pid in targets):
            self._event("ended", **about, **described, processes=len(targets))

    def _still_a_sessions(self, view: View, victim: Victim) -> bool:
        """Somebody may have attached to a tmux session since tmux was last asked: then its panes are his."""
        for pid in victim.pids:
            if pid in view.panes:
                self._panes.pop(view.panes[pid], None)
                if pid not in self._never_attached(view.panes[pid], self.facts(view.procs[pid]).tmux):
                    return False
        return True

    def _end_container(self, view: View, victim: Victim, about: Dict[str, Any]) -> None:
        described = self._describe(view, victim)
        try:
            status = _docker_kill(view.containers[victim.container].socket, victim.container)
        except (OSError, ValueError, IndexError) as err:
            self._container_not_ended(victim.container, f"docker did not end it: {type(err).__name__}: {err}")
            return
        if status not in (204, 404, 409):      # 404, 409: it has ended by itself
            self._container_not_ended(victim.container, f"docker did not end it: status {status}")
            return
        self._ending[victim.container] = time.monotonic()
        if status == 204:
            self._event("ended", **about, **described, processes=len(victim.pids), container=victim.container[:12],
                        container_name=view.containers[victim.container].name)

    def _container_not_ended(self, name: str, why: str) -> None:
        self._stuck_containers.add(name)
        self._event("not_ended", pid=0, program="docker", container=name[:12], why=f"container {name[:12]}: {why}")

    def _try(self, stat: Stat, sig: int, failed: Dict[int, str]) -> bool:
        try:
            return self._signal(stat, sig)
        except OSError as err:
            failed[stat.pid] = str(err)
            return False

    def _not_ended(self, stat: Stat, why: str) -> None:
        self._stuck[stat.pid] = stat.start
        self._event("not_ended", pid=stat.pid, program=stat.comm, why=why)

    def _biggest_other(self, view: View) -> Dict[str, Any]:
        """The program outside the sessions that uses most: for whoever has to free memory when the guard can't. Its name only."""
        sizes = {pid: memcap.read_size(pid, self.proc) for pid in view.procs if pid not in view.size and pid not in view.sessions}
        biggest = max(sizes, key=lambda p: sizes[p], default=None)
        if biggest is None:
            return {}
        return {"other_program": view.procs[biggest].comm, "other_pid": biggest, "other_mb": sizes[biggest] // MB}

    def _describe(self, view: View, victim: Victim) -> Dict[str, Any]:
        """For the event file: the program's name only, a command line may hold a password."""
        biggest = max(victim.pids, key=lambda p: view.size[p])
        try:
            cwd = os.readlink(f"{self.proc}/{victim.session}/cwd") if victim.session in view.sessions else ""
        except OSError:       # the session ended just now; its folder only names the project
            cwd = ""
        return {"session_pid": victim.session, "session_cwd": cwd, "pid": biggest, "program": view.procs[biggest].comm,
                "size_mb": victim.size // MB}

    # telling

    def _told_lately(self, key: str) -> bool:
        return time.monotonic() - self._told.get(key, float("-inf")) < REPEAT

    def _event(self, kind: str, key: str = "", **more: Any) -> None:
        """One line in the event file; with a key, the same one only every REPEAT seconds."""
        if key:
            if self._told_lately(key):
                return
            now = time.monotonic()
            self._told = {k: t for k, t in self._told.items() if now - t < REPEAT}
            self._told[key] = now
        self._events += 1
        line = json.dumps({"id": f"{self.me}-{self._events}", "at": _now(), "kind": kind, **more})
        self._unwritten = [*self._unwritten[-99:], line]

    def _write_events(self) -> None:
        """Raises when the data folder can't be written: the lines stay, the pass has failed, the heartbeat goes stale."""
        if not self._unwritten:
            return
        path = os.path.join(self.data, "memory_guard_events.jsonl")
        if os.path.exists(path) and os.path.getsize(path) > EVENTS_MAX:
            os.replace(path, path + ".1")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | NO_LINK, 0o600)
        try:
            data = "".join(line + "\n" for line in self._unwritten).encode()
            if os.write(fd, data) != len(data):
                raise OSError(errno.ENOSPC, "event file written in part")
        finally:
            os.close(fd)
        self._unwritten = []

    def heartbeat(self, **more: Any) -> None:
        view = self.view
        sessions = [{"pid": s, "claude_mb": view.sessions.get(s, 0) // MB, "ended": s not in view.sessions,
                     "tools_mb": sum(view.size[p] for p, g in view.group.items() if g == s) // MB,
                     "processes": sum(1 for g in view.group.values() if g == s)}
                    for s in sorted({*view.sessions, *view.group.values()})]
        beat = {"at": _now(), "pid": self.me, "dry_run": self.dry_run, "available_mb": self.available // MB, "ram_mb": self.ram // MB,
                "limits": {"session_mb": self.limits.session // MB, "total_mb": self.limits.total // MB,
                           "floor_mb": self.limits.floor // MB, "procs": self.limits.procs},
                "limits_error": self.limits_error, "sessions": sessions, "tools_mb": sum(view.size.values()) // MB,
                "outside": len(view.outside), "containers": len(view.containers), "builds_mb": sum(view.builds.values()) // MB,
                "shared_mb": self.shared // MB, "not_ended": sorted(self._stuck), "events": self._events,
                "pidfd": self.pidfd, "slowest_pass_ms": round(self._slowest * 1000, 1), **more}
        path = os.path.join(self.data, "memory_guard.json")
        try:
            os.unlink(path + ".new")         # a new file each time: what lies there may be a link
        except FileNotFoundError:
            pass
        with open(path + ".new", "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags | NO_LINK, 0o600)) as fh:
            json.dump(beat, fh)
        os.replace(path + ".new", path)
        self._slowest = 0.0

    # running

    def _stamp(self) -> Tuple[int, ...]:
        try:
            info = os.lstat(self.limits_path)
        except FileNotFoundError:
            return ()
        return (info.st_mtime_ns, info.st_ino, info.st_size)

    def _refresh_limits(self) -> None:
        """A wrong file is an error in the heartbeat and an event; the limits that were valid go on protecting."""
        stamp = self._stamp()
        if stamp == self._limits_stamp:
            return
        self._limits_stamp = stamp
        try:
            self.limits, self.limits_error = read_limits(self.limits_path, self.ram), ""
        except LimitsError as err:
            self.limits_error = str(err)
            self._event("error", what=f"limits not taken over: {err}")

    def tick(self) -> None:
        """What the loop does every TICK."""
        now = time.monotonic()
        self.available = self._memory()[1]
        if now - self._last_scan < SCAN and self.available >= self._scan_available - FULL_DROP \
                and (self.available >= self.limits.floor or self._idle_floor):
            return
        self._last_scan, self._scan_available = now, self.available
        everything = now - self._last_full >= FULL_SCAN or self.available < self._full_available - FULL_DROP
        if everything:
            self._last_full, self._full_available = now, self.available
        self.view = self.look(everything)
        self.act(self.view)
        self._worked = time.monotonic()
        outside = sum(memcap.read_size(p, self.proc) for p in self.view.outside)
        if outside > self.limits.session:
            self._event("outside", key="outside", size_mb=outside // MB, pids=self.view.outside[:20])
        self._slowest = max(self._slowest, time.monotonic() - now)
        self._refresh_limits()
        self._write_events()
        if now - self._last_beat >= BEAT:
            self.heartbeat()
            self._last_beat = now

    def stop(self, _sig: int, _frame: object) -> None:
        """The signal handler: the pass that is running is finished first, so nothing stays behind stopped."""
        self.stopping = True

    def run(self) -> None:
        self._event("started", dry_run=self.dry_run)
        while not self.stopping:
            try:
                self.tick()
            except Exception as err:
                # told, and no heartbeat meanwhile (so it goes stale); a folder that can't be written doesn't stop the guarding
                self._event("error", key=f"pass {type(err).__name__} {err}"[:200], what=traceback.format_exc()[-1500:])
                try:
                    self._write_events()     # now: no later pass may work, and the next guard doesn't know the cause
                except OSError:              # this was what failed: the lines stay
                    pass
                if time.monotonic() - self._worked > FAILING_EXIT:
                    raise
            time.sleep(TICK)
        self._event("stopped")
        self._write_events()
        self.heartbeat(stopped=True)


def _is_claude_program(comm: str, exe: str, args: List[str]) -> bool:
    exe = exe[:-len(" (deleted)")] if exe.endswith(" (deleted)") else exe
    if os.path.basename(exe) == "claude" or "/claude/versions/" in exe:
        return os.path.basename(args[0]) not in EMBEDDED
    script = args[1] if len(args) > 1 and os.path.basename(exe) in ("node", "bun") else ""
    return os.path.basename(script) == "claude" or "/claude-code/" in script


def _is_building(comm: str, words: List[str]) -> bool:
    """May this docker program be building an image: rather yes, a `compose up` can."""
    if any(w in ("build", "bake", "--build") for w in words):
        return True
    return (comm == "docker-compose" or "compose" in words) and any(w in ("up", "run", "create", "watch") for w in words)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def keep_heap() -> None:
    """Let the C heap keep about 8 MB of touched memory, so that a pass needs nothing new from a full host."""
    libc = ctypes.CDLL(None)
    if not hasattr(libc, "mallopt"):    # musl
        return
    libc.mallopt(-1, 64 * MB)           # M_TRIM_THRESHOLD: never give it back
    libc.mallopt(-3, 32 * MB)           # M_MMAP_THRESHOLD (32 MB is the most it takes): from the heap
    block = b"x" * (8 * MB)
    del block


def normal_oom_score() -> None:
    """A tool shell's oom_score_adj (900) must not make the guard, or its keeper, the kernel's first choice."""
    with open("/proc/self/oom_score_adj", "r+", encoding="ascii") as fh:
        if int(fh.read()) > 0:
            fh.seek(0)
            fh.write("0")


def check(data: str, folders: Sequence[str]) -> int:
    try:
        Guard(data, folders).look()
    except LimitsError as err:
        print(f"memory_guard: {err}", file=sys.stderr)
        return 2
    if not os.access(data, os.R_OK | os.W_OK | os.X_OK):
        print(f"memory_guard: {data} is not writable", file=sys.stderr)
        return 1
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="memory_guard.py", description="End runaway commands of AFClaude's sessions.")
    parser.add_argument("--data", required=True, help="AFClaude's data folder: limits, heartbeat, events, lock")
    parser.add_argument("--config-dir", action="append", required=True, help="AFClaude's own Claude folder (repeat for more)")
    parser.add_argument("--dry-run", action="store_true", help="only report what it would end")
    parser.add_argument("--check", action="store_true", help="only see whether it could run")
    args = parser.parse_args(argv)
    for folder in (args.data, *args.config_dir):
        if not os.path.isabs(folder) or not os.path.isdir(folder):
            parser.error(f"not an absolute path of a folder: {folder}")
    if args.check:
        return check(args.data, args.config_dir)
    lock = os.open(os.path.join(args.data, "memory_guard.lock"), os.O_RDWR | os.O_CREAT | NO_LINK, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("memory_guard: already running", file=sys.stderr)
        return 0
    try:
        guard = Guard(args.data, args.config_dir, dry_run=args.dry_run)
    except LimitsError as err:
        print(f"memory_guard: {err}", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, guard.stop)
    signal.signal(signal.SIGINT, guard.stop)
    normal_oom_score()
    keep_heap()
    guard.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
