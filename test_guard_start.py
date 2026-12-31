#!/usr/bin/env python3
"""The launch side of the memory protection (D-659, D-663, D-667; stage 4 part b): docker/host-kit/guard_start.py with real
guards out of a kit in a temp folder, ka_resume.sh's use of it, and the marks of every launch path. Everything that is
started or signalled runs out of that folder (guard_start.py touches nothing else); tmux and claude are stubs."""
from __future__ import annotations

import fcntl
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "docker", "host-kit"))

import testenv  # noqa: E402,F401  (a temp DB)
import guard_start as gs  # noqa: E402
import host  # noqa: E402
import hostcheck  # noqa: E402
import keepalive as ka  # noqa: E402
import memcap  # noqa: E402
import phone_push  # noqa: E402
import workroot  # noqa: E402

SID = "abcdef01-0000-4000-8000-000000000001"
TMUX = """#!/bin/sh
echo "$*" >> "$HOME/tmux.log"
case "$1" in
  has-session) [ -e "$HOME/live" ]; exit;;
  display-message) echo 0;;
  new-session) cat "$HOME/../data/memory_guard.json" > "$HOME/beat-at-launch" 2>/dev/null;;
esac
exit 0
"""
CLAUDE = """#!/bin/sh
{ echo "ARGS $*"; env; } >> "$HOME/claude.log"
echo '{}'
"""


def write(path: str, text: str, mode: int = 0o600) -> None:
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, mode)


def read(path: str) -> str:
    try:
        with open(path) as fh:
            return fh.read()
    except FileNotFoundError:
        return ""


