"""docker/install_host_bridge.sh --renew / --back (docker/kit_renew.py) run for real against a throwaway HOME and a
throwaway git checkout of the kit's files, with a stub for the memory guard: no real kit, key, authorized_keys or
guard process is ever touched (HOME is checked before every run)."""

import fcntl
import json
import os
import pwd
import re
import resource
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

import host

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "docker"))
import kit_renew  # noqa: E402

OLD = host.HOST_KIT_VERSION
NEW = str(int(OLD) + 1)
STUB = """#!/usr/bin/env python3
import os, sys
here = os.path.realpath(__file__)
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(here))), "guard.calls"), "a") as fh:
    fh.write(os.path.basename(os.path.dirname(here)) + " " + sys.argv[1] + "\\n")
"""
NO_ENSURE = STUB + 'if sys.argv[1] == "ensure":\n    sys.exit("the memory guard does not run: faked")\n'
NO_CHECK_THROUGH_LINK = STUB + 'if sys.argv[1] == "check" and "/current/" in sys.argv[0]:\n    sys.exit("faked self-test")\n'
STEPS = ("locked", "commit-read", "staging", "staged", "tested", "version-folder", "before-rename", "switched",
         "before-guard", "guard-replaced")
AFTER_SWITCH = ("switched", "before-guard", "guard-replaced")
# `ensure` waits for the file `release` in the share folder: a renewal that takes as long as a test needs
SLOW = STUB + """if sys.argv[1] == "ensure":
    import time
    for _ in range(1200):
        if os.path.exists(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(here))), "release")):
            break
        time.sleep(0.05)
"""


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


