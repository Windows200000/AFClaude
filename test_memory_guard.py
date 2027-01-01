"""memory_guard.py: a /proc made of files and patched signal calls. Nothing here signals a real process, except the
RealRun classes, which start everything in a PID namespace of their own, with at most 600 MB."""

from __future__ import annotations

import errno
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import memory_guard
from memory_guard import MB, Guard, LimitsError

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = "/srv/afc/.claude-afclaude"
MARKS = {"CLAUDE_CONFIG_DIR": FOLDER, "CLAUDE_GUARD_DISABLE": "1"}
GB = 1024
SESSION = 1000     # the claude of the AFClaude session in most tests


def tool_env(claude: int = SESSION, **more: str) -> Dict[str, str]:
    return {**MARKS, "CLAUDECODE": "1", "CLAUDE_PID": str(claude), **more}


class Host(unittest.TestCase):
    """A fake /proc of a 24 GB host: init (1), tmux (900) with AFClaude's session (1000) in it."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="memguard-")
        self.addCleanup(shutil.rmtree, self.dir)
        self.proc, self.data = os.path.join(self.dir, "proc"), os.path.join(self.dir, "data")
        os.mkdir(self.proc)
        os.mkdir(self.data)
        self.sent: List[Tuple[int, int]] = []
        self.starts: Dict[int, int] = {}
        self.unkillable: Dict[int, int] = {}       # pid: errno of the signal
        self.survives: set[int] = set()
        self.before_send: Dict[int, Any] = {}      # pid: called when its handle has been opened
        for patch in (mock.patch.object(memory_guard, "_open_pidfd", self._open), mock.patch.object(memory_guard, "_send", self._send),
                      mock.patch.object(memory_guard.memcap, "_signal", side_effect=AssertionError("memcap signals")),
                      mock.patch.object(os, "killpg", side_effect=AssertionError("killpg")),
                      mock.patch.object(os, "kill", side_effect=AssertionError("kill")),
                      mock.patch.object(signal, "pidfd_send_signal", side_effect=AssertionError("pidfd"), create=True)):
            patch.start()
            self.addCleanup(patch.stop)
        self.memory(16 * GB)
        self.add(1, 0, "systemd")
        self.add(900, 1, "tmux: server")
        self.add(SESSION, 900, "claude", env=MARKS, mb=300)
        self._guard: Optional[Guard] = None

    def _open(self, pid: int) -> int:
        self.before_send.pop(pid, lambda: None)()
        if not os.path.isdir(f"{self.proc}/{pid}"):
            raise ProcessLookupError
        return -1

    def _send(self, fd: int, pid: int, sig: int) -> None:
        self.sent.append((pid, sig))
        if pid in self.unkillable:
            raise OSError(self.unkillable[pid], os.strerror(self.unkillable[pid]))
        if sig == signal.SIGKILL and pid not in self.survives:
            self.gone(pid)

    def memory(self, available_mb: int) -> None:
        with open(f"{self.proc}/meminfo", "r+" if os.path.exists(f"{self.proc}/meminfo") else "w") as fh:
            fh.write(f"MemTotal: {24 * GB * 1024:>12} kB\nMemFree: 1 kB\nMemAvailable: {available_mb * 1024:>12} kB\n")

    def add(self, pid: int, ppid: int, comm: str, *, mb: int = 1, env: Optional[Dict[str, str]] = None, sid: int = 0,
            state: str = "S", start: int = 0, exe: str = "", file_mb: int = 0, args: Tuple[str, ...] = ()) -> int:
        base = f"{self.proc}/{pid}"
        os.makedirs(base, exist_ok=True)
        start = self.starts[pid] = start or self.starts.get(pid) or 5000 + pid
        environ = "".join(f"{k}={v}\0" for k, v in (env or {}).items())
        fields = [state, ppid, pid, sid or pid] + [0] * 15 + [start] + [0] * 27 + [hash(environ) % 10 ** 9 + 1, 0]
        for name, text in (("stat", f"{pid} ({comm}) " + " ".join(map(str, fields)) + "\n"),
                           ("status", f"Name: x\nVmRSS: {(mb + file_mb) * 1024} kB\nRssAnon: {mb * 1024 // 2} kB\nRssFile: {file_mb * 1024} kB\n"
                                      f"RssShmem: 0 kB\nVmSwap: {mb * 1024 // 2} kB\n"),
                           ("environ", environ), ("cmdline", "\0".join(args or (comm,)) + "\0")):
            with open(f"{base}/{name}", "w") as fh:
                fh.write(text)
        if os.path.lexists(f"{base}/exe"):
            os.unlink(f"{base}/exe")
        os.symlink(exe or f"/usr/bin/{comm}", f"{base}/exe")
        if not os.path.lexists(f"{base}/cwd"):
            os.symlink("/srv/afc/project", f"{base}/cwd")
        return pid

    def tool(self, pid: int, ppid: int = SESSION, mb: int = 1, **more: Any) -> int:
        more.setdefault("env", tool_env())
        return self.add(pid, ppid, more.pop("comm", "python3"), mb=mb, **more)

    def shares(self, pid: int, pss_mb: int) -> None:
        """What is its own when the pages it shares are counted once among all that have them."""
        with open(f"{self.proc}/{pid}/smaps_rollup", "w") as fh:
            fh.write(f"0-1 ---p 0 00:00 0 [rollup]\nRss: 9 kB\nPss: {(pss_mb + 3000) * 1024} kB\nPss_Anon: {pss_mb * 1024} kB\n"
                     f"Pss_File: {3000 * 1024} kB\nPss_Shmem: 0 kB\nSwapPss: 0 kB\n")

    def gone(self, pid: int) -> None:
        shutil.rmtree(f"{self.proc}/{pid}", ignore_errors=True)

    def limits(self, **values: Any) -> None:
        with open(f"{self.data}/memory_guard_limits.json", "w") as fh:
            json.dump(values, fh)

    def guard(self, dry_run: bool = False) -> Guard:
        if self._guard is None:
            self._guard = Guard(self.data, [FOLDER], dry_run=dry_run, proc=self.proc)
        return self._guard

    def tick(self, seconds: float = 2.1, **options: Any) -> List[Dict[str, Any]]:
        """One pass, `seconds` later than the last one; the events it wrote."""
        guard = self.guard(**options)
        guard._last_scan -= seconds
        guard._last_full -= seconds
        guard._dying = {p: (start, since - seconds) for p, (start, since) in guard._dying.items()}
        before = len(self.events())
        guard.tick()
        return self.events()[before:]

    def events(self) -> List[Dict[str, Any]]:
        try:
            with open(f"{self.data}/memory_guard_events.jsonl") as fh:
                return [json.loads(line) for line in fh]
        except FileNotFoundError:
            return []

    def killed(self) -> List[int]:
        return sorted(pid for pid, sig in self.sent if sig == signal.SIGKILL)

    def untouched(self) -> None:
        self.tick()
        self.tick()
        self.assertEqual(self.sent, [])


class Choice(Host):
    def test_nothing_to_do(self) -> None:
        self.tool(2000, mb=5 * GB)
        self.untouched()
        self.assertEqual(self.events(), [])

    def test_the_biggest_command_of_the_session_is_ended_whole(self) -> None:
        self.tool(2000, comm="bash")
        self.tool(2001, 2000, mb=100, args=("python3", "hog.py"))
        self.tool(2002, 2001, mb=6 * GB, args=("python3", "hog.py", "--password=hunter2"))
        self.tool(3000, mb=700)
        events = self.tick()
        self.assertEqual(self.killed(), [2000, 2001, 2002])
        self.assertEqual({p for p, s in self.sent[:3]}, {2000, 2001, 2002})          # all stopped before the first is killed
        self.assertEqual({s for p, s in self.sent[:3]}, {signal.SIGSTOP})
        self.assertEqual([e["kind"] for e in events], ["ended"])
        self.assertEqual({k: events[0][k] for k in ("limit", "allowed_mb", "measured_mb", "size_mb", "program", "session_pid",
                                                    "session_cwd", "processes", "pid")},
                         {"limit": "session", "allowed_mb": 6 * GB, "measured_mb": 6 * GB + 801, "size_mb": 6 * GB + 101,
                          "program": "python3", "session_pid": SESSION,
                          "session_cwd": "/srv/afc/project", "processes": 3, "pid": 2002})
        self.assertNotIn("hunter2", json.dumps(events))                               # the program's name only, never its command line
        self.assertNotIn("hog.py", json.dumps(events))
        self.assertEqual(self.tick(), [])

    def test_all_sessions_together(self) -> None:
        for n in range(3):
            self.add(1100 + n, 900, "claude", env=MARKS)
            self.tool(2000 + n, 1100 + n, mb=4 * GB + n, env=tool_env(1100 + n))
        self.assertEqual([e["limit"] for e in self.tick()], ["total"])
        self.assertEqual(self.killed(), [2002])

    def test_the_floor_takes_the_biggest_of_all(self) -> None:
        self.tool(2000, mb=200)
        self.tool(2001, mb=300)
        self.memory(2 * GB)
        self.assertEqual([e["limit"] for e in self.tick()], ["floor"])
        self.assertEqual(self.killed(), [2001])
        self.tick()                    # still below: the next one
        self.assertEqual(self.killed(), [2000, 2001])

    def test_at_the_floor_what_is_ending_counts_as_free(self) -> None:
        self.tool(2000, mb=200)
        self.tool(2001, mb=2 * GB)
        self.survives = {2001}
        self.memory(2 * GB)
        self.tick()
        self.tick()
        self.assertEqual(self.killed(), [2001])

    def test_below_the_floor_it_looks_at_once(self) -> None:
        self.tool(2000, mb=200)
        self.tick()
        self.tool(2001, mb=5 * GB)
        self.guard().tick()            # no time has passed: not due
        self.assertEqual(self.sent, [])
        self.memory(2 * GB)
        self.guard().tick()
        self.assertEqual(self.killed(), [2001])

    def test_when_memory_falls_fast_it_looks_at_once(self) -> None:
        self.tick()
        self.tool(2000, mb=6 * GB + 1)
        self.memory(16 * GB - 199)
        self.assertEqual(self.tick(0.1), [])
        self.memory(16 * GB - 201)
        self.assertEqual([e["limit"] for e in self.tick(0.1)], ["session"])

    def test_at_the_floor_small_commands_are_left_alone(self) -> None:
        self.tool(2000, mb=20)
        self.memory(1 * GB)
        self.add(600, 1, "postgres", mb=9 * GB, args=("postgres", "--password=hunter2"))
        self.add(601, 1, "java", mb=8 * GB)
        self.add(SESSION, 900, "claude", env=MARKS, mb=10 * GB)
        (event,) = self.tick()
        self.assertEqual((event["kind"], event["limit"]), ("no_victim", "floor"))
        self.assertEqual((event["other_program"], event["other_mb"], event["other_pid"]), ("postgres", 9 * GB, 600))    # RF-174
        self.assertNotIn("hunter2", json.dumps(event))
        self.assertEqual(self.tick(), [])      # told once
        self.assertEqual(self.sent, [])

    def test_no_victim_at_the_floor_does_not_hide_the_other_limits(self) -> None:
        self.limits(procs=20)
        self.memory(1 * GB)
        self.tool(2000, comm="bash")
        for pid in range(2001, 2030):
            self.tool(pid, 2000)
        self.assertEqual([(e["kind"], e["limit"]) for e in self.tick()], [("no_victim", "floor"), ("ended", "procs")])

    def test_too_many_processes(self) -> None:
        self.tool(3000, mb=900)
        self.tool(2000, comm="bash")
        for pid in range(2001, 2502):
            self.tool(pid, 2000)
        self.assertEqual([(e["limit"], e["measured"]) for e in self.tick()], [("procs", 503)])
        self.assertEqual(self.killed(), list(range(2000, 2502)))

    def test_a_scattered_fork_bomb_is_one_command(self) -> None:
        # every parent has ended; what is left shares the process session of its Bash call
        self.tool(3000)
        for pid in range(2001, 2502):
            self.tool(pid, 1, sid=2000)
        self.tick()
        self.assertEqual(self.killed(), list(range(2001, 2502)))

    def test_what_forks_while_it_is_stopped_is_caught(self) -> None:
        self.tool(2000, mb=7 * GB)
        self.before_send[2000] = lambda: self.tool(2001, 2000, mb=10)
        self.tick()
        self.assertEqual(self.killed(), [2000, 2001])

    def test_claude_itself_does_not_count(self) -> None:
        self.add(SESSION, 900, "claude", env=MARKS, mb=20 * GB)
        self.tool(2000, mb=100)
        self.untouched()

    def test_pages_of_files_are_no_used_memory(self) -> None:
        """RF-166: a program that reads a big mapped file: the kernel takes those pages back whenever it needs them."""
        self.tool(2000, mb=100, file_mb=7 * GB)
        self.untouched()

    def test_shared_pages_count_once_before_a_cap_ends_something(self) -> None:
        """RF-166: six processes of one fork share most of their memory."""
        self.tool(2000, comm="bash")
        for pid in range(2001, 2008):
            self.tool(pid, 2000, mb=1 * GB)
            self.shares(pid, 200)
        self.untouched()
        self.assertEqual(self.events(), [])
        self.shares(2007, 1 * GB)                      # now it has a copy of its own, and another command comes on top
        self.tool(3000, mb=5 * GB)
        (event,) = self.tick()
        self.assertEqual((event["limit"], event["measured_mb"], self.killed()), ("session", 5 * GB + GB + 6 * 200 + 1, [3000]))

    def test_shared_pages_count_once_for_all_sessions_too(self) -> None:
        for n in range(3):
            self.add(1100 + n, 900, "claude", env=MARKS)
            self.shares(self.tool(2000 + n, 1100 + n, mb=5 * GB, env=tool_env(1100 + n)), 3 * GB)
        self.untouched()
        self.assertEqual(self.events(), [])

    def test_at_the_floor_nobody_asks_first(self) -> None:
        self.shares(self.tool(2000, mb=1 * GB), 1)
        self.memory(2 * GB)
        with mock.patch.object(memory_guard.memcap, "counted_twice", side_effect=AssertionError("asked")):
            self.assertEqual([e["limit"] for e in self.tick()], ["floor"])

    def test_dry_run_only_reports(self) -> None:
        self.tool(2000, mb=7 * GB)
        self.assertEqual([e["kind"] for e in self.tick(dry_run=True)], ["would_end"])
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.sent, [])

    def test_processes_of_one_mcp_server_are_not_mixed_with_another(self) -> None:
        # both were started by claude without a session of their own
        self.tool(2000, mb=7 * GB, sid=SESSION)
        self.tool(2001, sid=SESSION)
        self.tick()
        self.assertEqual(self.killed(), [2000])


class NeverSignalled(Host):
    HOG = 9 * GB

    def test_the_owners_own_claude_and_its_commands(self) -> None:
        for name, env in (("no marks", {}), ("only the folder", {"CLAUDE_CONFIG_DIR": FOLDER}), ("only the bypass", {"CLAUDE_GUARD_DISABLE": "1"}),
                          ("another folder", {**MARKS, "CLAUDE_CONFIG_DIR": "/home/me/.claude"}),
                          ("in a pane with inherited marks", tool_env(TMUX="/tmp/tmux-1/default,1,0")),
                          ("marks by hand, in a pane", {**MARKS, "TMUX": "x"})):
            with self.subTest(name):
                self.add(1500, 900, "claude", env=env, mb=self.HOG)
                self.tool(2500, 1500, mb=self.HOG, env={**env, "CLAUDECODE": "1", "CLAUDE_PID": "1500"})
                self.untouched()

    def test_the_owners_shell_in_a_tmux_a_session_started(self) -> None:
        # the tmux server got a tool command's environment, and gives it to every pane
        self.add(950, 1, "tmux: server", env=tool_env())
        self.add(2500, 950, "bash", env=tool_env(TMUX="/tmp/tmux-1/x,950,0"))
        self.add(2501, 2500, "python3", env=tool_env(TMUX="/tmp/tmux-1/x,950,0"), mb=self.HOG)
        self.untouched()
        self.assertEqual({e["kind"] for e in self.events()}, {"outside"})
        self.gone(2500)                # its shell has ended: now it hangs on init, still with the marks
        self.add(2501, 1, "python3", env=tool_env(TMUX="/tmp/tmux-1/x,950,0"), mb=self.HOG)
        self.untouched()

    def test_an_ssh_login(self) -> None:
        self.add(700, 1, "sshd", mb=self.HOG, env=tool_env())
        self.add(701, 700, "bash", mb=self.HOG, env=tool_env())
        self.add(702, 1, "bash", mb=self.HOG, env=tool_env(SSH_CONNECTION="x"))
        self.untouched()

    def test_a_process_whose_parent_ended_during_the_look(self) -> None:
        self.add(2500, 4242, "python3", env=tool_env(), mb=self.HOG)
        self.untouched()

    def test_other_processes(self) -> None:
        self.add(600, 1, "postgres", mb=self.HOG)
        self.add(601, 1, "python3", mb=self.HOG, env={"CLAUDE_CONFIG_DIR": FOLDER})
        self.memory(500)
        self.untouched()

    def test_claude_tmux_and_sshd_in_the_tree_of_a_session(self) -> None:
        self.tool(2000, comm="bash", mb=10)
        self.add(2001, 2000, "claude", env=tool_env(), mb=self.HOG)
        self.add(2002, SESSION, "2.1.358", env=tool_env(), exe="/home/me/.local/share/claude/versions/2.1.358", args=("claude",), mb=self.HOG)
        self.add(2003, SESSION, "node", env=tool_env(), exe="/usr/bin/node",
                 args=("node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"), mb=self.HOG)
        self.add(2004, SESSION, "tmux: client", env=tool_env(), mb=self.HOG)
        self.add(2005, SESSION, "sshd-session", env=tool_env(), mb=self.HOG)
        self.add(2006, 2005, "bash", env={}, mb=self.HOG)
        self.untouched()
        self.assertIn(("no_victim", "session"), {(e["kind"], e["limit"]) for e in self.events()})

    def test_a_command_of_a_nested_claude_is_ended_and_the_claude_is_not(self) -> None:
        self.tool(2000, comm="bash", mb=10)
        self.add(2001, 2000, "claude", env=tool_env(), mb=300)
        self.tool(2002, 2001, mb=self.HOG, env=tool_env(2001))
        self.tool(2003, 2000, mb=5)
        self.tick()
        self.assertEqual(self.killed(), [2002])

    def test_a_search_tool_inside_the_claude_binary_is_a_command(self) -> None:
        self.add(2000, SESSION, "2.1.358", env=tool_env(), exe="/home/me/.local/share/claude/versions/2.1.358",
                 args=("ugrep", "-r", "x"), mb=self.HOG)
        self.tick()
        self.assertEqual(self.killed(), [2000])

    def test_the_guard_itself_when_a_hook_started_it(self) -> None:
        me = os.getpid()
        self.tool(2000, comm="bash", mb=5)
        self.tool(me, 2000, mb=self.HOG)
        self.untouched()
        self.tool(me, 1, mb=self.HOG)
        self.untouched()

    def test_pid_0_1_negative_and_itself_are_refused(self) -> None:
        guard = self.guard()
        for pid in (0, 1, -1, -1000, os.getpid()):
            stat = guard.view.procs.get(pid) or memory_guard.Stat(pid, "x", "S", 0, 0, 0, 0)
            with self.assertRaises(RuntimeError):
                guard._signal(stat, signal.SIGKILL)
        self.assertEqual(self.sent, [])

    def test_a_reused_pid(self) -> None:
        self.tool(2000, mb=self.HOG)
        self.before_send[2000] = lambda: self.add(2000, 1, "postgres", start=999999)
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.sent, [])

    def test_a_pid_reused_between_the_stop_and_the_kill(self) -> None:
        self.tool(2000, mb=self.HOG)

        def later() -> None:
            self.before_send[2000] = lambda: self.add(2000, 1, "postgres", start=999999)
        self.before_send[2000] = later
        self.tick()
        self.assertEqual(self.sent, [(2000, signal.SIGSTOP)])

    def test_one_that_became_claude_since_the_look(self) -> None:
        self.tool(2000, mb=self.HOG)
        self.before_send[2000] = lambda: self.add(2000, SESSION, "claude", env=tool_env(TERM="x"), mb=self.HOG)
        self.tick()
        self.assertEqual(self.sent, [])
        self.tick(11)
        self.assertNotIn("not_ended", {e["kind"] for e in self.events()})

    def test_a_zombie(self) -> None:
        self.tool(2000, mb=self.HOG, state="Z")
        self.untouched()

    def test_the_launch_line_is_what_the_guard_looks_for(self) -> None:
        with open(os.path.join(HERE, "ka_resume.sh")) as fh:
            text = fh.read()
        self.assertIn("exec env -i ", text)
        self.assertRegex(text, r"\bCLAUDE_GUARD_DISABLE=1 ")
        self.assertIn("CLAUDE_CONFIG_DIR=%q ", text)
        line = "".join(re.findall(r"printf '([^']*)'", text))
        for name in memory_guard.TERMINALS + ("CLAUDECODE", "CLAUDE_PID"):
            self.assertNotIn(name + "=", line)


class LeftTheTree(Host):
    """Which of the processes that left their session it still finds, and which not."""
    HOG = 7 * GB

    def test_setsid_and_double_fork_keep_the_marks(self) -> None:
        self.tool(2000, 1, mb=self.HOG)
        self.assertEqual([e["session_pid"] for e in self.tick()], [SESSION])
        self.assertEqual(self.killed(), [2000])

    def test_what_an_orphan_starts_with_an_empty_environment(self) -> None:
        self.tool(2000, 1)
        self.tool(2001, 2000, mb=self.HOG, env={})
        self.tick()
        self.assertEqual(self.killed(), [2000, 2001])

    def test_at_keeps_the_marks(self) -> None:
        self.add(500, 1, "atd")
        self.add(501, 500, "atd")
        self.tool(2000, 501, mb=self.HOG)
        self.tick()
        self.assertEqual(self.killed(), [2000])

    def test_an_empty_environment_once_it_was_seen_in_the_tree(self) -> None:
        self.tool(2000, env={})
        self.tick()
        self.tool(2000, 1, mb=self.HOG, env={})
        self.tick()
        self.assertEqual(self.killed(), [2000])

    def test_the_session_has_ended(self) -> None:
        self.tool(2000, 1, mb=self.HOG, env=tool_env(4711))
        self.tool(2001, 1, env=dict(MARKS), mb=self.HOG)          # names no claude
        self.gone(SESSION)
        self.assertEqual({e["session_pid"] for e in self.tick()}, {4711, memory_guard.UNKNOWN})
        self.assertEqual(self.killed(), [2000, 2001])

    def test_what_names_no_session_counts_to_the_only_one(self) -> None:
        """RF-172: else a session could use its cap twice."""
        self.tool(2000, mb=4 * GB)
        self.tool(2001, 1, mb=3 * GB, env=dict(MARKS))
        self.tool(2002, 2001, env={})
        (event,) = self.tick()
        self.assertEqual((event["limit"], event["session_pid"], event["measured_mb"]), ("session", SESSION, 7 * GB + 1))
        self.assertEqual(self.killed(), [2000])

    def test_what_names_no_session_counts_to_the_biggest_one(self) -> None:
        self.add(1100, 900, "claude", env=MARKS)
        self.tool(2000, mb=2 * GB)
        self.tool(2100, 1100, mb=3 * GB, env=tool_env(1100))
        self.tool(2001, 1, mb=3 * GB + 500, env=dict(MARKS))
        (event,) = self.tick()
        self.assertEqual((event["limit"], event["session_pid"]), ("session", 1100))
        self.assertEqual(self.killed(), [2001])
        self.assertEqual(self.tick(), [])

    def test_an_orphan_of_a_command_goes_with_it(self) -> None:
        self.tool(2000, comm="bash")
        self.tool(2001, 2000, mb=self.HOG, sid=2000)
        self.tool(2002, 1, sid=2000)
        self.tool(2003, 1, sid=1999)     # of an earlier call
        self.tick()
        self.assertEqual(self.killed(), [2000, 2001, 2002])

    def test_not_caught_with_neither_marks_nor_limits(self) -> None:
        self.tool(2000, 1, mb=self.HOG, env={})
        self.untouched()
        self.assertEqual(self.events(), [])

    def test_a_tmux_server_of_its_own_without_a_proof_is_told(self) -> None:
        self.add(950, 1, "tmux: server", env=tool_env())
        self.tool(2000, 950, mb=self.HOG, env=tool_env(TMUX="x"))
        self.untouched()
        self.assertEqual([(e["kind"], e["pids"]) for e in self.events()], [("outside", [2000])])

    def test_a_session_that_begins_by_exec_is_found_with_the_next_full_look(self) -> None:
        self.add(1200, 900, "bash")
        self.tick()
        self.add(1200, 900, "claude", env=MARKS)
        self.tool(2000, 1200, mb=self.HOG, env=tool_env(1200))
        self.tick()
        self.assertEqual(self.killed(), [2000])


LIMITS = """Limit                     Soft Limit           Hard Limit           Units
Max data size             {0:<20} {0:<20} bytes
Max core file size        {1:<20} {1:<20} bytes
"""
SIGNED = (4096 * 1024 + memory_guard.SIGNED) * 1024
BOX, OTHER_BOX = "a" * 64, "b" * 64


class Proofs(Host):
    """What left the tree without the marks, containers, builds and shared memory: ended only with the proof, and each time
    the owner's own, which looks the same but for the proof, is not."""

    HOG = 6 * GB + 1

    def setUp(self) -> None:
        super().setUp()
        self.notes = os.path.join(self.dir, "containers")
        os.mkdir(self.notes)
        self.panes = ""
        self.asked: List[str] = []
        self.docker: List[Tuple[str, str]] = []
        self.docker_says: Any = 204
        for patch in (mock.patch.object(memory_guard, "_ask_tmux", self._tmux), mock.patch.object(memory_guard, "_docker_kill", self._docker)):
            patch.start()
            self.addCleanup(patch.stop)

    def guard(self, dry_run: bool = False) -> Guard:
        if self._guard is None:
            self._guard = Guard(self.data, [FOLDER], dry_run=dry_run, proc=self.proc, notes=self.notes)
        return self._guard

    def _tmux(self, path: str) -> str:
        self.asked.append(path)
        return self.panes

    def _docker(self, path: str, container: str) -> int:
        self.docker.append((path, container))
        if isinstance(self.docker_says, Exception):
            raise self.docker_says
        return int(self.docker_says)

    def sign(self, pid: int, data: Any = SIGNED, core: Any = 0) -> int:
        with open(f"{self.proc}/{pid}/limits", "w") as fh:
            fh.write(LIMITS.format(data, core))
        return pid

    # the hard limits

    def test_an_empty_environment_and_out_at_once_is_known_by_its_limits(self) -> None:
        self.sign(self.tool(2000, 1, mb=self.HOG, env={}))
        self.assertEqual([(e["kind"], e["session_pid"]) for e in self.tick()], [("ended", SESSION)])
        self.assertEqual(self.killed(), [2000])

    def test_systemd_run(self) -> None:
        self.add(700, 1, "systemd")
        self.sign(self.tool(2000, 700, mb=self.HOG, env={}))
        self.tick()
        self.assertEqual(self.killed(), [2000])

    def test_the_owners_process_with_other_limits(self) -> None:
        for n, (data, core) in enumerate((("unlimited", 0), (SIGNED, "unlimited"), (SIGNED + 1024, 0), (4 * GB * MB, 0), (0, 0))):
            self.sign(self.tool(2000 + n, 1, mb=self.HOG, env={}), data, core)
        self.untouched()

    def test_limits_below_the_owners_tmux_or_ssh_prove_nothing(self) -> None:
        self.add(960, 1, "sshd")
        self.sign(self.tool(2000, 960, mb=self.HOG, env={}))
        self.sign(self.tool(2001, 900, mb=self.HOG, env={}))
        self.sign(self.tool(2002, 1, mb=self.HOG, env={"SSH_CONNECTION": "x"}))
        self.untouched()

    def test_the_keeper_a_session_started(self) -> None:
        self.guard().keeper = 2000
        self.sign(self.tool(2000, 1, mb=self.HOG, env={}))
        self.untouched()

    # tmux

    def own_tmux(self, **env: str) -> None:
        self.add(950, 1, "tmux: server", env=tool_env())
        self.tool(2000, 950, comm="bash", env=tool_env(TMUX="/s/default,950,0", **env))
        self.tool(2001, 2000, mb=self.HOG, sid=2000, env={})

    def test_a_pane_nobody_attached_to(self) -> None:
        self.own_tmux()
        self.panes = "950 2000 \n"
        self.assertEqual([(e["kind"], e["session_pid"]) for e in self.tick()], [("ended", SESSION)])
        self.assertEqual(self.killed(), [2000, 2001])
        self.assertEqual(self.asked, ["/s/default"] * 2)      # and again right before

    def test_a_server_known_by_its_limits_only(self) -> None:
        self.sign(self.add(950, 1, "tmux: server"))
        self.tool(2000, 950, mb=self.HOG, env={"TMUX": "/s/default,950,0"})
        self.panes = "950 2000\n"
        self.tick()
        self.assertEqual(self.killed(), [2000])

    def test_a_pane_the_owner_attached_to(self) -> None:
        self.own_tmux()
        self.panes = "950 2000 1798758625\n"
        self.untouched()
        self.assertEqual([(e["kind"], e["pids"]) for e in self.events()], [("outside", [2000, 2001])])

    def test_a_pane_shown_in_two_sessions_one_of_them_attached(self) -> None:
        self.own_tmux()
        self.panes = "950 2000 \n950 2000 1798758625\n"
        self.untouched()

    def test_the_owner_attaches_right_before_the_end(self) -> None:
        self.own_tmux()
        self.panes = "950 2000 \n"
        self.guard().look()
        self.panes = "950 2000 1798758625\n"
        self.untouched()

    def test_a_pane_from_the_owners_ssh_login(self) -> None:
        self.own_tmux(SSH_CONNECTION="x")
        self.panes = "950 2000 \n"
        self.untouched()

    def test_no_answer_or_another_servers_is_no_proof(self) -> None:
        self.own_tmux()
        for self.panes in ("", "951 2000 \n", "950 2001 \n", "nonsense"):
            self.guard()._panes.clear()
            self.untouched()

    def test_a_pane_of_a_server_no_session_started(self) -> None:
        self.tool(2000, 900, mb=self.HOG, env=tool_env(TMUX="/s/default,900,0"))
        self.panes = "900 2000 \n"
        self.untouched()
        self.assertEqual(self.asked, [])

    def test_a_session_started_in_such_a_server_is_one(self) -> None:
        self.add(950, 1, "tmux: server", env=tool_env())
        self.add(1200, 950, "claude", env=MARKS)
        self.tool(2000, 1200, mb=self.HOG, env=tool_env(1200))
        self.tick()
        self.assertEqual(self.killed(), [2000])

    # containers

    def box(self, name: str = BOX, pid: int = 3000, mb: int = 1, note: bool = True, session: int = SESSION, start: int = 0) -> None:
        self.add(pid, 1, "containerd-shim", args=("/usr/bin/containerd-shim-runc-v2", "-namespace", "moby", "-id", name, "-address", "x"))
        self.add(pid + 1, pid, "java", mb=mb)
        if note:
            with open(f"{self.notes}/{name}", "w") as fh:
                json.dump({"session": session, "start": start or self.starts[session], "socket": "/s/docker.sock", "name": "shop-db"}, fh)

    def test_a_container_a_session_made(self) -> None:
        self.box(mb=4 * GB)
        self.tool(2000, mb=3 * GB)
        (event,) = self.tick()
        self.assertEqual((event["kind"], event["limit"], event["program"], event["session_pid"], event["container"], event["container_name"]),
                         ("ended", "session", "java", SESSION, BOX[:12], "shop-db"))
        self.assertEqual((self.docker, self.sent), ([("/s/docker.sock", BOX)], []))
        self.assertEqual(self.tick(), [])                     # on its way: not again, and it no longer counts
        self.assertEqual(self.killed(), [])

    def test_a_container_of_a_nested_claude(self) -> None:
        self.add(1500, SESSION, "claude", env=tool_env())
        self.box(mb=self.HOG, session=1500)
        self.tick()
        self.assertEqual(len(self.docker), 1)

    def test_somebody_elses_container(self) -> None:
        self.box(mb=self.HOG, note=False)
        self.box(OTHER_BOX, 3100)
        self.memory(1 * GB)
        self.untouched()
        self.assertEqual(self.docker, [])

    def test_a_container_whose_session_has_ended(self) -> None:
        self.box(mb=self.HOG, start=77)                       # its number is another claude's now
        self.box(OTHER_BOX, 3100, mb=self.HOG, session=2000, start=5)
        self.untouched()
        self.assertEqual(self.docker, [])

    def test_a_container_docker_does_not_end(self) -> None:
        self.box(mb=self.HOG)
        for self.docker_says in (TimeoutError("timed out"), 500):
            self.guard()._stuck_containers.clear()
            self.assertEqual([e["kind"] for e in self.tick()], ["not_ended"])
            self.assertEqual(self.tick(), [])
        self.docker_says = 204
        self.guard()._stuck_containers.clear()
        self.assertEqual([e["kind"] for e in self.tick()], ["ended"])
        self.guard()._ending[BOX] -= 11
        self.assertEqual(self.tick(), [])                      # RF-170
        self.guard()._ending[BOX] -= 50
        self.assertEqual([e["kind"] for e in self.tick()], ["not_ended"])

    def cgroup(self, pid: int, line: str, folder: str, files: Dict[str, str]) -> None:
        root = os.path.join(self.dir, "cgroup")
        with open(f"{self.proc}/{pid}/cgroup", "w") as fh:
            fh.write(f"11:pids:/x\n{line}\n")
        os.makedirs(f"{root}/{folder}")
        for name, text in files.items():
            with open(f"{root}/{folder}/{name}", "w") as fh:
                fh.write(text)
        patch = mock.patch.object(memory_guard, "CGROUPS", root)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_shared_pages_of_a_container(self) -> None:
        """RF-166: a database with many connections. Its processes are another user's, so its cgroup is asked: version 1, then 2."""
        cases = (("9:memory:/docker/x", "memory/docker/x", {"memory.stat": f"rss 1\ntotal_rss {2 * GB * MB}\ntotal_shmem {GB * MB}\ntotal_swap 0\n"}),
                 ("0::/system.slice/y", "system.slice/y", {"memory.stat": f"anon {2 * GB * MB}\nfile 5\nshmem {GB * MB}\n", "memory.swap.current": "0\n"}))
        for line, folder, files in cases:
            self.box(mb=4 * GB)
            self.add(3002, 3001, "java", mb=4 * GB)
            self.cgroup(3001, line, folder, files)
            self.tool(2000, mb=2 * GB)
            self.untouched()
            self.assertEqual((self.docker, self.events()), ([], []))
        self.tool(2000, mb=3 * GB + 1)
        (event,) = self.tick()
        self.assertEqual((event["limit"], event["measured_mb"]), ("session", 6 * GB + 1))
        self.assertEqual(self.killed(), [2000])

    # image builds

    def build(self, mb: int) -> None:
        self.add(400, 1, "dockerd")
        self.add(401, 400, "docker-proxy", mb=mb)
        self.add(410, 400, "runc")
        self.add(411, 410, "cc1plus", mb=mb)

    def client(self, pid: int, ppid: int, *args: str) -> None:
        self.add(pid, ppid, args[0], args=args, env=tool_env() if ppid == SESSION else {})

    def test_the_steps_of_a_build_end_with_the_build_command(self) -> None:
        self.build(self.HOG)
        self.client(2000, SESSION, "docker", "build", ".")
        self.client(2001, SESSION, "docker", "run", "x")
        (event,) = self.tick()
        self.assertEqual((event["limit"], event["program"], event["size_mb"] > 6 * GB), ("session", "docker", True))
        self.assertEqual(self.killed(), [2000])
        self.tool(2002, mb=100)
        self.memory(1 * GB)                                    # the steps are about to end: nobody else has to
        self.tick()
        self.assertEqual(self.killed(), [2000])

    def test_a_build_while_somebody_else_builds(self) -> None:
        self.build(self.HOG)
        self.client(2000, SESSION, "docker", "build", ".")
        self.client(2100, 1, "docker-compose", "compose", "up")
        self.untouched()

    def test_a_build_of_nobody(self) -> None:
        self.build(self.HOG)
        self.client(2000, SESSION, "docker", "ps")
        self.untouched()

    # shared memory

    def shared(self, mb: int, available_mb: int) -> None:
        self.memory(available_mb)
        with open(f"{self.proc}/meminfo", "a") as fh:
            fh.write(f"Shmem: {mb * 1024:>12} kB\n")

    def opened(self, pid: int, fd: int, file: int, flags: str) -> None:
        for name in ("fd", "fdinfo"):
            os.makedirs(f"{self.proc}/{pid}/{name}", exist_ok=True)
        os.symlink(f"/proc/self/fd/{file}", f"{self.proc}/{pid}/fd/{fd}")
        with open(f"{self.proc}/{pid}/fdinfo/{fd}", "w") as fh:
            fh.write(f"pos:\t0\nflags:\t{flags}\n")

    def test_an_open_file_counts_to_its_writer_only(self) -> None:
        file = os.memfd_create("test")
        self.addCleanup(os.close, file)
        os.write(file, b"x" * 30 * MB)
        self.limits(session_mb=64)
        self.tool(2000, mb=40)
        self.tool(2001, mb=40, env=tool_env())
        self.opened(2000, 5, file, "0100000")                  # reads it
        self.limits(session_mb=100)
        self.guard()
        self.shared(200, 16 * GB)
        self.untouched()
        self.opened(2001, 5, file, "0100002")
        self.opened(2001, 6, file, "0100002")                  # the same file, once
        (event,) = self.tick()
        self.assertEqual((event["measured_mb"], event["size_mb"]), (110, 70))
        self.assertEqual(self.killed(), [2001])

    def io(self, pid: int, mb: int) -> None:
        with open(f"{self.proc}/{pid}/io", "w") as fh:
            fh.write(f"rchar: 1\nwchar: {mb * MB}\n")

    def test_at_the_floor_the_one_that_writes_with_no_file_open(self) -> None:
        self.tool(2000)
        self.tool(2001)
        self.io(2000, 5000)
        self.io(2001, 10)
        self.guard()
        self.shared(500, 16 * GB)
        self.tick()
        self.io(2001, 500)
        self.shared(1000, 2 * GB)
        self.assertEqual([(e["kind"], e["limit"], e["shared_mb"]) for e in self.tick()], [("ended", "floor", 1000)])
        self.assertEqual(self.killed(), [2001])

    def test_shared_memory_nobody_of_a_session_writes(self) -> None:
        self.tool(2000)
        self.io(2000, 10)
        self.guard()
        self.shared(500, 16 * GB)
        self.tick()
        self.shared(9000, 2 * GB)
        self.assertEqual([(e["kind"], e["shared_mb"]) for e in self.tick()], [("no_victim", 9000)])
        self.untouched()

    # a process this user can't look into (ssh-agent, anything under sudo) never fails the look at the others

    def hidden(self, pid: int, *names: str) -> None:
        """Opening these files of the process fails as the kernel lets it fail."""
        self.closed.update(f"{self.proc}/{pid}/{name}" for name in names)

    def hide(self) -> None:
        self.closed: set[str] = set()
        real, listed, linked = os.open, os.listdir, os.readlink

        def refuse(path: Any) -> None:
            if path in self.closed:
                raise PermissionError(errno.EACCES, "Permission denied", path)

        def opened(path: Any, *args: Any, **more: Any) -> int:
            refuse(path)
            return real(path, *args, **more)

        def listdir(path: Any = ".") -> List[str]:
            refuse(path)
            return listed(path)

        def readlink(path: Any, **more: Any) -> Any:
            refuse(path)
            return linked(path, **more)
        for name, call in (("open", opened), ("listdir", listdir), ("readlink", readlink)):
            patch = mock.patch.object(memory_guard.os, name, call)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_written_count_of_one_while_shared_memory_grows(self) -> None:
        self.tool(2000)
        self.tool(2001)
        self.io(2000, 10)
        self.io(2001, 10)
        self.hide()
        self.hidden(2000, "io", "environ", "exe", "cwd", "fd")
        self.guard()
        self.shared(500, 16 * GB)
        self.tick()
        self.io(2000, 900)
        self.io(2001, 500)
        self.shared(1000, 2 * GB)
        self.assertEqual([(e["kind"], e["limit"]) for e in self.tick()], [("ended", "floor")])
        self.assertEqual(self.killed(), [2001])

    def test_every_file_of_one(self) -> None:
        self.hide()
        names = ("io", "environ", "exe", "cwd", "fd", "limits", "cmdline", "status", "stat", "smaps_rollup", "cgroup")
        self.tool(2000, mb=self.HOG)
        self.shared(500, 16 * GB)
        self.add(600, 1, "other", mb=1)
        for place in (SESSION, 1, 900):
            self.tool(2100, place, env={})
            for name in names:
                with self.subTest(name, below=place):
                    self.closed = set()
                    self.hidden(2100, name)
                    self.hidden(600, name)
                    self.guard().look()
        self.hidden(2100, *names)
        self.hidden(600, *names)
        self.assertEqual([e["kind"] for e in self.tick()], ["ended"])
        self.assertEqual(self.killed(), [2000])

    def test_a_note_that_is_none(self) -> None:
        self.tool(2000, mb=self.HOG)
        self.box(note=False)
        for text in ("", "{}", "[]", '{"session": "x", "start": 1, "socket": "/s"}'):
            with open(f"{self.notes}/{BOX}", "w") as fh:
                fh.write(text)
            self.guard()._told.clear()
            self.guard().look()
            self.assertIn("note of the container", self.guard()._unwritten[-1])
        self.assertEqual({e["kind"] for e in self.tick()}, {"ended", "error"})
        shutil.rmtree(self.notes)
        with open(self.notes, "w"):
            pass
        self.guard().look()
        self.assertIn("notes of the containers", self.guard()._unwritten[-1])