class Kit(unittest.TestCase):
    """An installed kit with host.json, one data folder and one Claude folder of its own."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="guardstart-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.home, self.data, self.root = (os.path.join(self.dir, n) for n in ("home", "data", "root"))
        self.cfg, self.cwd = os.path.join(self.root, "cfg"), os.path.join(self.root, "p")
        self.base = os.path.join(self.dir, "afclaude")
        for d in (os.path.join(self.home, ".local", "bin"), self.data, self.cfg, self.cwd):
            os.makedirs(d)
        write(os.path.join(self.home, ".local", "bin", "tmux"), TMUX, 0o755)
        write(os.path.join(self.home, ".local", "bin", "claude"), CLAUDE, 0o755)
        for d in (self.home, self.cfg):
            write(os.path.join(d, ".claude.json"), '{"projects": {}}')
        self.config()
        self.install("16")
        self.addCleanup(self.stop)

    def config(self, **more: Any) -> None:
        conf = {"format": 2, "roots": [self.root], "repo": HERE, "claude": os.path.join(self.home, ".local", "bin", "claude"),
                "data": self.data, "config_dirs": {"afclaude": self.cfg}, **more}
        os.makedirs(self.base, exist_ok=True)
        write(os.path.join(self.base, "host.json"), json.dumps(conf))

    def install(self, version: str, **edits: Callable[[str], str]) -> str:
        """The kit as a version folder; edits: {file name without its suffix: its text -> another one}."""
        kit = os.path.join(self.base, "host-kit", version)
        os.makedirs(kit)
        for name, rel in host.KIT_FILES:
            with open(os.path.join(HERE, rel)) as fh:
                text = fh.read()
            write(os.path.join(kit, name), edits.get(name.split(".")[0], str)(text), 0o755)
        current = os.path.join(self.base, "host-kit", "current")
        if os.path.lexists(current):
            os.unlink(current)
        os.symlink(version, current)
        return kit

    def env(self) -> Dict[str, str]:
        return {"HOME": self.home, "USER": "u", "PATH": os.path.join(self.home, ".local", "bin") + ":" + os.environ["PATH"]}

    def gs(self, *args: str, **env: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run([sys.executable, "-I", "-B", os.path.join(self.base, "host-kit", "current", "guard_start.py"), *args],
                              env={**self.env(), **env}, capture_output=True, text=True, timeout=110)

    def ensure(self, **env: str) -> "subprocess.CompletedProcess[str]":
        return self.gs("ensure", "--config-dir", self.cfg, **env)

    def stop(self) -> None:
        self.install("cleanup")
        r = self.gs("stop")
        self.assertEqual(r.returncode, 0, r.stderr)

    def started(self) -> gs.Running:
        r = self.ensure()
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        return self.guard()

    def ours(self, name: str) -> List[gs.Running]:
        return [p for p in gs.running(name) if p.script.startswith(self.base + os.sep)]

    def guard(self) -> gs.Running:
        (guard,) = self.ours("memory_guard.py")
        return guard

    def keeper(self) -> gs.Running:
        (keeper,) = self.ours("guard_start.py")
        return keeper

    def beat(self) -> Dict[str, Any]:
        return dict(json.loads(read(os.path.join(self.data, "memory_guard.json"))))

    def limits(self, text: str) -> str:
        path = os.path.join(self.data, "memory_guard_limits.json")
        write(path, text)
        return path

    def until(self, what: Callable[[], bool], seconds: float = 20) -> None:
        end = time.monotonic() + seconds
        while not what():
            self.assertLess(time.monotonic(), end, "waited too long")
            time.sleep(0.05)

    def no_guard(self, r: "subprocess.CompletedProcess[str]", why: str) -> None:
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("the memory guard does not run: ", r.stderr[:300])
        self.assertIn(why, r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class Ensure(Kit):
    def test_it_starts_one_guard_that_belongs_to_nobody(self) -> None:
        r = self.ensure(CLAUDE_GUARD_DISABLE="1", CLAUDE_CONFIG_DIR=self.cfg, CLAUDECODE="1", TMUX="x")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", "memory guard started\n"))
        guard, keeper = self.guard(), self.keeper()
        self.assertEqual(guard.args, ["--data", self.data, "--config-dir", self.cfg])
        self.assertEqual(self.beat()["pid"], guard.pid)
        stats = memcap.read_all()
        self.assertEqual(stats[guard.pid].ppid, keeper.pid)
        self.assertEqual(stats[guard.pid].sid, stats[keeper.pid].sid)
        self.assertNotEqual(stats[keeper.pid].sid, os.getsid(0))
        for pid in (guard.pid, keeper.pid):
            env = memcap.read_bytes(f"/proc/{pid}/environ")
            for name in (b"CLAUDE", b"TMUX"):
                self.assertNotIn(name, env)
            self.assertEqual(read(f"/proc/{pid}/oom_score_adj").strip(), "0")
        # all is well: nothing is said or done
        again = self.ensure()
        self.assertEqual((again.returncode, again.stdout, again.stderr), (0, "", ""))
        self.assertEqual((self.guard(), self.keeper()), (guard, keeper))
        self.assertEqual(sorted(os.listdir(os.path.join(self.base, "host-kit", "16"))), sorted(n for n, _ in host.KIT_FILES))

    def test_two_launches_at_once_start_one(self) -> None:
        cmd = [sys.executable, "-I", "-B", os.path.join(self.base, "host-kit", "current", "guard_start.py"), "ensure", "--config-dir", self.cfg]
        procs = [subprocess.Popen(cmd, env=self.env(), stderr=subprocess.PIPE, text=True) for _ in range(4)]
        said = [p.communicate(timeout=60)[1] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * 4)
        self.assertEqual(sorted(said), ["", "", "", "memory guard started\n"])
        self.guard()

    def test_a_guard_that_dies_is_started_again_by_its_keeper(self) -> None:
        guard, keeper = self.started(), self.keeper()
        os.kill(guard.pid, signal.SIGKILL)
        self.until(lambda: self.beat()["pid"] != guard.pid)
        self.assertEqual(self.keeper(), keeper)
        self.assertIn("exit code -9, again in 1 s", read(os.path.join(self.base, "memory_guard.log")))
        self.assertEqual(self.ensure().stderr, "")

    def test_one_asked_to_end_by_somebody_else_comes_back_too(self) -> None:
        guard = self.started()
        os.kill(guard.pid, signal.SIGTERM)
        self.until(lambda: self.beat()["pid"] != guard.pid and not self.beat().get("stopped"))

    def test_without_its_keeper_it_is_replaced(self) -> None:
        guard = self.started()
        os.kill(self.keeper().pid, signal.SIGKILL)
        self.until(lambda: not self.ours("guard_start.py"))
        self.assertEqual(self.guard(), guard)                  # it guards on meanwhile
        self.assertEqual(self.ensure().stderr, "memory guard replaced\n")
        self.assertNotEqual(self.guard(), guard)
        self.keeper()

    def test_a_new_kit_replaces_the_old_guard_at_once(self) -> None:
        old = self.started()
        kit = self.install("17")
        began = time.monotonic()
        self.assertEqual(self.ensure().stderr, "memory guard replaced\n")
        self.assertLess(time.monotonic() - began, 15)
        self.assertEqual(self.guard().script, os.path.join(kit, "memory_guard.py"))
        self.assertFalse(gs.still(old))
        kinds = [json.loads(x)["kind"] for x in read(os.path.join(self.data, "memory_guard_events.jsonl")).splitlines()]
        self.assertEqual(kinds, ["started", "stopped", "started"])

    def test_a_new_kit_whose_guard_cannot_run_leaves_the_old_one(self) -> None:
        old = self.started()
        self.install("17", memory_guard=lambda t: t.replace("def look(self", "def look_(self"))
        self.no_guard(self.ensure(), "'Guard' object has no attribute 'look'")
        self.assertEqual(self.guard(), old)
        self.install("18", memcap=lambda t: "def broken(:\n")
        self.no_guard(self.ensure(), "is broken")
        self.assertEqual(self.guard(), old)

    def test_a_change_of_the_folders_replaces_it(self) -> None:
        self.started()
        more = os.path.join(self.root, "cfg2")
        self.config(config_dirs={"afclaude": self.cfg, "more": more})
        self.assertEqual(self.ensure().stderr, "")             # not made yet: nothing to watch there
        os.mkdir(more)
        self.assertEqual(self.ensure().stderr, "memory guard replaced\n")
        self.assertEqual(gs.folders_of(self.guard().args), [self.cfg, more])
        data = os.path.join(self.dir, "data2")
        os.mkdir(data)
        self.config(data=data, data_dirs=[self.data])          # a move: the first data folder is the guard's
        self.assertEqual(self.ensure().stderr, "memory guard replaced\n")
        self.assertEqual(self.guard().args[:2], ["--data", data])

    def test_one_that_hangs_is_replaced(self) -> None:
        shorter = lambda t: t.replace("FRESH = 15.0", "FRESH = 6.0").replace("PATIENCE = 6.0", "PATIENCE = 1.0").replace(  # noqa: E731
            "STOP_WAIT = 10.0", "STOP_WAIT = 4.0")
        self.install("17", guard_start=shorter)
        guard = self.started()
        os.kill(guard.pid, signal.SIGSTOP)
        time.sleep(7)
        self.assertEqual(self.ensure().stderr, "memory guard replaced\n")
        self.assertFalse(gs.still(guard))
        self.assertEqual(self.beat()["pid"], self.guard().pid)


    def test_its_keeper_ends_one_that_hangs_and_starts_it_again(self) -> None:
        self.install("17", guard_start=lambda t: t.replace("HANGING = 15.0", "HANGING = 2.0").replace("LOOK = 5.0", "LOOK = 0.5"))
        guard = self.started()
        time.sleep(4)
        self.assertEqual(self.guard().pid, guard.pid)          # one that works stays
        os.kill(guard.pid, signal.SIGSTOP)
        began = time.monotonic()
        self.until(lambda: not gs.still(guard) and [p.pid for p in self.ours("memory_guard.py")] not in ([], [guard.pid]))
        self.assertLess(time.monotonic() - began, 8)
        self.assertIn("keeper: the guard did nothing for", read(os.path.join(self.base, "memory_guard.log")))


class Refused(Kit):
    def test_a_bad_limits_file(self) -> None:
        path = self.limits('{"session_mb": 1}')
        self.no_guard(self.ensure(), "session_mb must be a whole number of at least 64, not 1")
        self.assertEqual(self.ours("memory_guard.py"), [])
        os.unlink(path)                                        # the way back needs nothing but this
        self.assertEqual(self.ensure().returncode, 0)

    def test_a_bad_limits_file_under_a_running_guard(self) -> None:
        """It guards on with the old limits, but no command of a session would run: no launch, and it recovers by itself."""
        guard = self.started()
        path = self.limits("{")
        self.until(lambda: self.beat()["limits_error"] != "")
        self.no_guard(self.ensure(), "memory_guard_limits.json")
        self.assertEqual(self.guard(), guard)
        os.unlink(path)
        self.assertEqual((self.ensure().stderr, self.guard()), ("", guard))

    def test_host_json_and_folders(self) -> None:
        shutil.rmtree(self.data)
        self.no_guard(self.ensure(), "not an absolute path of a folder")
        os.mkdir(self.data)
        self.no_guard(self.gs("ensure", "--config-dir", self.root), "is not a Claude folder host.json lists")
        write(os.path.join(self.base, "host.json"), "{")
        self.no_guard(self.ensure(), "not JSON")
        os.unlink(os.path.join(self.base, "host.json"))
        self.no_guard(self.ensure(), "unreadable")
        self.assertEqual(self.ours("memory_guard.py"), [])

    def test_wrong_arguments(self) -> None:
        for args in ((), ("ensure", "--data", "/x"), ("ensure", "--config-dir"), ("keep",), ("stop", "x")):
            self.assertEqual(self.gs(*args).returncode, 2, args)

    def test_a_guard_that_keeps_failing_is_given_up(self) -> None:
        self.install("17", memory_guard=lambda t: t.replace("    keep_heap()\n    guard.run()", "    raise RuntimeError('boom')"),
                     guard_start=lambda t: t.replace("PAUSES = (1.0, 2.0, 5.0, 15.0, 30.0)", "PAUSES = (0.1, 0.1, 0.1)"))
        self.no_guard(self.ensure(), "RuntimeError: boom")
        self.until(lambda: not self.ours("guard_start.py"))
        log = read(os.path.join(self.base, "memory_guard.log"))
        self.assertEqual((log.count("RuntimeError: boom"), log.count("again in 0.1 s"), log.count("given up after 4 tries")), (4, 3, 1))

    def test_wrong_limits_are_not_tried_again(self) -> None:
        """exit 2 of the guard itself (the file went bad after the check)."""
        self.install("17", memory_guard=lambda t: t.replace("    lock = os.open(", "    return 2\n    lock = os.open(", 1))
        self.no_guard(self.ensure(), "ended with exit code 2")
        self.assertIn("not started again", read(os.path.join(self.base, "memory_guard.log")))
        self.assertEqual(self.ours("guard_start.py"), [])


class Others(Kit):
    """What stands in the data folder is not believed: a container writes there."""

    def foreign(self, *folders: str) -> "subprocess.Popen[bytes]":
        args = [x for f in folders for x in ("--config-dir", f)]
        proc = subprocess.Popen([sys.executable, os.path.join(HERE, "memory_guard.py"), "--data", self.data, *args],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        self.until(lambda: read(os.path.join(self.data, "memory_guard.json")) != "")
        return proc

    def test_another_guard_that_does_the_job_is_fine(self) -> None:
        proc = self.foreign(self.root, self.cfg)
        self.assertEqual(self.ensure().returncode, 0)
        self.assertIsNone(proc.poll())
        self.until(lambda: not self.ours("guard_start.py"))
        self.assertEqual(self.ours("memory_guard.py"), [])

    def test_another_guard_that_does_not_watch_the_folder_is_not(self) -> None:
        self.foreign(self.root)
        self.no_guard(self.ensure(), "another guard holds its data folder")

    def test_a_heartbeat_without_a_guard_counts_for_nothing(self) -> None:
        with open(os.path.join(self.data, "memory_guard.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            write(os.path.join(self.data, "memory_guard.json"), json.dumps({"at": gs.memory_guard._now(), "pid": os.getpid()}))
            self.no_guard(self.ensure(), "another guard holds its data folder")

    def test_links_and_pipes_in_the_data_folder_are_not_followed(self) -> None:
        mine = os.path.join(self.dir, "mine")
        write(mine, "keep")
        for name in ("memory_guard.json", "memory_guard.json.new"):
            os.symlink(mine, os.path.join(self.data, name))
        self.started()
        self.assertFalse(os.path.islink(os.path.join(self.data, "memory_guard.json")))
        self.assertEqual(self.gs("stop").stdout, "guard_start: ended\n")
        for name in ("memory_guard.lock", "memory_guard_events.jsonl"):
            path = os.path.join(self.data, name)
            os.unlink(path)
            os.symlink(mine, path)
        self.no_guard(self.gs("ensure", "--config-dir", self.cfg), "Too many levels of symbolic links")
        self.assertEqual(self.gs("stop").returncode, 0)
        path = os.path.join(self.data, "memory_guard_limits.json")
        os.symlink(mine, path)
        self.no_guard(self.ensure(), "Too many levels of symbolic links")
        os.unlink(path)
        os.mkfifo(path)
        self.no_guard(self.ensure(), "memory_guard_limits.json")
        self.assertEqual(read(mine), "keep")

    def test_the_log_keeps_its_size(self) -> None:
        log = os.path.join(self.base, "memory_guard.log")
        write(log, "x" * (gs.LOG_MAX + 5000) + "end\n")
        self.started()
        self.assertLess(os.path.getsize(log), 1000)
        self.assertEqual(os.path.getsize(log + ".1"), gs.LOG_MAX)
        self.assertTrue(read(log + ".1").endswith("end\n"))

    def test_check_and_stop(self) -> None:
        self.assertEqual((self.gs("check").returncode, self.ours("memory_guard.py"), os.listdir(self.data)), (0, [], []))
        self.assertEqual(self.gs("stop").stdout, "guard_start: no guard of this install runs\n")
        self.limits("{")
        self.no_guard(self.gs("check"), "memory_guard_limits.json")
        self.config(config_dirs={})                            # an install in the default Claude folder only: nothing to guard
        self.assertEqual(self.gs("check").returncode, 0)


class Bridge(Kit):
    """The kit through host_exec.py, as the bridge calls it."""

    def bridge(self, *argv: str, given: Optional[str] = None) -> "subprocess.CompletedProcess[str]":
        return subprocess.run([sys.executable, os.path.join(self.base, "host-kit", "current", "host_exec.py"), "--run", shlex.join(argv)],
                              env=self.env(), input=given or "", capture_output=True, text=True, timeout=110)

    def launch(self, *extra: str, own: bool = True) -> "subprocess.CompletedProcess[str]":
        return self.bridge("ka_resume.sh", "--session", SID, "--tmux", "afc-t", "--message", "go", "--model", "haiku", "--cwd", self.cwd,
                           *(("--config-dir", self.cfg) if own else ()), *extra)

    def tmux_log(self) -> str:
        return read(os.path.join(self.home, "tmux.log"))

    def run_line(self, name: str = "afc-t") -> str:
        (line,) = [x for x in read(os.path.join(self.base, "run", name + ".sh")).splitlines() if "env -i" in x]
        return line

    def assert_marks(self, name: str = "afc-t") -> None:
        before, _, _ = self.run_line(name).partition(" claude ")
        self.assertIn(" CLAUDE_GUARD_DISABLE=1 ", before)
        self.assertIn(f" CLAUDE_CONFIG_DIR={self.cfg}", before)


class Launch(Bridge):
    """ka_resume.sh out of the kit."""

    def test_the_guard_reports_before_the_session_starts(self) -> None:
        r = self.launch("--new")
        self.assertEqual((r.returncode, r.stdout), (0, "started afc-t\n"), r.stderr)
        self.assertEqual(json.loads(read(os.path.join(self.home, "beat-at-launch")))["pid"], self.guard().pid)
        self.assert_marks()

    def test_no_guard_no_session_and_the_reason_in_front(self) -> None:
        self.limits('{"procs": 1}')
        r = self.launch("--new")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("procs must be a whole number of at least 20, not 1", r.stderr[:300])      # what an alert shows of it
        self.assertIn("no session is started without the memory guard (D-235)", r.stderr)
        self.assertNotIn("new-session", self.tmux_log())
        self.assertFalse(os.path.exists(os.path.join(self.base, "run", "afc-t.sh")))
        self.assertEqual(json.loads(read(os.path.join(self.cfg, ".claude.json"))), {"projects": {}})

    def test_a_kit_without_its_starter_starts_nothing(self) -> None:
        os.unlink(os.path.join(self.base, "host-kit", "16", "guard_start.py"))
        self.assertEqual(self.launch().returncode, 1)
        self.assertNotIn("new-session", self.tmux_log())

    def test_a_live_session_gets_its_message_and_a_guard(self) -> None:
        write(os.path.join(self.home, "live"), "")
        self.assertEqual(self.launch().stdout, "sent-keys afc-t\n")
        self.guard()

    def test_a_live_session_gets_its_message_without_one_too(self) -> None:
        write(os.path.join(self.home, "live"), "")
        self.limits("{")
        r = self.launch()
        self.assertEqual((r.returncode, r.stdout), (0, "sent-keys afc-t\n"))
        self.assertIn("the memory guard does not run: ", r.stderr)
        self.assertIn("-l go", self.tmux_log())

    def test_the_default_folder_and_a_checkout_say_that_nothing_guards(self) -> None:
        r = self.launch(own=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no memory protection: the session is in the default Claude folder", r.stderr)
        self.assertNotIn("CLAUDE_CONFIG_DIR", self.run_line())
        copy = os.path.join(self.dir, "checkout")
        os.mkdir(copy)
        shutil.copy(os.path.join(HERE, "ka_resume.sh"), copy)
        r = subprocess.run(["bash", os.path.join(copy, "ka_resume.sh"), "--session", SID, "--tmux", "afc-t", "--message", "go", "--model", "haiku",
                            "--cwd", self.cwd, "--config-dir", self.cfg], env={**self.env(), "KA_TRUST_ROOT": self.root},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("is no installed host kit", r.stderr)
        self.assertEqual(self.ours("memory_guard.py"), [])


class Ensured(Bridge):
    """`guard-ensure`, the runner's one try to bring the guard back (memory_watch.bring_back)."""

    def test_it_starts_the_guard_says_so_and_is_silent_the_next_time(self) -> None:
        r = self.bridge("guard-ensure")
        self.assertEqual((r.returncode, r.stdout, r.stderr.strip()), (0, "", "memory guard started"))
        guard = self.guard()
        self.assertEqual(gs.folders_of(guard.args), [self.cfg])
        r = self.bridge("guard-ensure")
        self.assertEqual((r.returncode, r.stderr, self.guard().pid), (0, "", guard.pid))

    def test_the_reason_comes_back_and_it_takes_no_argument(self) -> None:
        self.limits("{")
        self.no_guard(self.bridge("guard-ensure"), "memory_guard_limits.json")
        for more in (("--config-dir", self.cfg), ("x",)):
            self.assertEqual(self.bridge("guard-ensure", *more).returncode, 126)
        self.config(config_dirs={})
        self.no_guard(self.bridge("guard-ensure"), "no Claude folder of AFClaude")
        self.assertEqual(self.ours("memory_guard.py"), [])