class Renew(unittest.TestCase):
    def setUp(self):
        if not shutil.which("ssh-keygen") or not shutil.which("git"):
            self.skipTest("no ssh-keygen or git")
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="renew-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.repo, self.root, self.data = (os.path.join(self.tmp, n) for n in ("home", "repo", "root", "data"))
        self.cdir = os.path.join(self.root, ".claude-afclaude")
        for d in (self.home, os.path.join(self.home, ".ssh"), self.root, self.cdir, self.data):
            os.mkdir(d)
        for rel in ("docker/install_host_bridge.sh", "docker/kit_renew.py", "host.py", *(rel for _, rel in host.KIT_FILES)):
            os.makedirs(os.path.dirname(os.path.join(self.repo, rel)), exist_ok=True)
            shutil.copy(os.path.join(HERE, rel), os.path.join(self.repo, rel))
        self.write("docker/host-kit/guard_start.py", STUB)
        self.git("init", "-q")
        self.old_commit = self.commit()
        claude = os.path.join(self.home, "claude-stub")
        with open(claude, "w") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(claude, 0o755)
        r = self.script("--root", self.root, "--data", self.data, "--claude", claude, "--claude-config-dir", self.cdir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.base = os.path.join(self.home, ".local", "share", "afclaude")
        self.kits = os.path.join(self.base, "host-kit")
        self.before = self.untouchable()

    # --- the helpers ---

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AFCLAUDE_", "XDG_", "SSH_", "GIT_"))}
        env.update(HOME=self.home, **extra)
        real = pwd.getpwuid(os.getuid()).pw_dir
        # nothing runs unless HOME is the throwaway one
        self.assertTrue(env["HOME"].startswith(self.tmp + os.sep))
        self.assertNotEqual(os.path.realpath(env["HOME"]), os.path.realpath(real))
        return env

    def script(self, *args, limit=None, **extra):
        pre = None if limit is None else lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        return subprocess.run(["bash", os.path.join(self.repo, "docker", "install_host_bridge.sh"), *args], env=self.env(**extra),
                              capture_output=True, text=True, timeout=120, preexec_fn=pre)

    def renew(self, version=NEW, mark=None, **kw):
        return self.script("--renew", version, mark or self.fingerprint(), **kw)

    def signalled(self, at, sig, *args):
        """The program with `sig` sent to itself at step `at`."""
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import kit_renew\n"
                f"kit_renew.step = lambda n: os.kill(os.getpid(), {int(sig)}) if n == {at!r} else None\n"
                "sys.exit(kit_renew.main(sys.argv[2:]))")
        return subprocess.run([sys.executable, "-I", "-c", code, os.path.join(self.repo, "docker"), *args], env=self.env(),
                              capture_output=True, text=True, timeout=120)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              env=self.env(), capture_output=True, text=True, check=True).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "kit")
        return self.git("rev-parse", "HEAD")

    def write(self, rel, text):
        with open(os.path.join(self.repo, rel), "w") as fh:
            fh.write(text)

    def patch(self, rel, old, new):
        text = read(os.path.join(self.repo, rel)).decode()
        self.assertIn(old, text)
        self.write(rel, text.replace(old, new))

    def newer(self, guard=None):
        """Commit a newer kit."""
        self.patch("docker/host-kit/host_exec.py", f'HOST_KIT_VERSION = "{OLD}"', f'HOST_KIT_VERSION = "{NEW}"')
        if guard:
            self.write("docker/host-kit/guard_start.py", guard)
        self.commit()

    def newer_guard(self, text):
        self.write("docker/host-kit/guard_start.py", text)
        self.commit()

    def committed(self):
        return {name: subprocess.run(["git", "-C", self.repo, "cat-file", "blob", f"HEAD:{rel}"], env=self.env(), check=True,
                                     capture_output=True).stdout for name, rel in host.KIT_FILES}

    def fingerprint(self):
        return kit_renew.fingerprint(self.committed())

    def current(self):
        return os.readlink(os.path.join(self.kits, "current"))

    def untouchable(self):
        """authorized_keys, the key, its copy, host.json and the afclaude link: content and time."""
        base = os.path.join(self.home, ".local", "share", "afclaude")
        paths = [os.path.join(self.home, ".ssh", "authorized_keys"), os.path.join(base, "host.json"),
                 os.path.join(base, "bridge-key", "host_bridge_ed25519"), os.path.join(self.data, "bridge", "host_bridge_ed25519")]
        link = os.path.join(self.home, ".local", "bin", "afclaude")
        return [(read(p), os.stat(p).st_mtime_ns) for p in paths] + [(os.readlink(link), os.lstat(link).st_mtime_ns)] \
            + [sorted(os.listdir(os.path.join(self.home, ".ssh")))]

    def state(self):
        with open(os.path.join(self.base, "renew.state")) as fh:
            return json.load(fh)

    def calls(self):
        with open(os.path.join(self.base, "guard.calls")) as fh:
            return fh.read().split("\n")[:-1]

    def leftovers(self):
        return sorted(n for n in os.listdir(self.kits) if n.startswith(".")) + \
            sorted(n for n in os.listdir(self.base) if n.startswith(".renew.state."))

    def refused(self, r, why, version=OLD):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stderr, why)
        self.assertEqual(self.current(), version)
        self.assertEqual(self.untouchable(), self.before)
        self.assertEqual(self.leftovers(), [])
        state = self.state()
        self.assertEqual(state["state"], "failed")
        self.assertRegex(state["reason"], why)
        self.assertTrue(state["at"])

    # --- the tests ---

    def test_the_home_the_installer_sees_is_the_throwaway_one(self):
        r = subprocess.run(["bash", "-c", 'echo "$HOME ${XDG_DATA_HOME-none}"'], env=self.env(), capture_output=True, text=True)
        self.assertEqual(r.stdout.split(), [self.home, "none"])
        self.assertTrue(os.path.isfile(os.path.join(self.base, "host.json")))

    def test_a_renewal_adds_the_version_folder_and_moves_the_link_only(self):
        self.newer()
        r = self.renew()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.current(), NEW)
        self.assertEqual(self.untouchable(), self.before)
        for name, content in self.committed().items():
            path = os.path.join(self.kits, NEW, name)
            self.assertEqual(read(path), content, name)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o644 if name in kit_renew.PLAIN else 0o755, name)
        self.assertTrue(os.path.isdir(os.path.join(self.kits, OLD)))
        self.assertEqual(self.calls()[-1], f"{NEW} ensure")
        state = self.state()
        self.assertEqual((state["state"], state["version"], state["from"]), ("done", NEW, OLD))
        self.assertEqual(self.leftovers(), [])

    def test_the_files_come_from_the_commit_never_from_the_working_folder(self):
        self.newer()
        mark = self.fingerprint()
        for _, rel in host.KIT_FILES:
            if rel != os.path.join("docker", "kit_renew.py"):   # the program the installer itself runs (kit-renew: below)
                self.write(rel, "raise SystemExit('from the working folder')\n")
        r = self.renew(mark=mark)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual({n: read(os.path.join(self.kits, NEW, n)) for n, _ in host.KIT_FILES}, self.committed())

    def test_undo_goes_back_to_where_the_last_run_started_without_the_checkout(self):
        self.refused(self.script("--undo"), "nothing to undo")
        self.newer()
        self.assertEqual(self.renew().returncode, 0)
        r = self.script("--undo")                       # the checkout still holds the newer kit
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.current(), OLD)
        self.assertEqual(self.untouchable(), self.before)
        self.assertEqual(self.calls()[-1], f"{OLD} ensure")
        self.assertEqual((self.state()["state"], self.state()["version"]), ("done", OLD))
        self.refused(self.script("--undo"), "nothing to undo")

    def test_undo_after_back_is_the_newer_kit_again(self):
        self.newer()
        self.assertEqual(self.renew().returncode, 0)
        self.git("checkout", "-q", self.old_commit)
        self.assertEqual(self.script("--back").returncode, 0)
        r = self.script("--undo")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.current(), NEW)
        self.assertEqual(self.untouchable(), self.before)

    def test_undo_after_a_failed_renewal_changes_nothing(self):
        self.newer()
        self.assertEqual(self.renew(mark="0" * 64).returncode, 1)
        self.refused(self.script("--undo"), "nothing to undo")

    def test_wrong_fingerprint_or_version_and_nothing_of_the_commit_runs(self):
        self.newer()
        self.refused(self.renew(mark="0" * 64), "fingerprint")
        self.refused(self.renew(version=str(int(NEW) + 1)), "holds kit")
        self.assertNotIn(f"{NEW} ", "".join(self.calls()))
        self.assertFalse(os.path.exists(os.path.join(self.kits, NEW)))

    def test_the_same_or_a_lower_version_is_refused(self):
        self.refused(self.renew(version=OLD), "not newer")
        self.patch("docker/host-kit/host_exec.py", f'HOST_KIT_VERSION = "{OLD}"', f'HOST_KIT_VERSION = "{int(OLD) - 1}"')
        self.commit()
        self.refused(self.renew(version=str(int(OLD) - 1)), "not newer")

    def test_a_kit_that_needs_a_new_host_json_or_key_names_the_full_installer(self):
        line = re.escape(os.path.join(self.repo, "docker", "install_host_bridge.sh"))
        self.patch("docker/host-kit/host_exec.py", "CONFIG_FORMAT = 2", "CONFIG_FORMAT = 3")
        self.newer()
        self.refused(self.renew(), "new host.json or bridge key: run " + line)
        self.patch("docker/host-kit/host_exec.py", "CONFIG_FORMAT = 3", "CONFIG_FORMAT = 2\nBRIDGE_KEY_FORMAT = 2")
        self.commit()
        self.refused(self.renew(), "new host.json or bridge key: run " + line)

    def test_a_commit_without_the_kit_or_no_git_changes_nothing(self):
        self.newer()
        mark = self.fingerprint()
        bin_ = os.path.join(self.tmp, "nogit")
        os.mkdir(bin_)
        for tool in ("bash", "python3", "dirname"):
            os.symlink(shutil.which(tool), os.path.join(bin_, tool))
        self.refused(self.renew(mark=mark, PATH=bin_), "git could not be run")
        os.unlink(os.path.join(self.repo, "host.py"))
        self.commit()
        self.refused(self.renew(mark=mark), "git cat-file failed")

    def test_a_full_disk_leaves_everything_as_it_was(self):
        self.newer()
        self.refused(self.renew(limit=4096), "File too large")
        os.unlink(os.path.join(self.base, "renew.state"))
        r = self.renew(limit=0)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual((self.current(), self.untouchable(), self.leftovers()), (OLD, self.before, []))
        self.assertFalse(os.path.exists(os.path.join(self.base, "renew.state")))

    def test_a_guard_that_cannot_start_puts_the_old_kit_and_guard_back(self):
        self.newer(NO_ENSURE)
        self.refused(self.renew(), rf"faked; kit {OLD} is back")
        self.assertEqual(self.calls()[-2:], [f"{NEW} ensure", f"{OLD} ensure"])

    def test_a_self_test_that_fails_through_the_link_puts_the_old_kit_back(self):
        self.newer(NO_CHECK_THROUGH_LINK)
        self.refused(self.renew(), rf"faked self-test; kit {OLD} is back")

    def test_going_back_that_fails_too_names_the_repair(self):
        self.write("docker/host-kit/guard_start.py", NO_ENSURE)
        self.patch_installed(OLD, NO_ENSURE)
        self.newer()
        r = self.renew()
        self.assertEqual(r.returncode, 1)
        self.assertIn("going back to kit", self.state()["reason"])
        self.assertIn(f"ln -sfn {OLD}", r.stderr)
        self.assertEqual(self.untouchable(), self.before)

    def patch_installed(self, version, text):
        with open(os.path.join(self.kits, version, "guard_start.py"), "w") as fh:
            fh.write(text)

    def test_ended_by_a_signal_after_the_switch_the_old_kit_is_back(self):
        self.newer()
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            r = self.signalled("switched", sig, "--renew", NEW, self.fingerprint())
            self.refused(r, rf"ended by signal {int(sig)}; kit {OLD} is back")

    def test_kill_9_at_every_step(self):
        self.newer()
        mark = self.fingerprint()
        install_env = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(install_env)))
        for at in STEPS:
            with self.subTest(at=at):
                r = self.signalled(at, signal.SIGKILL, "--renew", NEW, mark)
                self.assertEqual(r.returncode, -signal.SIGKILL, r.stdout + r.stderr)
                switched = at in AFTER_SWITCH
                self.assertEqual(self.current(), NEW if switched else OLD)
                self.assertEqual(self.untouchable(), self.before)
                self.assertEqual(self.state()["state"], "running")
                os.environ.update(self.env())
                seen = kit_renew.status(kit_renew.Install())
                self.assertEqual((seen["state"], seen["reason"]),
                                 ("failed", f"stopped halfway, version {NEW if switched else OLD} is still running"))
                if at == "staging":
                    self.assertTrue(any(n.startswith(kit_renew.STAGE_PREFIX) for n in self.leftovers()))
                r = self.renew(mark=mark)
                self.assertIn("was cut off", r.stderr)
                self.assertEqual(r.returncode, 1 if switched else 0, r.stdout + r.stderr)
                self.assertEqual((self.current(), self.leftovers()), (NEW, []))
                os.unlink(os.path.join(self.kits, "current"))          # the next round starts from the old kit again
                os.symlink(OLD, os.path.join(self.kits, "current"))
                shutil.rmtree(os.path.join(self.kits, NEW))

    def test_one_at_a_time(self):
        self.newer()
        with open(os.path.join(self.base, "renew.lock"), "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            r = self.renew()
        self.assertEqual(r.returncode, 1)
        self.assertIn("another renewal", r.stderr)
        self.assertEqual(self.current(), OLD)
        self.assertFalse(os.path.exists(os.path.join(self.base, "renew.state")))

    def test_any_other_option_is_refused(self):
        self.newer()
        mark = self.fingerprint()
        for args in (("--renew", NEW, mark, "--root", self.root), ("--data", self.data, "--renew", NEW, mark),
                     ("--back", "--from", "172.28.0.0/24"), ("--back", "--renew", NEW, mark), ("--renew", NEW),
                     ("--renew", NEW, mark[:-1]), ("--renew", "../x", mark), ("--back", "--help")):
            with self.subTest(args=args):
                r = self.script(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertEqual((self.current(), self.untouchable()), (OLD, self.before))
                self.assertFalse(os.path.exists(os.path.join(self.base, "renew.state")))

    def test_no_installed_kit_nothing_is_made(self):
        os.unlink(os.path.join(self.kits, "current"))
        r = self.renew(version=NEW)
        self.assertEqual(r.returncode, 1)
        self.assertIn("full installer", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.base, "renew.lock")))

    def test_back_goes_to_the_older_version_the_checkout_holds(self):
        self.newer()
        self.assertEqual(self.renew().returncode, 0)
        self.refused(self.script("--back"), "no older one", NEW)
        self.git("reset", "-q", "--hard", self.old_commit)
        r = self.script("--back")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.current(), self.untouchable()), (OLD, self.before))
        self.assertEqual(self.calls()[-1], f"{OLD} ensure")
        self.assertEqual(self.state()["action"], "back")
        self.assertTrue(os.path.isdir(os.path.join(self.kits, NEW)))

    def test_back_refuses_a_version_folder_that_differs_from_the_checkout(self):
        self.newer()
        self.assertEqual(self.renew().returncode, 0)
        self.git("reset", "-q", "--hard", self.old_commit)
        with open(os.path.join(self.kits, OLD, "ka_resume.sh"), "a") as fh:
            fh.write("# changed\n")
        self.refused(self.script("--back"), "differs from the checkout", NEW)

    def test_a_version_folder_that_holds_other_files_is_never_changed(self):
        self.newer()
        os.mkdir(os.path.join(self.kits, NEW))
        self.refused(self.renew(), "never changed")
        self.assertEqual(os.listdir(os.path.join(self.kits, NEW)), [])

    # --- the bridge's kit-renew (host_exec.py of the installed kit, as `--run`: its HOME is the throwaway one) ---

    def bridge_argv(self, command):
        return [sys.executable, os.path.join(self.kits, "current", "host_exec.py"), "--run", command]

    def bridge(self, command):
        return subprocess.run(self.bridge_argv(command), env=self.env(), capture_output=True, text=True, timeout=60)

    def ask(self, version=NEW, mark=None):
        return self.bridge(f"kit-renew {version} {mark or self.fingerprint()}")

    def started(self, r):
        self.assertEqual((r.returncode, json.loads(r.stdout or "null")), (0, {"started": True, "version": NEW}), r.stderr)

    def denied(self, r, why):
        self.assertEqual(r.returncode, 126, r.stdout + r.stderr)
        self.assertRegex(r.stderr, why)

    def reported(self):
        r = self.bridge("kit-version")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["renew"]

    def until(self, what):
        for _ in range(600):
            if what():
                return
            time.sleep(0.05)
        with open(os.path.join(self.base, "renew.log")) as fh:
            self.fail("timed out; renew.log: " + fh.read())

    def ended(self):
        self.until(lambda: self.reported()["state"] in ("done", "failed"))
        return self.reported()

    def release(self):
        open(os.path.join(self.base, "release"), "w").close()

    def test_kit_renew_runs_the_installed_kit_and_the_commit_never_the_working_folder(self):
        self.newer()
        mark = self.fingerprint()
        planted = os.path.join(self.tmp, "planted-ran")
        for rel in ("docker/kit_renew.py", "docker/install_host_bridge.sh", *(rel for _, rel in host.KIT_FILES)):
            self.write(rel, f"#!/bin/sh\ntouch {planted}\n" if rel.endswith(".sh") else f"open({planted!r}, 'w').close()\n")
        self.assertEqual(self.reported(), {"state": "idle"})
        self.started(self.ask(mark=mark))
        state = self.ended()
        self.assertEqual((state["state"], state["action"], state["version"], state["from"]), ("done", "renew", NEW, OLD), state)
        self.assertEqual(self.current(), NEW)
        self.assertEqual(self.untouchable(), self.before)
        self.assertEqual({n: read(os.path.join(self.kits, NEW, n)) for n, _ in host.KIT_FILES}, self.committed())
        self.assertFalse(os.path.exists(planted))
        self.assertEqual(self.leftovers(), [])
        self.assertNotIn("__pycache__", os.listdir(os.path.join(self.kits, OLD)))
        info = json.loads(self.bridge("kit-version").stdout)
        self.assertEqual(info["platform"]["system"], os.uname().sysname)

    def test_kit_renew_takes_a_number_and_a_fingerprint_and_nothing_else(self):
        self.newer()
        mark = self.fingerprint()
        for command in ("kit-renew", f"kit-renew {NEW}", f"kit-renew {NEW} {mark} --back", f"kit-renew {NEW} {mark[:-1]}",
                        f"kit-renew {NEW} {mark.upper()}", f"kit-renew 0{NEW} {mark}", f"kit-renew ../{NEW} {mark}",
                        f"kit-renew --back {mark}", f"kit-renew {NEW} /etc/passwd", f"kit-renew '{NEW}\n' {mark}",
                        f"kit-renew {NEW} '{mark}\n'", f"--repo {self.repo} kit-renew {NEW} {mark}"):
            self.denied(self.bridge(command), "denied")
        for version in (OLD, str(int(OLD) - 1)):
            self.denied(self.ask(version=version, mark=mark), "not newer than the installed kit")
        self.assertFalse(os.path.exists(os.path.join(self.base, "renew.state")))
        self.assertEqual(self.current(), OLD)

    def test_kit_renew_a_second_call_while_one_runs_is_refused(self):
        self.newer(SLOW)
        self.addCleanup(self.release)
        self.started(self.ask())
        self.assertEqual(self.reported()["state"], "running")
        self.denied(self.ask(version=str(int(NEW) + 1)), "is running")
        self.assertIn("is running", self.script("--undo").stderr)
        self.release()
        self.assertEqual(self.ended()["state"], "done")

    def test_kit_renew_goes_on_when_the_connection_is_cut(self):
        self.newer(SLOW)
        self.addCleanup(self.release)
        # the session sshd would hold: the call inside a shell that stays, then the whole group is ended
        call = shlex.join(self.bridge_argv(f"kit-renew {NEW} {self.fingerprint()}"))
        session = subprocess.Popen(["bash", "-c", f"{call}; sleep 300"], env=self.env(), stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(session.stdout.close)
        self.assertIn(b"started", session.stdout.readline())
        self.assertGreater(session.pid, 1)
        os.killpg(session.pid, signal.SIGHUP)
        self.assertEqual(session.wait(timeout=30), -signal.SIGHUP)
        self.assertEqual(session.stdout.read(), b"")          # the renewal holds no pipe of the call
        self.release()
        self.assertEqual(self.ended()["state"], "done")
        self.assertEqual(self.current(), NEW)

    def age_state(self, **values):
        state = dict(self.state(), **values)
        if state["state"] == "running":
            state.pop("reason", None)                          # a run that is cut off has none
        with open(os.path.join(self.base, "renew.state"), "w") as fh:
            json.dump(state, fh)

    def test_kit_renew_for_a_kit_the_commit_does_not_hold_leaves_no_trace(self):
        self.newer()
        self.denied(self.ask(mark="0" * 64), "this fingerprint: pull and build first")
        self.denied(self.ask(version=str(int(NEW) + 1)), f"holds kit {NEW}")
        self.assertFalse(os.path.exists(os.path.join(self.base, "renew.state")))
        self.started(self.ask())
        self.assertEqual(self.ended()["state"], "done")

    def test_kit_renew_is_held_back_for_ten_minutes_after_a_failure(self):
        self.newer(NO_ENSURE)
        self.started(self.ask())
        state = self.ended()
        self.assertEqual(state["state"], "failed")
        self.assertIn("faked", state["reason"])
        self.assertEqual(self.current(), OLD)
        self.denied(self.ask(), "less than 10 minutes ago.*faked")
        ago = lambda s: (datetime.now(timezone.utc) - timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.age_state(at=ago(590))
        self.denied(self.ask(), "less than 10 minutes")
        self.age_state(state="running", at=ago(5))            # cut off: nobody holds the lock
        self.assertEqual(self.reported()["state"], "failed")
        self.assertIn("stopped halfway", self.reported()["reason"])
        self.denied(self.ask(), "stopped halfway")
        self.age_state(state="failed", at=ago(601))
        shutil.rmtree(os.path.join(self.kits, NEW))             # the failed run left its version folder
        self.newer_guard(STUB)
        self.started(self.ask())
        self.assertEqual(self.ended()["state"], "done")

    def test_kit_renew_with_a_state_that_cannot_be_read_is_refused_and_told(self):
        self.newer()
        with open(os.path.join(self.base, "renew.state"), "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.reported()["state"], "unknown")
        self.denied(self.ask(), "can't be read")
        self.assertEqual(self.current(), OLD)

    def inside(self, patch, command):
        """The installed host_exec.py answering `command` in a process of its own, `patch` applied to its renewal module
        (`kr`) first."""
        path = os.path.realpath(os.path.join(self.kits, "current", "host_exec.py"))
        code = ("import importlib.util, os, subprocess, sys\n"
                "sys.dont_write_bytecode = True\n"
                "spec = importlib.util.spec_from_file_location('he', sys.argv[1]); he = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(he)\n"
                "kr = he.renew_module(); he.renew_module = lambda: kr\n"
                + patch + "\nsys.exit(he.install_args(['--run', sys.argv[2]]))")
        return subprocess.run([sys.executable, "-I", "-c", code, path, command], env=self.env(), capture_output=True,
                              text=True, timeout=120)

    def test_kit_renew_a_flood_of_refused_calls_never_keeps_the_installer_out(self):
        self.newer()
        mark = self.fingerprint()
        stop, refused = threading.Event(), []

        def flood():
            while not stop.is_set():
                refused.append(self.ask(mark="0" * 64).returncode)

        loops = [threading.Thread(target=flood) for _ in range(4)]
        for t in loops:
            t.start()
        try:
            for _ in range(8):
                r = self.renew(mark=mark)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                r = self.script("--undo")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        finally:
            stop.set()
            for t in loops:
                t.join()
        self.assertEqual(set(refused), {126})

    def test_kit_renew_a_refused_call_never_takes_the_lock(self):
        self.newer()
        taken = os.path.join(self.tmp, "taken")
        patch = (f"orig = kr.Install.take_lock\n"
                 f"def take(self):\n    open({taken!r}, 'w').close()\n    return orig(self)\n"
                 "kr.Install.take_lock = take")
        self.denied(self.inside(patch, f"kit-renew {NEW} {'0' * 64}"), "pull and build first")
        self.assertFalse(os.path.exists(taken))
        with open(os.path.join(self.base, "renew.state"), "w") as fh:     # held back after a failure
            json.dump({"state": "failed", "reason": "faked",
                       "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, fh)
        self.denied(self.inside(patch, f"kit-renew {NEW} {self.fingerprint()}"), "less than 10 minutes")
        self.assertFalse(os.path.exists(taken))

    def test_kit_renew_a_renewal_that_ends_before_the_lock_is_taken_stays_done(self):
        self.newer()
        mark = self.fingerprint()
        line = [os.path.join(self.repo, "docker", "install_host_bridge.sh"), "--renew", NEW, mark]
        patch = ("orig = kr.Install.take_lock\n"
                 "def take(self):\n"
                 "    kr.Install.take_lock = orig\n"
                 f"    subprocess.run(['bash'] + {line!r}, stdout=subprocess.DEVNULL,\n"
                 "                   env={k: v for k, v in os.environ.items() if k != 'SSH_ORIGINAL_COMMAND'})\n"
                 "    return orig(self)\n"
                 "kr.Install.take_lock = take")
        self.denied(self.inside(patch, f"kit-renew {NEW} {mark}"), "not newer than the installed kit")
        self.assertEqual((self.state()["state"], self.current()), ("done", NEW))

    def test_kit_renew_a_state_that_cannot_be_written_is_refused_and_logged(self):
        self.newer()
        patch = ("def full(self, **values):\n    raise OSError(28, 'No space left on device')\n"
                 "kr.Install.write_state = full")
        r = self.inside(patch, f"kit-renew {NEW} {self.fingerprint()}")
        self.denied(r, "No space left on device")
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("No space left on device", read(os.path.join(self.base, "host_exec.log")).decode())
        self.assertEqual(self.current(), OLD)

    def partial_clone(self, name):
        """-> (a clone of the kit's repo without its blobs whose config names a program to run, its marker, a blob)."""
        where, ran = os.path.join(self.tmp, name), os.path.join(self.tmp, name + "-ran")
        self.git("config", "uploadpack.allowFilter", "true")
        subprocess.run(["git", "clone", "-q", "--no-local", "--filter=blob:none", "--no-checkout", "file://" + self.repo, where],
                       env=self.env(), check=True, capture_output=True)
        subprocess.run(["git", "-C", where, "config", "remote.origin.uploadpack", f"touch {ran}; git-upload-pack"],
                       env=self.env(), check=True)
        return where, ran, self.git("rev-parse", "HEAD:host.py")

    def test_git_never_fetches_a_missing_object(self):
        where, ran, blob = self.partial_clone("control")
        subprocess.run(["git", "-C", where, "cat-file", "blob", blob], env=self.env(), check=True, capture_output=True)
        self.assertTrue(os.path.exists(ran), "this git no longer runs uploadpack: the test proves nothing")
        where, ran, blob = self.partial_clone("ours")
        with self.assertRaisesRegex(kit_renew.Refused, "git cat-file failed"):
            kit_renew.git(where, "cat-file", "blob", blob)
        self.assertFalse(os.path.exists(ran))

    def test_a_replace_ref_never_changes_what_is_installed(self):
        self.newer()
        committed, mark = self.committed(), self.fingerprint()
        real = self.git("rev-parse", "HEAD:docker/host-kit/session_limit.sh")
        other = os.path.join(self.tmp, "other")
        with open(other, "wb") as fh:
            fh.write(committed["session_limit.sh"] + b"# another kit\n")
        self.git("replace", real, self.git("hash-object", "-w", other))
        self.assertIn("another kit", self.git("cat-file", "blob", real))       # the ref is in force
        r = self.renew(mark=mark)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(read(os.path.join(self.kits, NEW, "session_limit.sh")), committed["session_limit.sh"])

    def test_the_lock_handed_over_must_be_the_renewal_s_own(self):
        self.newer()
        r = self.script("--renew", NEW, self.fingerprint(), **{kit_renew.LOCK_FD_ENV: "0"})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is not the renewal's lock", r.stderr)
        self.assertEqual(self.current(), OLD)


if __name__ == "__main__":
    unittest.main()