class Failures(Host):
    def test_not_allowed_to_end_it(self) -> None:
        self.tool(2000, comm="bash", mb=7 * GB)
        self.tool(2001, 2000, comm="sudo", mb=10)
        self.unkillable[2001] = errno.EPERM
        events = self.tick()
        self.assertEqual([(e["kind"], e["pid"]) for e in events], [("not_ended", 2001), ("ended", 2000)])
        self.assertIn("not permitted", events[0]["why"])
        count = len(self.sent)
        self.assertEqual(self.tick(), [])
        self.assertEqual(len(self.sent), count)
        self.guard().heartbeat()
        self.assertEqual(self.beat()["not_ended"], [2001])

    def test_after_ten_seconds_at_the_floor_the_next_one_is_ended(self) -> None:
        self.tool(2000, mb=7 * GB)
        self.tool(2001, mb=300)
        self.survives = {2000}
        self.memory(2 * GB)
        self.tick()
        self.tick()
        self.assertEqual(self.killed(), [2000])
        self.assertEqual([(e["kind"], e["limit"]) for e in self.tick(11)], [("ended", "floor")])
        self.assertEqual(self.killed(), [2000, 2001])

    def test_still_there_after_a_minute(self) -> None:
        """A big one on a host that swaps needs a while to go (RF-170): told after a minute, but not waited for that long."""
        self.tool(2000, mb=7 * GB)
        self.survives = {2000}
        self.tick()
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.tick(11), [])
        self.assertEqual(self.tick(30), [])
        self.assertEqual([e["kind"] for e in self.tick(20)], ["not_ended"])
        self.assertEqual(self.killed(), [2000])
        self.gone(2000)
        self.tick()
        self.guard().heartbeat()
        self.assertEqual(self.beat()["not_ended"], [])

    def beat(self) -> Dict[str, Any]:
        with open(f"{self.data}/memory_guard.json") as fh:
            found: Dict[str, Any] = json.load(fh)
        return found

    def test_a_failing_look_kills_what_was_stopped(self) -> None:
        self.tool(2000, mb=7 * GB)
        self.guard()
        real, calls = Guard.look, []

        def look(guard: Guard, everything: bool = True) -> memory_guard.View:
            calls.append(1)
            if len(calls) == 2:
                raise MemoryError
            return real(guard, everything)
        with mock.patch.object(Guard, "look", look), self.assertRaises(MemoryError):
            self.tick()
        self.assertEqual(self.sent, [(2000, signal.SIGSTOP), (2000, signal.SIGKILL)])

    def run_loop(self, passes: int) -> None:
        """The real loop, ended after so many sleeps."""
        guard = self.guard()
        guard._last_scan = float("-inf")
        left = [passes]

        def sleep(_seconds: float) -> None:
            left[0] -= 1
            guard._last_scan -= 1
            if not left[0]:
                raise SystemExit(0)
        with mock.patch.object(memory_guard.time, "sleep", sleep), self.assertRaises(SystemExit):
            guard.run()

    def test_a_failing_pass_is_told_and_stops_the_heartbeat(self) -> None:
        with mock.patch.object(Guard, "look", side_effect=PermissionError(13, "no")):
            self.run_loop(3)
        self.assertFalse(os.path.exists(f"{self.data}/memory_guard.json"))
        self.assertEqual([e["kind"] for e in self.events()], ["started", "error"])        # written although no pass has worked
        self.run_loop(1)
        self.assertEqual([e["kind"] for e in self.events()], ["started", "error", "started"])
        self.assertIn("PermissionError", self.events()[1]["what"])
        self.assertEqual(self.beat()["pid"], os.getpid())

    def test_it_exits_when_no_look_works_for_a_minute(self) -> None:
        guard = self.guard()
        guard._worked -= 61
        with mock.patch.object(Guard, "look", side_effect=OSError("x")), self.assertRaisesRegex(OSError, "x"):
            guard.run()

    def test_a_folder_that_cannot_be_written_does_not_stop_the_guarding(self) -> None:
        guard = self.guard()
        self.tool(2000, mb=7 * GB)
        with mock.patch.object(memory_guard.os, "write", side_effect=OSError(errno.ENOSPC, "full")):
            guard._worked -= 61
            self.run_loop(3)
        self.assertEqual(self.killed(), [2000])
        self.assertFalse(os.path.exists(f"{self.data}/memory_guard.json"))
        self.run_loop(1)               # room again: nothing was lost
        self.assertEqual([e["kind"] for e in self.events()][:3], ["started", "ended", "error"])

    def test_the_heartbeat(self) -> None:
        self.tool(2000, mb=50)
        self.tick()
        beat = self.beat()
        self.assertEqual(beat["sessions"], [{"pid": SESSION, "claude_mb": 300, "ended": False, "tools_mb": 50, "processes": 1}])
        self.assertEqual(beat["limits"], {"session_mb": 6 * GB, "total_mb": 12 * GB, "floor_mb": 3 * GB, "procs": 500})
        self.assertEqual((beat["dry_run"], beat["ram_mb"], beat["available_mb"]), (False, 24 * GB, 16 * GB))

    def test_the_event_file_does_not_grow_for_ever(self) -> None:
        path = f"{self.data}/memory_guard_events.jsonl"
        with open(path, "w") as fh:
            fh.write("x" * (MB + 1))
        guard = self.guard()
        guard._event("started")
        guard._write_events()
        self.assertEqual(len(self.events()), 1)
        self.assertGreater(os.path.getsize(path + ".1"), MB)

    def test_limits(self) -> None:
        self.assertEqual(memory_guard.default_limits(8 * GB * MB), (2 * GB * MB, 4 * GB * MB, 1 * GB * MB, 500))
        self.assertEqual(memory_guard.default_limits(4 * GB * MB).session, 2 * GB * MB)
        for wrong in ({"session_mb": 6}, {"session_mb": True}, {"floor_mb": "3G"}, {"floor_mb": 13 * GB}, {"other": 1}, []):
            with self.subTest(wrong), open(f"{self.data}/memory_guard_limits.json", "w") as fh:
                json.dump(wrong, fh)
                fh.flush()
                with self.assertRaises(LimitsError):
                    memory_guard.read_limits(fh.name, 24 * GB * MB)

    def test_new_limits_are_taken_over_and_wrong_ones_are_told(self) -> None:
        self.tool(2000, mb=1 * GB)
        self.tick()
        self.limits(session_mb=3)
        self.assertEqual([e["kind"] for e in self.tick()], ["error"])
        self.assertEqual(self.guard().limits.session, 6 * GB * MB)
        self.assertIn("at least 64", self.guard().limits_error)
        os.unlink(f"{self.data}/memory_guard_limits.json")
        self.limits(session_mb=500)
        self.tick()
        self.tick()
        self.assertEqual((self.killed(), self.guard().limits_error), ([2000], ""))