class PushOnly(Bridge):
    """The phone message: the only session that starts without a guard, as it has the push tool and nothing else."""

    def test_it_goes_out_without_a_guard_and_says_why(self) -> None:
        self.limits("{")
        r = self.launch("--new", "--push-only")
        self.assertEqual((r.returncode, r.stdout), (0, "started afc-t\n"), r.stderr)
        self.assertIn("the memory guard does not run: ", r.stderr)
        self.assertIn("its session can start no process", r.stderr)
        args = shlex.split(self.run_line())
        self.assertEqual(args[args.index("--tools") + 1], "PushNotification")
        self.assertIn("--strict-mcp-config", args)
        (wait,) = json.loads(args[args.index("--settings") + 1])["hooks"]["PreToolUse"]
        self.assertEqual((wait["matcher"], wait["hooks"][0]["command"]), ("PushNotification", f"sleep {phone_push.QUIET}"))
        self.assertGreater(wait["hooks"][0]["timeout"], phone_push.QUIET)

    def test_with_a_guard_it_starts_it_and_no_other_session_gets_the_hook(self) -> None:
        self.assertEqual(self.launch("--new", "--push-only").returncode, 0)
        self.guard()
        self.assertEqual(self.launch("--new").returncode, 0)
        self.assertNotIn("PushNotification", self.run_line())

    def test_only_a_new_session(self) -> None:
        self.assertEqual(self.launch("--push-only").returncode, 126)
        write(os.path.join(self.home, "live"), "")
        self.assertEqual(self.launch("--new", "--push-only").returncode, 1)
        self.assertNotIn("send-keys", self.tmux_log())

    def test_no_other_flag_gives_it_a_tool_back(self) -> None:
        self.limits("{")
        self.assertEqual(self.launch("--new", "--push-only", "--no-tools").returncode, 0)
        self.assertEqual(self.run_line().count("--tools"), 1)
        self.assertEqual(self.launch("--new", "--no-tools").returncode, 1)