class TheRealCalls(unittest.TestCase):
    """The two calls on another process, on a child of this test; with a handle and without."""

    def setUp(self) -> None:
        self.child = subprocess.Popen(["sleep", "30"])
        self.addCleanup(self.child.wait)
        self.addCleanup(self.child.kill)

    def test_with_a_handle(self) -> None:
        fd = memory_guard._open_pidfd(self.child.pid)
        self.assertGreaterEqual(fd, 0)
        memory_guard._send(fd, -1, signal.SIGKILL)     # the number is not used
        self.assertEqual(self.child.wait(10), -signal.SIGKILL)
        with self.assertRaises(ProcessLookupError):
            memory_guard._send(fd, -1, signal.SIGKILL)
        os.close(fd)
        with self.assertRaises(ProcessLookupError):
            memory_guard._open_pidfd(self.child.pid)

    def test_without(self) -> None:
        memory_guard._send(-1, self.child.pid, signal.SIGKILL)
        self.assertEqual(self.child.wait(10), -signal.SIGKILL)


# Runs as the first process of a PID namespace: starts sessions and the guard, prints what is left.
STAGE = r"""
import json, os, subprocess, sys, time
here, work, frozen = sys.argv[1], sys.argv[2], sys.argv[3] == "frozen"
folder, data = work + "/config", work + "/data"
HOG = ('import time\nheld = []\nfor _ in range(%d):\n    held.append(b"x" * 11_000_000)\n    time.sleep(0.033)\ntime.sleep(60)\n')
SLEEP = "import time; time.sleep(60)"
# at most 128 processes; every parent ends at once, so all that is left are orphans
BOMB = ('import os, time\nlevel = 0\nwhile level < 7:\n    level += 1\n    time.sleep(0.2)\n    if os.fork() and os.fork():\n        os._exit(0)\n'
        'time.sleep(60)\n')
CLAUDE = '''
import json, os, subprocess, sys, time
python = sys.argv[2]        # sys.executable is this "claude"
env = dict(os.environ, CLAUDECODE="1", CLAUDE_PID=str(os.getpid()))
pids = {}
for name, code, how in json.loads(sys.argv[1]):
    command, own = [python, "-c", code], env
    if how == "left":       # a double fork, in a session of its own
        command = [python, "-c", "import os, sys, subprocess; print(subprocess.Popen([sys.executable, '-c', sys.argv[1]], "
                   "start_new_session=True, stdout=2).pid)", code]
        pids[name] = int(subprocess.run(command, env=own, stdout=subprocess.PIPE).stdout)
        continue
    pids[name] = subprocess.Popen(command, env=own, start_new_session=True).pid
print(json.dumps(pids), flush=True)
time.sleep(60)
'''
def claude(env, *tools):
    p = subprocess.Popen([work + "/claude", "-c", CLAUDE, json.dumps(tools), sys.executable], env=env, stdout=subprocess.PIPE, text=True)
    return {"claude": p.pid, **json.loads(p.stdout.readline())}
GUARD = '''
import resource, sys
sys.path.insert(0, sys.argv[1])
import memory_guard, time
memory_guard.keep_heap()
g = memory_guard.Guard(sys.argv[2], [sys.argv[3]])
for _ in range(15):
    g.tick(); time.sleep(0.1)
with open("/proc/self/status") as fh:
    now = next(int(l.split()[1]) for l in fh if l.startswith("VmData:")) * 1024
resource.setrlimit(resource.RLIMIT_DATA, (now, now))   # from here on the kernel gives it no more memory
try:
    bytearray(64 * 2 ** 20)
    sys.exit("the limit does not hold")
except MemoryError:
    pass
g.run()
'''
if frozen:
    guard = subprocess.Popen([sys.executable, "-c", GUARD, here, data, folder])
    time.sleep(3)
else:
    guard = subprocess.Popen([sys.executable, here + "/memory_guard.py", "--data", data, "--config-dir", folder])
own = {"PATH": os.environ["PATH"]}
ours = claude({**own, "CLAUDE_CONFIG_DIR": folder, "CLAUDE_GUARD_DISABLE": "1"},
              ["small", SLEEP, ""], ["hog", BOMB if sys.argv[4] == "bomb" else HOG % 28, sys.argv[4]])
owners = claude(own, ["hog", HOG % 23, ""])
def state(pid):
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rpartition(")")[2].split()[0]
    except FileNotFoundError:
        return "gone"
deadline = time.monotonic() + 15
while state(ours["hog"]) not in ("gone", "Z") and time.monotonic() < deadline:
    time.sleep(0.05)
time.sleep(5 if sys.argv[4] == "bomb" else 1)     # the first of the bomb ends by itself at once
left = sum(1 for n in os.listdir("/proc") if n.isdigit() and state(n) not in ("gone", "Z"))
print("RESULT", json.dumps({"processes": left, "ours": {k: state(p) for k, p in ours.items()}, "owners": {k: state(p) for k, p in owners.items()},
                            "guard": guard.poll()}), flush=True)
"""


class RealRun(unittest.TestCase):
    """300 MB in a PID namespace of its own: the runaway child ends, everything else lives."""

    def setUp(self) -> None:
        if resource.getrlimit(resource.RLIMIT_DATA)[1] != resource.RLIM_INFINITY:
            self.skipTest("in a session's limited shell the owner's process of this test would have the marks of a session's too")

    def stage(self, *how: str) -> List[Dict[str, Any]]:
        work = tempfile.mkdtemp(prefix="memguard-")
        self.addCleanup(shutil.rmtree, work)
        for name in ("config", "data"):
            os.mkdir(f"{work}/{name}")
        os.symlink(os.path.realpath(sys.executable), f"{work}/claude")
        with open(f"{work}/data/memory_guard_limits.json", "w") as fh:
            json.dump({"session_mb": 200, "floor_mb": 64} if how[1] != "bomb" else {"procs": 40}, fh)
        result = subprocess.run([sys.executable, f"{HERE}/tools/memcap.py", "--mem", "1G", "--time", "60", "--", "unshare", "-Urpf", "--mount-proc",
                                 sys.executable, "-c", STAGE, HERE, os.path.realpath(work), *how], capture_output=True, text=True, timeout=90)
        self.assertIn("RESULT", result.stdout, result.stderr)
        self.assertEqual(json.loads(result.stdout.partition("RESULT")[2]),
                         {"processes": mock.ANY, "ours": {"claude": "S", "small": "S", "hog": mock.ANY}, "owners": {"claude": "S", "hog": "S"}, "guard": None},
                         result.stderr)
        self.assertRegex(result.stdout, r'"hog": "(gone|Z)"')
        with open(f"{work}/data/memory_guard_events.jsonl") as fh:
            events = [json.loads(line) for line in fh]
        if how[1] == "bomb":
            self.assertLess(json.loads(result.stdout.partition("RESULT")[2])["processes"], 12)
            self.assertEqual({(e["kind"], e.get("limit")) for e in events}, {("started", None), ("ended", "procs")})
            return events
        self.assertEqual([e["kind"] for e in events], ["started", "ended"])
        self.assertEqual(events[1]["limit"], "session")
        self.assertLess(events[1]["measured_mb"], 420)      # 330 MB/s, looked at every 0.5 s
        return events

    def test_a_child(self) -> None:
        self.stage("normal", "child")

    def test_one_that_left_the_tree(self) -> None:
        self.stage("normal", "left")

    def test_a_fork_bomb_of_orphans(self) -> None:
        self.stage("normal", "bomb")

    def test_it_acts_without_getting_any_more_memory(self) -> None:
        events = self.stage("frozen", "child")
        self.assertEqual(len(events), 2)