class Paths(Bridge):
    """Every way AFClaude starts a claude (test_workroot.CallSites keeps the list of the ka_resume.sh ones complete): the argv
    each one builds, through the bridge's check and the real script. All starts of a run, a continue, an answer, a review,
    a compaction and a new task-manager are keepalive.fire."""

    def through(self, argv: List[str], **_kw: Any) -> "subprocess.CompletedProcess[str]":
        if os.path.basename(argv[0]) == "ka_resume.sh":
            self.launched.append(argv[argv.index("--tmux") + 1])
            return self.bridge("ka_resume.sh", *argv[1:])
        return subprocess.CompletedProcess(argv, 0, "", "")

    def setUp(self) -> None:
        super().setUp()
        self.launched: List[str] = []
        self.place = workroot.LaunchPlan(self.root, self.cfg, self.cwd)

    def marked(self) -> None:
        self.assertEqual(len(self.launched), 1)
        self.assert_marks(self.launched[0])
        self.guard()

    def test_fire_a_new_session_and_a_resumed_one(self) -> None:
        for new in (True, False):
            self.launched = []
            with mock.patch.object(ka.host, "run_on_host", self.through), mock.patch.object(ka, "launch_place", lambda *a: self.place), \
                    mock.patch.object(ka, "record_launch_place"), mock.patch.object(ka, "record_typed"), \
                    mock.patch.object(ka, "cleared_refusal", lambda _s: None), mock.patch.object(ka, "tmux_name", lambda _s: "afc-fire"):
                rc, _, err = ka.fire(SID, self.cwd, "go", "resume", new=new, driver="auto", prompt="continue")
            self.assertEqual(rc, 0, err)
            self.marked()

    def test_the_phone_message(self) -> None:
        with mock.patch.object(phone_push.host, "run_on_host", self.through), mock.patch.object(phone_push, "_place", lambda: self.place), \
                mock.patch.object(phone_push, "_record"), mock.patch.object(phone_push.claude_auth, "blocks_push", lambda *a: False), \
                mock.patch.object(phone_push, "_wait", lambda *a: phone_push.SENT):
            self.assertEqual(phone_push.send("hello"), phone_push.SENT)
        self.marked()

    def test_the_host_checks_turn_and_the_restores(self) -> None:
        for how in ({"new": True}, {"new": False, "no_tools": True}):
            self.launched = []
            ctx = SimpleNamespace(call=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "")
                                  if argv[0] == "tmux" else self.through(argv))
            hostcheck.haiku_turn(ctx, SID, self.cwd, self.cfg, **how)  # type: ignore[arg-type]
            self.marked()

    def test_the_headless_calls_stay_unmarked_and_can_run_no_command(self) -> None:
        """They use the login and the usage cache of the default Claude folder: naming AFClaude's would switch both. None of
        them has a tool that starts a process, so there is nothing for the guard to end."""
        haiku = ["claude", "-p", "--model", "haiku", "--no-session-persistence", "--output-format", "json", "--tools=", "--strict-mcp-config",
                 "--permission-mode", "dontAsk", "--disable-slash-commands"]
        probe = ["claude", "-p", "--model", "claude-opus-9", *gs.host_exec.PROBE_ARGS]
        usage = ["claude", "-p", "--no-session-persistence", "--permission-mode", "dontAsk", "/usage"]
        self.assertEqual(sorted(ka.POKE_ARGV), sorted(haiku))
        for argv in (haiku, probe, usage, ["claude", "agents", "--json"], ["claude", "auth", "status"]):
            log = os.path.join(self.home, "claude.log")
            write(log, "")
            r = self.bridge(*argv, given="hi")
            self.assertEqual(r.returncode, 0, r.stderr)
            got = read(log)
            self.assertNotIn("CLAUDE_CONFIG_DIR=", got)
            self.assertNotIn("CLAUDE_GUARD_DISABLE=", got)
            if "-p" in argv and "/usage" not in argv:
                self.assertIn(" --tools= ", got.splitlines()[0] + " ")
        self.assertIn("--tools=SendMessage", gs.host_exec.RC_SEND_FLAGS)
        self.assertEqual(self.bridge(*[a for a in haiku if a != "--tools="], given="hi").returncode, 126)


if __name__ == "__main__":
    unittest.main()