class CommandLine(unittest.TestCase):
    def test_one_guard_per_folder_and_a_clean_stop(self) -> None:
        with tempfile.TemporaryDirectory() as data:
            command = [sys.executable, f"{HERE}/memory_guard.py", "--data", data, "--config-dir", data, "--dry-run"]
            first = subprocess.Popen(command, stderr=subprocess.PIPE, text=True)
            self.addCleanup(first.wait)
            self.addCleanup(first.kill)
            assert first.stderr is not None
            self.addCleanup(first.stderr.close)
            beat = f"{data}/memory_guard.json"
            deadline = time.monotonic() + 20
            while not os.path.exists(beat) and time.monotonic() < deadline:
                time.sleep(0.05)
            second = subprocess.run(command, capture_output=True, text=True, timeout=20)
            self.assertEqual((second.returncode, second.stderr), (0, "memory_guard: already running\n"))
            first.terminate()
            self.assertEqual(first.wait(20), 0)
            with open(beat) as fh:
                self.assertTrue(json.load(fh)["stopped"])
            with open(f"{data}/memory_guard_limits.json", "w") as fh:
                fh.write("{")
            self.assertEqual(subprocess.run(command, capture_output=True, timeout=20).returncode, 2)

    def test_wrong_folder(self) -> None:
        result = subprocess.run([sys.executable, f"{HERE}/memory_guard.py", "--data", "/no/such", "--config-dir", "/tmp"], capture_output=True)
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
