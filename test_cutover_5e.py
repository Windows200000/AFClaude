#!/usr/bin/env python3
"""Tests for tools/cutover_5e.py (phase 5e E4): a dry-run runs only read-only commands, every preflight refusal, each phase's failure
leaves the documented state and names the next step, the password file (D-397) is private, never in argv/env/log and gone after the
setup, a second --apply is refused, the driver starts detached on a private tmux socket, and the rollback is refused without a
terminal, after a resume or by a non-owner (D-383). No test touches docker, git, tmux, the host kit or the live database: the runner
is a stub that records argv and answers from a table."""
import testenv  # noqa: F401  (first: the hermetic DB and data dirs)
import contextlib
import fcntl
import io
import json
import os
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "tools"))
import actions  # noqa: E402
import backup  # noqa: E402
import cutover_5e  # noqa: E402
import host  # noqa: E402
import store  # noqa: E402
import deploy  # noqa: E402
import phone_push  # noqa: E402
from cutover_5e import Cutover, CutoverError, RunLock, is_read_only  # noqa: E402
import move  # noqa: E402

SHA = "a" * 40
VER = "aaaaaaa"
HEALTHY = json.dumps([{"State": {"Status": "running", "Health": {"Status": "healthy", "Log": []}}}])
OLD_ENV = "AFCLAUDE_HOST_REPO=/old/repo\nHOST_HOME=/home/x\nAFCLAUDE_BRIDGE_USER=x\nAFCLAUDE_DATA=/old/data\nAFCLAUDE_SCHEDULER=runner\n"
HOST_JSON = {"roots": [], "data": "", "data_dirs": [], "config_dirs": {}}


def has_tokens(cmd, needle):
    """`needle`'s words appear as consecutive argv tokens of the joined command `cmd`, each one the token itself or
    its last path parts ("tasks.py" matches "/x/tasks.py"): not a substring, so the checkout's path never matches."""
    toks, want = cmd.split(" "), needle.split(" ")
    return any(all(t == w or t.endswith("/" + w) for t, w in zip(toks[i:i + len(want)], want))
               for i in range(len(toks) - len(want) + 1))


def shared_open(days=10):
    """What the kit's `host-config get` says of an open shared mode that ends in `days` (D-416)."""
    until = datetime.now(timezone.utc) + timedelta(days=days)
    return {"claude_config_shared_until": until.strftime("%Y-%m-%dT%H:%M:%SZ"), "claude_config_shared": {"open": True, "why": ""}}


class Done:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


FAR = datetime(2027, 1, 20, tzinfo=timezone.utc).timestamp() * 1000       # ms, after the tests' "now"


class FakeRun:
    """The injected runner: records (argv, kw), answers from a table. `fail`: predicate on the joined argv -> rc. `strict`: a
    changing command is an error (the dry-run test)."""

    def __init__(self, t, strict=False):
        self.t = t
        self.calls = []
        self.strict = strict
        self.fail = lambda cmd: 0
        self.login_rc = 0
        self.tmux_rc = 1
        self.git = {}                       # (path-less key) -> answer overrides: "status", "for-each-ref", "worktree", "branch"
        self.code_version = VER
        self.upstream = SHA
        self.setup_out = json.dumps({"steps": [{"name": "restore", "status": "done"}, {"name": "provision", "status": "done"}],
                                     "restore_record": {"mapped": 3, "install_epoch": 3}, "paused": True})
        self.validate_rc = 0
        self.validate_out = {"a": None, "b": None}                 # an override of the answer per part
        self.upstream_by = {}
        self.remote_by = {}                                        # checkout -> what `git ls-remote` prints
        self.wrapper = f"restore: into {t.new_root} (record of 2026-12-25T12:00:00Z)\n"
        self.ps_out = ""
        self.timeouts = set()

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        cmd = " ".join(argv)
        if self.strict and not is_read_only(list(argv), kw.get("env")):
            raise AssertionError(f"a changing command ran in a dry-run: {cmd}")
        if any(k in cmd for k in self.timeouts):
            raise subprocess.TimeoutExpired(argv, 1)
        rc = self.fail(cmd)
        if rc:
            return Done("", rc, "it broke")
        if argv[:1] == ["git"] and argv[1] == "-C":
            sub = argv[3:]
            if sub[:2] == ["rev-parse", "--abbrev-ref"]:
                return Done(self.git.get("branch", "main") + "\n")
            if sub[:2] == ["rev-parse", "@{u}"]:
                return Done(self.upstream_by.get(argv[2], self.upstream) + "\n")
            if sub[0] == "rev-parse":
                return Done(SHA + "\n")
            if sub[0] == "ls-remote":
                return Done(self.remote_by.get(argv[2], f"{SHA}\t{sub[2]}\n"))
            if sub[0] == "remote":
                return Done("ssh://remote/proj.git\n")
            if sub[0] == "status":
                return Done(self.git.get("status", ""))
            if sub[0] == "for-each-ref":
                return Done(self.git.get("for-each-ref", ""))
            if sub[0] == "worktree":
                return Done(self.git.get("worktree", f"{argv[2]}  {VER} [main]\n"))
        if argv[:1] == ["git"] and argv[1] == "clone":
            os.makedirs(argv[-1], exist_ok=True)
            return Done("")
        if argv[:2] == ["docker", "exec"] and argv[3:] == ["cat", "/app/CODE_VERSION"]:
            return Done(self.code_version + "\n")
        if argv[:2] == ["docker", "inspect"]:
            return Done(HEALTHY)
        if argv[:2] == ["docker", "ps"]:
            return Done(self.ps_out)
        if len(argv) == 4 and argv[1:3] == ["-I", "-c"]:
            return Done("", 0 if self.t.reader_ok else 1)
        if argv[-1:] == ["--help"] and os.path.basename(argv[1]) in ("afclaude.py", "tasks.py", "backup.py"):
            return Done(self.t.help_text.get(" ".join(argv[2:]), ""), 0 if " ".join(argv[2:]) in self.t.help_text else 2)
        if argv[:2] == ["claude", "-p"]:
            return self.t.on_claude(self.login_rc, kw)
        if argv == ["afclaude", "status"]:
            return Done(self.wrapper)
        if argv[:1] == ["tmux"] and "has-session" in argv:
            return Done("", self.tmux_rc)
        if argv[:1] == ["tmux"]:
            return Done("")
        if len(argv) == 1 and argv[0].endswith("host_exec.py"):
            return Done(json.dumps(self.t.host_json))
        if argv[:2] == ["docker", "compose"] and "run" in argv:
            self.t.on_oneoff(argv)
            if "afclaude.py" in argv and "setup" in argv:
                return Done(self.setup_out)
            if "afclaude.py" in argv and "validate" in argv:
                part = argv[argv.index("--part") + 1]
                return Done(self.validate_out[part] or json.dumps({"part": part, "ok": True, "items": [{"item": 1, "name": "x", "ok": True, "detail": ""}]}),
                            self.validate_rc)
        return Done("")

    def commands(self):
        return [" ".join(a) for a, _ in self.calls]

    def changing(self):
        return [c for a, kw in self.calls for c in [" ".join(a)] if not is_read_only(a, kw.get("env"))]

    def index(self, needle):
        for i, c in enumerate(self.commands()):
            if needle in c:
                return i
        raise AssertionError(f"{needle!r} not run: {self.commands()}")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cutover5e-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws = os.path.join(self.tmp, "Workspace")                  # the old working root
        self.old = os.path.join(self.ws, "work", "AFClaude")
        self.other = os.path.join(self.ws, "work", "Other")
        for d in (self.old, self.other, os.path.join(self.old, "docker"), os.path.join(self.old, "quickview")):
            os.makedirs(d, exist_ok=True)
        self.old_data = os.path.join(self.tmp, "olddata")
        os.makedirs(self.old_data)
        self.env_file = os.path.join(self.old, "docker", ".env")
        with open(self.env_file, "w") as fh:
            fh.write(OLD_ENV)
        with open(os.path.join(self.old, "quickview", ".env"), "w") as fh:
            fh.write(f"AFCLAUDE_DATA={self.old_data}\nOTHER=1\n")
        self.new_data = os.path.join(self.tmp, "AFClaude-data")
        self.new_root = os.path.join(self.tmp, "AFClaude-work")
        self.rundir = os.path.join(self.old_data, "cutover-5e")
        self.config_dir = os.path.join(self.new_root, ".claude-afclaude")
        self.host_json = {"roots": [self.ws, self.new_root], "data": self.old_data, "data_dirs": [self.new_data],
                          "config_dirs": {"afc": self.config_dir}, "claude_config_mode": "shared", **shared_open(),
                          "repos": [os.path.join(self.new_root, "AFClaude")]}
        self.alerts, self.pushes, self.lines, self.slept = [], [], [], []
        self.fenced = False
        self.new_running = []
        self.guard = self.kit = True
        self.interfaces = []
        self.reader_ok = True
        self.live = []
        self.holds = []
        self.free = 50 * 1024 ** 3
        self.system_disk = False
        self.new_facts = {"task_managers": ["sid-1"], "paused": True, "writes": []}
        self.paused = False
        self.timeline = []
        self.help_text = {}
        self.human = True
        self.tty = True
        self.said = "yes"
        self.mcp_profile = True
        self.fail_oneoff = lambda argv: 0
        self.projects = [{"name": "AFClaude", "path": self.old}, {"name": "Other", "path": self.other}]
        for p in (mock.patch.object(deploy, "ENV_FILE", self.env_file),
                  mock.patch.object(deploy, "mcp_enabled", return_value=False),
                  mock.patch.object(deploy, "name_prefix", return_value="afclaude")):
            p.start()
            self.addCleanup(p.stop)
        home = os.path.join(self.tmp, "home")                          # the default Claude folder is looked at: never the real one
        os.makedirs(os.path.join(home, ".claude"))
        p = mock.patch.dict(os.environ, {"HOME": home})
        p.start()
        self.addCleanup(p.stop)
        self.owner_dir = os.path.join(home, ".claude")
        self.lender = os.path.join(self.ws, "work", "throwaway")          # X0 part 2's throwaway folder
        self.on_sleep = lambda: None
        self.run = FakeRun(self)
        self.clock_t = [0.0]
        os.makedirs(self.rundir, exist_ok=True)

    def on_oneoff(self, argv):
        """What a one-off container does to the world (the stub's side effects)."""
        self.timeline.append(" ".join(a for a in argv if a.endswith(".py") or a in ("pause", "create", "setup", "validate")))
        if "tasks.py" in argv and "pause" in argv:
            self.paused = True
        if "backup.py" in argv and "create" in argv:
            os.makedirs(os.path.join(self.rundir, "move"), exist_ok=True)
            with open(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"), "w") as fh:
                fh.write("x")
            if "--move" in argv:
                self.fenced = True
        if "afclaude.py" in argv and "setup" in argv:
            os.makedirs(self.config_dir, exist_ok=True)
            with open(os.path.join(self.rundir, "setup-answers.json")) as fh:
                if json.load(fh)["credentials"] == "carry":
                    self.sign_in(self.config_dir, "CARRIED")
        if "unfence" in argv:
            self.fenced = False

    def on_claude(self, rc, kw):
        """The one model call of the driver. An accepted one may have renewed the login; a refused one empties it, as Claude Code does."""
        folder = kw["env"]["CLAUDE_CONFIG_DIR"]
        if rc:
            self.sign_in(folder, None)
            return Done(json.dumps({"type": "result", "is_error": True, "result": "Failed to authenticate: OAuth session expired and could not be "
                                    "refreshed"}), rc)
        return Done(json.dumps({"type": "result", "is_error": False, "result": "OK"}))

    def sign_in(self, folder, name, expires=FAR, ends=FAR, mode=0o600):
        """A made-up login in a Claude folder (`name` None: the emptied file of a refused one)."""
        os.makedirs(folder, mode=0o700, exist_ok=True)
        os.chmod(folder, 0o700)
        path = os.path.join(folder, ".credentials.json")
        with open(path, "w") as fh:
            json.dump({"claudeAiOauth": {"accessToken": name and f"a-{name}", "refreshToken": name and f"r-{name}", "expiresAt": expires if name else 0,
                                         "refreshTokenExpiresAt": ends}}, fh)
        os.chmod(path, mode)

    def signed_in(self, folder):
        """The name of the login in a folder: None = no file, "" = an emptied one."""
        path = os.path.join(folder, ".credentials.json")
        if not os.path.exists(path):
            return None
        with open(path) as fh:
            return (json.load(fh)["claudeAiOauth"]["accessToken"] or "a-")[2:]

    def throwaway(self, name="THROWAWAY"):
        self.sign_in(self.lender, name)
        with open(os.path.join(self.lender, ".claude.json"), "w") as fh:
            json.dump({"oauthAccount": {"email": "throwaway@example.invalid"}, "primaryApiKey": "never", "theme": "dark"}, fh)
        return self.lender

    def write_rehearsal(self, commit=VER, streak=2):
        with open(os.path.join(self.rundir, "rehearsal.json"), "w") as fh:
            json.dump({"commit": commit, "streak": streak}, fh)

    def write_answers(self, **kw):
        doc = {"claude_plan": "team", "credentials": "carry", "selection_digest": "abc", "new_data": self.new_data, "new_root": self.new_root,
               "x0_throwaway_dir": self.lender}
        doc.update(kw)
        if not os.path.exists(self.lender):
            self.throwaway()
        with open(os.path.join(self.rundir, "answers.json"), "w") as fh:
            json.dump(doc, fh)

    def summary(self, digest="0123456789abcdef", credentials=True):
        """A selection summary of the shape export.selection_summary writes (export.check_summary accepts it)."""
        return {"digest": digest, "mode": "shared", "credentials": credentials, "sessions": [], "project_dirs": [], "memory_dirs": [], "extras": [],
                "foreign": {}, "links": {}}

    def refused(self, needle, c=None):
        c = c or self.make()
        self.assertFalse(c.preflight(), self.text())
        self.assertIn(needle, " ".join(c.problems))

    def real_db(self, name="x.db"):
        """A database made by the real write path (store.connect + actions.perform), so the audit rows have their real shape: one task add
        before the restore, then the restore's stamp, then what the test adds."""
        path = os.path.join(self.tmp, name)
        conn = store.connect(path, create=True)
        actions.perform(conn, "task.add", {"title": "before"}, actor="cli", via="cli")
        time.sleep(0.02)
        store.set_meta(conn, "restored_at", store.now_iso())
        store.set_meta(conn, "install_epoch", 3)
        conn.commit()
        time.sleep(0.02)
        return path, conn

    def make(self, apply=False, mode="cutover", run=None, **kw):
        outer = self

        class C(Cutover):
            def mcp_configured(s):
                return outer.mcp_profile

            def old_data(s):
                return outer.old_data

            def old_db_facts(s):
                return {"working_root": outer.ws, "paused": True, "task_managers": [], "projects": [dict(p) for p in outer.projects]}

            def new_db_facts(s):
                return super().new_db_facts() if outer.new_facts is None else outer.new_facts

            def guard_ok(s):
                if not outer.guard:
                    print("a session-window start is at 23:00")
                return outer.guard

            def kit_ok(s):
                if not outer.kit:
                    print("the host kit is not installed")
                return outer.kit

            def missing_interfaces(s):
                return list(outer.interfaces)

            def disk_free(s, path):
                return outer.free

            def on_system_disk(s, path):
                return outer.system_disk

            def live_sessions(s):
                outer.timeline.append("live_sessions")
                if s.state.get("current") == "sessions_end":
                    assert outer.paused, "the old install was not paused when the driver looked at the sessions"
                return list(outer.live)

            def worker_holds(s):
                return list(outer.holds)

            def ask_save(s, session):
                outer.saved = getattr(outer, "saved", []) + [session["tmux"]]

            def old_fenced(s):
                return outer.fenced

            def new_side_running(s):
                return list(outer.new_running)

            def is_human_owner(s):
                return outer.human
        t = [0.0]

        def sleep(sec):
            self.slept.append(sec)
            t[0] += sec
            self.on_sleep()
        kw.setdefault("push", lambda text: self.pushes.append(text) or phone_push.SENT)
        kw.setdefault("old_checkout", self.old)
        kw.setdefault("environ", {})
        c = C(run or self.run, apply=apply, mode=mode, new_root=self.new_root, new_data=self.new_data, rundir=self.rundir,
              out=self.lines.append, alert=lambda s, b: self.alerts.append((s, b)),
              sleep=sleep, clock=lambda: t[0], now=lambda: datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc),
              task_manager="tm-1", isatty=lambda: self.tty, ask=lambda p: self.said, **kw)
        return c

    def text(self):
        return "\n".join(self.lines)

    def ready(self):
        self.write_rehearsal()
        self.write_answers()

    def state(self):
        with open(os.path.join(self.rundir, "state.json")) as fh:
            return json.load(fh)


class ReadOnlyTest(unittest.TestCase):
    def test_what_a_dry_run_may_run(self):
        kit = deploy.installed_kit_exec()
        self.assertTrue(is_read_only(["git", "-C", "/r", "rev-parse", "HEAD"]))
        self.assertTrue(is_read_only(["git", "-C", "/r", "status", "--porcelain"]))
        self.assertTrue(is_read_only(["git", "-C", "/r", "worktree", "list"]))
        self.assertTrue(is_read_only(["git", "-C", "/r", "remote", "get-url", "origin"]))
        self.assertTrue(is_read_only(["git", "-C", "/r", "ls-remote", "origin", "refs/heads/main"]))
        self.assertTrue(is_read_only(["tmux", "-S", "/s", "has-session", "-t", "=x"]))
        self.assertTrue(is_read_only(["docker", "ps", "-a"]))
        self.assertTrue(is_read_only([kit], {"SSH_ORIGINAL_COMMAND": "host-config get"}))
        self.assertTrue(is_read_only([kit], {"SSH_ORIGINAL_COMMAND": "kit-version"}))
        self.assertTrue(is_read_only(["/v/bin/python", "/r/afclaude.py", "validate", "--help"]))
        self.assertTrue(is_read_only(["python3", "/r/tasks.py", "start-insert", "add", "--help"]))

    def test_what_it_may_not(self):
        kit = deploy.installed_kit_exec()
        for argv, env in ((["git", "-C", "/r", "checkout", "x"], None), (["git", "-C", "/r", "ls-remote", "origin", "--upload-pack=x"], None),
                          (["git", "-C", "/r", "ls-remote", "ext::sh", "refs/heads/main"], None), (["git", "-C", "/r", "remote", "add", "o", "u"], None),
                          (["git", "clone", "a", "b"], None), (["git", "push"], None), (["claude", "auth", "login"], None),
                          (["claude", "-p", "x"], None), (["tmux", "new-session", "-d"], None), (["tmux", "kill-server"], None),
                          (["tmux", "has-session", "-t", "x"], None),               # the DEFAULT socket: never
                          ([kit], None), ([kit], {"SSH_ORIGINAL_COMMAND": "claude-restore afc 0"}),
                          (["docker", "compose", "run", "--rm", "x"], None), (["python3", "/r/afclaude.py", "setup", "--answers", "f"], None),
                          (["python3", "/r/other.py", "--help"], None), (["sh", "/r/afclaude.py", "--help"], None), (["docker", "stop", "c"], None), (["rm", "-rf", "/"], None), ([], None)):
            self.assertFalse(is_read_only(argv, env), argv)

    def test_read_refuses_a_changing_command_and_the_runner_has_no_default(self):
        run = mock.Mock()
        c = Cutover(run, apply=False)
        with self.assertRaises(ValueError):
            c.read(["git", "clone", "a", "b"])
        run.assert_not_called()
        with self.assertRaises(TypeError):
            Cutover()


class OneOffTest(Base):
    """A one-off replaces the image's entrypoint, which writes the bridge's known_hosts file: without it every host call fails on the strict
    host key check. Its shell runs here as docker would run it (`sh <the words after the service>`), with a stub `python3`."""

    ARGS = ["backup.py", "create", "--out", "/cutover/a b", "$(echo no)", "it's", '"q"', "*"]

    def shell(self, key="ssh-ed25519 AAAAC3key root@h\n", kh=None):
        argv, _ = self.make().oneoff(True, self.ARGS)
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "sh")
        hk = os.path.join(self.tmp, "host.pub")
        if key is not None:
            with open(hk, "w") as fh:
                fh.write(key)
        bin_ = os.path.join(self.tmp, "bin")
        os.makedirs(bin_, exist_ok=True)
        with open(os.path.join(bin_, "python3"), "w") as fh:
            fh.write("#!/bin/sh\nprintf '[%s]' \"$@\"\necho to-stderr >&2\nexit 7\n")
        os.chmod(os.path.join(bin_, "python3"), 0o755)
        self.kh = kh or os.path.join(self.tmp, "known_hosts")
        env = {"PATH": f"{bin_}:/usr/bin:/bin", "AFCLAUDE_BRIDGE_KNOWN_HOSTS": self.kh, "AFCLAUDE_HOST_PUBKEY": hk}
        return subprocess.run(["sh", *argv[argv.index("afclaude-runner") + 1:]], capture_output=True, text=True, env=env, timeout=60)

    def test_it_writes_known_hosts_and_keeps_the_arguments_exit_code_and_stdout(self):
        r = self.shell()
        self.assertEqual((r.returncode, r.stderr), (7, "to-stderr\n"))
        self.assertEqual(r.stdout, "".join(f"[{a}]" for a in self.ARGS))     # nothing of the shell's own on stdout (the JSON document)
        with open(self.kh) as fh:
            self.assertEqual(fh.read(), "afclaude-host ssh-ed25519 AAAAC3key\n")

    def test_without_a_known_hosts_file_nothing_runs(self):
        for why, kw in (("no host key", {"key": None}), ("an empty key", {"key": ""}), ("half a key", {"key": "ssh-ed25519\n"}),
                        ("a file that can't be written", {"kh": self.tmp})):
            with self.subTest(why):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(os.path.join(self.tmp, "host.pub"))
                r = self.shell(**kw)
                self.assertEqual((r.returncode, r.stdout), (78, ""), r.stderr)
                self.assertIn("no known_hosts for the host bridge", r.stderr)
                self.assertIn("nothing was run", r.stderr)
                self.assertFalse(os.path.isfile(self.kh))

    def test_the_image_the_entrypoint_and_the_driver_name_the_same_files(self):
        def read(name):
            with open(os.path.join(HERE, "docker", name)) as fh:
                return fh.read()
        image = re.search(r"\bAFCLAUDE_BRIDGE_KNOWN_HOSTS=(\S+)", read("Dockerfile")).group(1)
        for var, path in (("AFCLAUDE_BRIDGE_KNOWN_HOSTS", image), ("AFCLAUDE_HOST_PUBKEY", "/run/host_ssh/ssh_host_ed25519_key.pub")):
            default = "${%s:-%s}" % (var, path)
            self.assertIn(default, read("entrypoint.sh"))
            self.assertIn(default, cutover_5e.ONEOFF_SH)
        self.assertIn(":/run/host_ssh/ssh_host_ed25519_key.pub:ro", read("compose.services.yml"))

    def test_the_hand_run_one_offs_hint_writes_known_hosts_first(self):
        """The command `backup.py` and the move tell the reader to run (backup.oneoff_hint): its shell, run with the paths moved into tmp."""
        words = shlex.split(cutover_5e.backup.oneoff_hint("create --move ...").strip("`"))
        self.assertEqual(words[words.index("--entrypoint") + 1], "sh")
        hk, kh, bin_ = (os.path.join(self.tmp, n) for n in ("host.pub", "known_hosts", "bin"))
        script = words[-1].replace("/run/host_ssh/ssh_host_ed25519_key.pub", hk).replace("/tmp/afclaude_known_hosts", kh)
        self.assertNotIn("/run/", script)
        os.makedirs(bin_)
        with open(os.path.join(bin_, "python3"), "w") as fh:
            fh.write("#!/bin/sh\nprintf '[%s]' \"$@\"\n")
        os.chmod(os.path.join(bin_, "python3"), 0o755)

        def run():
            return subprocess.run(["sh", "-c", script], capture_output=True, text=True, env={"PATH": f"{bin_}:/usr/bin:/bin"}, timeout=60)
        r = run()                                                                  # no host key: nothing runs
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        with open(hk, "w") as fh:
            fh.write("ssh-ed25519 AAAAC3key root@h\n")
        r = run()
        self.assertEqual((r.returncode, r.stdout), (0, "[backup.py][create][--move][...]"), r.stderr)
        with open(kh) as fh:
            self.assertEqual(fh.read(), "afclaude-host ssh-ed25519 AAAAC3key root@h\n")   # the comment field is allowed in known_hosts


class FoldersTest(Base):
    def test_derived_next_to_the_workspace_folder_never_baked_in(self):
        d, w = cutover_5e.derive_folders("/some/where/Workspace")
        self.assertEqual((d, w), ("/some/where/AFClaude-data", "/some/where/AFClaude-work"))
        c = self.make()
        c.new_root = c.new_data = c.rundir = ""
        c.derive()
        self.assertEqual(c.new_data, os.path.join(self.tmp, "AFClaude-data"))
        self.assertEqual(c.new_root, os.path.join(self.tmp, "AFClaude-work"))
        self.assertEqual(c.rundir, os.path.join(self.old_data, "cutover-5e"))            # inside the OLD data folder

    def test_env_text_keeps_the_old_lines_and_flips(self):
        t = cutover_5e.env_text_for(OLD_ENV, {"AFCLAUDE_DATA": "/n", "AFCLAUDE_READERS": "bridge"})
        self.assertIn("AFCLAUDE_DATA=/n", t)
        self.assertIn("HOST_HOME=/home/x", t)
        self.assertIn("AFCLAUDE_READERS=bridge", t)
        self.assertIn("phase 5e", t)
        self.assertNotIn("5b K7", t)


class DryRunTest(Base):
    def test_a_dry_run_runs_only_read_only_commands_and_changes_nothing(self):
        self.ready()
        self.run.strict = True
        before = sorted(os.listdir(self.rundir))
        c = self.make()
        self.assertEqual(c.go(), 0)
        self.assertEqual(self.run.changing(), [])
        self.assertEqual(sorted(os.listdir(self.rundir)), before)
        self.assertFalse(os.path.exists(self.new_root))
        t = self.text()
        for ph in cutover_5e.PHASES[1:]:
            self.assertIn(f"  {ph}:", t)
        self.assertIn("backup.py create", t)
        self.assertIn("--password-file /cutover/move.pw", t)
        self.assertIn("Preflight OK", t)

    def test_the_dry_run_prints_a_failed_preflight_and_exits_1(self):
        self.ready()
        self.guard = False
        self.run.strict = True
        c = self.make()
        self.assertEqual(c.go(), 1)
        self.assertIn("would refuse", self.text())
        self.assertEqual(self.run.changing(), [])


class PreflightTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_all_good(self):
        self.assertTrue(self.make().preflight(), self.text())

    def test_without_the_images_python_the_move_is_refused(self):
        with mock.patch.object(cutover_5e.shutil, "which", lambda name: None if name == "python3.12" else f"/usr/bin/{name}"):
            self.refused("no python3.12 on PATH")

    def test_without_the_mcp_profile_the_move_is_refused(self):
        self.mcp_profile = False
        self.refused("COMPOSE_PROFILES=mcp")

    def test_the_mcp_profile_is_read_from_the_old_env_file_only(self):
        c = self.make()
        with mock.patch.object(deploy, "mcp_enabled", return_value=True) as enabled:
            self.assertTrue(Cutover.mcp_configured(c))
        enabled.assert_called_once_with(os.path.join(c.old, "docker", ".env"), {})

    def test_a_missing_folder_this_user_cannot_make_is_refused_with_the_owners_line(self):
        c = self.make()
        c.new_data, c.new_root = "/zz-no-such-data", "/zz-no-such-work"
        self.assertEqual(c.unmakeable(), ["/zz-no-such-data", "/zz-no-such-work"])
        self.refused("-m 700 /zz-no-such-data /zz-no-such-work", c)

    def test_folders_below_this_users_folder_or_already_there_need_no_owner_line(self):
        c = self.make()
        self.assertEqual(c.unmakeable(), [])
        c.new_data, c.new_root = "/", os.path.join(self.tmp, "a", "b")
        self.assertEqual(c.unmakeable(), [])

    def test_a_new_root_inside_the_old_one_is_refused(self):
        c = self.make()
        c.new_root = os.path.join(self.ws, "new")
        self.refused("contain one another", c)

    def test_the_old_root_inside_the_new_one_is_refused(self):
        c = self.make()
        c.new_root = self.tmp
        self.refused("contain one another", c)

    def test_a_data_folder_inside_the_old_root_or_the_old_data_is_refused(self):
        c = self.make()
        c.new_data = os.path.join(self.ws, "data")
        self.refused("old working folder", c)
        c = self.make()
        c.new_data = os.path.join(self.old_data, "new")
        self.refused("old data folder", c)
        c = self.make()
        c.new_root = self.old_data                       # a new folder holding or being the old data folder
        self.refused("old data folder", c)

    def test_the_run_folder_must_be_inside_the_old_data_folder(self):
        c = self.make()
        c.rundir = os.path.join(self.tmp, "elsewhere")
        self.refused("run folder", c)
        c = self.make()
        c.rundir = self.old_data
        self.refused("run folder", c)

    def test_folders_inside_one_another_are_refused(self):
        c = self.make()
        c.new_data = os.path.join(self.new_root, "data")
        self.refused("contain one another", c)

    def test_a_relative_path_is_refused(self):
        c = self.make()
        c.new_root = "rel/root"
        self.refused("not an absolute path", c)

    def test_a_non_empty_root_or_data_folder_is_refused_but_the_bridge_copy_is_fine(self):
        os.makedirs(os.path.join(self.new_data, "bridge"))
        self.assertTrue(self.make().preflight(), self.text())
        os.makedirs(self.new_root)
        open(os.path.join(self.new_root, "x"), "w").close()
        self.refused("is not empty")

    def test_a_data_folder_with_a_database_is_refused(self):
        os.makedirs(self.new_data)
        open(os.path.join(self.new_data, "afclaude.db"), "w").close()
        self.refused("is not empty")

    def test_disk(self):
        self.free = 1024 ** 3
        self.refused("GB free")

    def test_the_move_file_needs_room_in_the_run_folder_too(self):
        outer = self

        class C(Cutover):
            pass
        c = self.make()
        c.disk_free = lambda path: 50 * 1024 ** 3 if "olddata" not in path else 1024 ** 3
        self.refused("for the move file in the run folder", c)

    def test_no_quickview_env_is_a_refusal_not_a_failure_after_the_fence(self):
        os.unlink(os.path.join(self.old, "quickview", ".env"))
        self.refused("no quickview/.env")

    def test_a_session_that_is_the_starting_task_manager_under_another_id_is_named(self):
        self.live = [{"session_id": "tm-other-id", "kind": "task-manager", "tmux": "t0"}]
        c = self.make()
        self.refused("still running", c)
        self.assertIn("tm-other-id", " ".join(c.problems))
        self.assertIn("--task-manager", " ".join(c.problems))

    def test_the_system_disk_is_refused(self):
        self.system_disk = True
        self.refused("system disk")

    def test_the_session_window_guard(self):
        self.guard = False
        self.refused("session-window start guard")

    def test_the_host_kit(self):
        self.kit = False
        self.refused("host kit")

    def test_the_installed_kit_14_is_enough_and_an_older_one_is_not(self):
        real, files = deploy.check_host_kit, {"host_exec.py": "a"}
        mine = {"kit_version": host.HOST_KIT_VERSION, "files": host.kit_source_hashes()}
        for info, said in (({"kit_version": "13", "files": files}, None), (mine, "the installed kit is the one this code needs"),
                           ({"kit_version": "14", "files": host.OLD_KITS["14"]}, "note: the installed host kit 14 is older")):
            self.lines.clear()
            c = self.make()
            with mock.patch.dict(host.OLD_KITS, {"13": files}), mock.patch.object(deploy, "kit_mode", return_value=True), \
                    mock.patch.object(deploy, "check_host_kit", lambda lay, **kw: real(lay, lambda: info, **kw)), \
                    mock.patch.object(c, "kit_ok", lambda: Cutover.kit_ok(c)):
                c.check_host_json()
            line = next(ln for ln in self.lines if "host kit" in ln)
            self.assertIn("[ok]" if said else "[FAIL]", line)
            self.assertIn(said or "deploy refused", line)

    def test_host_json_must_list_every_new_folder_and_the_old_data(self):
        for key, val in (("roots", [self.ws]), ("data_dirs", []), ("config_dirs", {}), ("data", "/elsewhere"),
                         ("claude_config_shared", {"open": False, "why": "claude_config_mode shared ended"}), ("repos", [])):
            self.host_json = {"roots": [self.ws, self.new_root], "data": self.old_data, "data_dirs": [self.new_data],
                              "config_dirs": {"afc": self.config_dir}, "claude_config_mode": "shared", **shared_open(),
                              "repos": [os.path.join(self.new_root, "AFClaude")]}
            self.host_json[key] = val
            self.refused("host.json")
            self.problems_reset = True

    def test_the_preflight_names_why_the_default_folder_is_closed(self):
        """D-416: the kit judges the end date; its reason is shown, and a date the move could run into is refused too."""
        base = dict(self.host_json)
        for conf, why in (({**base, "claude_config_shared": {"open": False, "why": "claude_config_mode shared ended at X"}}, "shared ended at X"),
                          ({k: v for k, v in base.items() if k != "claude_config_shared"}, "does not say"),
                          ({**base, **shared_open(0.9)}, "for long enough")):
            self.host_json = conf
            c = self.make()
            self.refused("host.json", c)
            text = " ".join(c.problems)
            self.assertIn(why, text)
            self.assertIn("--claude-config-mode shared", text)              # with the line that sets a new date

    def test_the_default_host_conf_asks_the_kit_the_read_only_way(self):
        c = self.make()
        c.preflight()
        kits = [(a, kw) for a, kw in self.run.calls if len(a) == 1 and a[0].endswith("host_exec.py")]
        self.assertTrue(kits)
        self.assertEqual(kits[0][1]["env"]["SSH_ORIGINAL_COMMAND"], "host-config get")

    def test_a_stubbed_interface_not_merged_yet_is_named(self):
        self.interfaces = ["`afclaude setup --answers`: not available yet (X3b)"]
        self.refused("X3b")

    def test_missing_interfaces_runs_the_real_commands_help(self):
        self.interfaces = None
        good = {"setup --help": "usage: --answers F --stop-before X --json", "validate --help": "usage: --part a --json --restore-record P",
                "start-insert add --help": "--session S --text T"}
        self.help_text = dict(good)

        def probe(mode="cutover"):
            c = self.make(mode=mode)
            c.missing_interfaces = Cutover.missing_interfaces.__get__(c)
            return c.missing_interfaces()
        self.assertEqual(probe(), [])
        calls = [a for a, _ in self.run.calls if a[-1:] == ["--help"]]
        self.assertTrue(all(os.path.join(self.old, os.path.basename(a[1])) == a[1] for a in calls))
        # a help text that merely mentions the word is not the command: X6 needs rc 0 AND its options
        self.help_text = dict(good, **{"validate --help": "usage: afclaude host [validate]"})
        self.assertIn("X6", " ".join(probe()))
        del self.help_text["validate --help"]                               # the route does not exist (rc != 0)
        self.assertIn("X6", " ".join(probe()))
        self.help_text = dict(good, **{"setup --help": "usage: --answers F"})
        self.assertIn("X3b", " ".join(probe()))
        self.help_text = dict(good)
        self.assertIn("E6 prerequisite", " ".join(probe("rehearse")))        # create --with-claude without a fence
        # M3: every option the rehearsal's create call uses is probed, not only the first two
        self.help_text["create --help"] = "--with-claude --password-file F"
        self.assertIn("--no-credentials", " ".join(probe("rehearse")))
        self.help_text["create --help"] = "--with-claude --no-credentials --password-file F --accept-selection D --confirmed-selection F"
        self.assertIn("--resume-turn", " ".join(probe("rehearse")))          # X6 part b's one-turn resume (E6)
        self.help_text["validate --help"] += " --resume-turn"
        self.assertIn("--accept-rehearsal", " ".join(probe("rehearse")))      # setup restores the marked rehearsal file
        self.help_text["setup --help"] += " --accept-rehearsal"
        self.assertEqual(probe("rehearse"), [])
        # M2: the start insert's reader is looked up by importing keepalive, not read from a help text
        self.reader_ok = False
        self.assertIn("start_insert_for", " ".join(probe()))
        self.assertIn("the start-insert step", " ".join(probe()))
        c = self.make()
        self.assertTrue(is_read_only([sys.executable, "-I", "-c", cutover_5e.reader_code(self.old)]))
        self.assertFalse(is_read_only([sys.executable, "-I", "-c", "import os; os.system('x')"]))
        self.assertFalse(is_read_only([sys.executable, "-I", "-c", cutover_5e.reader_code("/x").replace("import keepalive", "import os; import keepalive")]))
        self.assertFalse(is_read_only([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, '/x'); import os; os.system('y')" + cutover_5e.READER_TAIL]))
        self.assertFalse(is_read_only([sys.executable, "-c", cutover_5e.reader_code(self.old)]))               # without -I the current folder could stand in
        self.assertFalse(is_read_only(["python3", "/r/tasks.py", "start-insert", "add", "--", "--help"]))     # review: `-- --help` is not a help probe

    def test_the_running_image_must_be_head_and_pushed(self):
        self.run.code_version = "bbbbbbb"
        self.refused("code version")

    def test_an_unpushed_head_is_refused(self):
        self.run.upstream = "c" * 40
        self.refused("pushed")

    def test_a_detached_head_is_refused(self):
        self.run.git["branch"] = "HEAD"
        self.refused("detached HEAD")

    def test_uncommitted_changes_are_refused(self):
        self.run.git["status"] = " M a.py\n"
        self.refused("uncommitted")

    def test_an_unmerged_unpushed_branch_is_refused(self):
        self.run.git["for-each-ref"] = "feature\n"
        self.refused("neither merged nor pushed")
        self.run.git["for-each-ref"] = "feature origin/feature [ahead 2]\n"
        self.refused("neither merged nor pushed")

    def test_an_unmerged_but_pushed_branch_is_fine(self):
        self.run.git["for-each-ref"] = "feature origin/feature \n"
        self.assertTrue(self.make().preflight(), self.text())

    def test_a_dirty_worktree_is_refused(self):
        self.run.git["worktree"] = f"{self.old}  {VER} [main]\n/wt/x  {VER} [x]\n"
        self.run.git["status"] = " M a.py\n"
        self.refused("uncommitted")

    def test_colliding_slugs_are_refused(self):
        self.projects = [{"name": "A", "path": self.old}, {"name": "B", "path": os.path.join(self.tmp, "x", "AFClaude")}]
        self.refused("collide")

    def test_this_checkout_must_be_a_registered_project(self):
        c = self.make(old_checkout=os.path.join(self.tmp, "nowhere"))
        self.refused("AFClaude's own project", c)

    def test_a_worker_hold_is_refused(self):
        self.holds = ["agent-1"]
        self.refused("worker hold")

    def test_another_live_session_is_refused_but_the_starting_task_manager_is_fine(self):
        self.live = [{"session_id": "tm-1", "kind": "task-manager", "tmux": "t1"}]
        self.assertTrue(self.make().preflight(), self.text())
        self.live.append({"session_id": "rv", "kind": "review", "tmux": "t2"})
        self.refused("still running")

    def test_the_starting_task_manager_must_be_known(self):
        c = self.make()
        c.task_manager = None
        self.refused("task-manager", c)

    def test_the_credentials_verdict_and_the_selection_must_be_recorded(self):
        os.unlink(os.path.join(self.rundir, "answers.json"))
        c = self.make()
        self.assertFalse(c.preflight())
        self.assertIn("credentials", " ".join(c.problems))
        self.assertIn("selection", " ".join(c.problems))

    def test_a_selection_file_must_be_the_one_the_owner_confirmed(self):
        sel = os.path.join(self.tmp, "sel.json")
        shapeless = {"digest": "0123456789abcdef", "credentials": True}
        for body, why in ((self.summary("ffffffffffffffff"), "is not the confirmed"), (self.summary(credentials=False), "credentials choice"),
                          (shapeless, "is not a selection summary"), ([1], "is not a selection summary")):
            with open(sel, "w") as fh:
                json.dump(body, fh)
            self.write_answers(selection_digest="0123456789abcdef", selection_file=sel)
            self.refused(why)
        self.write_answers(selection_digest="0123456789abcdef", selection_file=os.path.join(self.tmp, "nope.json"))
        self.refused("is not a selection summary")
        with open(sel, "w") as fh:
            json.dump(self.summary(), fh)
        self.write_answers(selection_digest="0123456789abcdef", selection_file=sel)
        self.assertTrue(self.make().preflight(), self.text())
        self.write_answers(selection_digest=None, selection_file=sel)       # a file without the confirmed digest proves nothing
        self.refused("digest is not recorded")

    def test_a_rehearsal_refuses_a_selection_file_the_cutover_would_refuse(self):
        sel = os.path.join(self.tmp, "sel.json")
        with open(sel, "w") as fh:
            json.dump(self.summary(credentials=False), fh)
        self.write_answers(selection_digest="0123456789abcdef", selection_file=sel)       # the verdict is carry
        self.refused("credentials choice", self.make(mode="rehearse"))

    def test_the_rehearsals_move_file_call_is_one_backup_py_accepts(self):
        """The real parser, no stub: every option the preflight probes for is in `create --help`, and the driver's own call parses."""
        probe = cutover_5e.REHEARSAL_PROBES[0]
        out = subprocess.run([sys.executable, os.path.join(cutover_5e.HERE, probe[1]), *probe[2]], capture_output=True, text=True).stdout
        self.assertEqual([o for o in probe[3] if o not in out], [])
        sel = os.path.join(self.tmp, "sel.json")
        with open(sel, "w") as fh:
            json.dump(self.summary(), fh)
        for extra in ({"selection_file": sel}, {"selection_file": None}):
            c = self.make(mode="rehearse")
            c.state["answers"] = {"selection_digest": "0123456789abcdef", **extra}
            with mock.patch.object(move, "rehearsal_file", return_value={}) as made, mock.patch.object(move, "confirmed_file", return_value={}), \
                    mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(backup.main(c.move_argv()[1:]), 0)
            opts, with_archive = made.call_args[0][2], made.call_args[0][4]
            self.assertEqual((opts.credentials, with_archive, opts.confirmed is None), (False, True, not extra["selection_file"]))

    def test_only_the_rehearsals_setup_accepts_a_rehearsals_file(self):
        self.assertEqual(self.make(mode="rehearse").setup_argv()[-1], "--accept-rehearsal")
        self.assertNotIn("--accept-rehearsal", self.make().setup_argv())
        probe = cutover_5e.REHEARSAL_PROBES[-1]
        out = subprocess.run([sys.executable, os.path.join(cutover_5e.HERE, probe[1]), *probe[2]], capture_output=True, text=True).stdout
        self.assertEqual([o for o in probe[3] if o not in out], [])

    def test_the_two_folders_must_be_chosen_and_recorded_not_defaulted(self):
        self.write_answers(new_data=None, new_root=None)
        c = self.make()
        self.assertFalse(c.preflight())
        t = " ".join(c.problems)
        self.assertIn("data folder: the new data folder is not recorded (D-187", t)
        self.assertIn("plan --save --new-root " + self.new_root, t)
        self.write_answers(new_root=os.path.join(self.tmp, "Elsewhere"))
        self.refused("is not the folder this run was given")

    def test_quickview_env_must_name_the_data_folder(self):
        with open(os.path.join(self.old, "quickview", ".env"), "w") as fh:
            fh.write("OTHER=1\n")
        self.refused("quickview/.env")
        with open(os.path.join(self.old, "quickview", ".env"), "w") as fh:
            fh.write("AFCLAUDE_DATA=/somewhere/else\n")
        self.refused("quickview/.env")

    def test_another_projects_unpushed_head_is_refused_before_the_fence(self):
        self.run.upstream_by = {self.other: "c" * 40}
        self.refused("not the upstream's commit")

    def test_a_branch_with_a_gone_upstream_is_unpushed(self):
        self.run.git["for-each-ref"] = "feature origin/feature [gone]\n"
        self.refused("neither merged nor pushed")

    def test_the_dress_rehearsal_must_have_passed_twice_on_this_commit(self):
        os.unlink(os.path.join(self.rundir, "rehearsal.json"))
        self.refused("dress rehearsal")
        self.write_rehearsal(streak=1)
        self.refused("dress rehearsal")
        self.write_rehearsal(commit="bbbbbbb")
        self.refused("dress rehearsal")

    def test_a_rehearsal_needs_answers_but_neither_sessions_nor_a_rehearsal_record(self):
        os.unlink(os.path.join(self.rundir, "rehearsal.json"))
        self.live = [{"session_id": "x", "kind": "review", "tmux": "t"}]
        self.assertTrue(self.make(mode="rehearse").preflight(), self.text())
        os.unlink(os.path.join(self.rundir, "answers.json"))
        c = self.make(mode="rehearse")
        self.refused("selection", c)
        self.assertNotIn("credentials", " ".join(c.problems))               # a rehearsal never carries a login: X0's verdict is not needed


class ApplyTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def reset_world(self):
        FailureTest.reset_world(self)

    def apply(self, **kw):
        c = self.make(apply=True, **kw)
        rc = c.go(foreground=True)
        return c, rc

    def test_the_happy_path_in_order(self):
        c, rc = self.apply()
        self.assertEqual(rc, 0, self.text())
        order = ["tasks.py automation pause", "backup.py create", "backup.py verify", "docker stop", "git clone --branch main ssh://remote/proj.git",
                 "afclaude.py setup --answers", "afclaude.py validate --part a", "tools/deploy.py", "afclaude.py validate --part b",
                 "tasks.py start-insert add"]
        cmds = self.run.commands()
        idx = []
        for n in order:
            hits = [i for i, x in enumerate(cmds) if n in x]
            if not hits and n == "docker stop":
                hits = [self.run.index("docker ps")]       # remove_container finds no container in the stub
            self.assertTrue(hits, n)
            idx.append(hits[0])
        self.assertEqual(idx, sorted(idx))
        st = self.state()
        self.assertTrue(st["finished"])
        for ph in cutover_5e.PHASES:
            self.assertEqual(st["phases"][ph]["status"], "done", ph)
        self.assertTrue(st["fenced"])
        self.assertIn(f"--data {self.new_data} --drop-data {self.old_data} --drop-repo {self.old} --claude-config-mode separate", self.text())

    def test_every_phase_runs_through_the_one_runner_with_the_right_sides(self):
        self.apply()
        move = [c for c in self.run.commands() if "backup.py create" in c][0]
        self.assertIn(os.path.join(self.old, "docker", "compose.services.yml"), move)
        self.assertIn("--move", move)
        self.assertIn("--destination " + self.new_data, move)
        self.assertIn("--undo-history take", move)
        self.assertIn("--with-claude", move)
        self.assertIn("--password-file /cutover/move.pw", move)
        self.assertIn("--accept-selection abc", move)
        self.assertNotIn("--no-credentials", move)
        setup = [c for c in self.run.commands() if "afclaude.py setup" in c][0]
        self.assertIn(os.path.join(self.new_root, "AFClaude", "docker", "compose.services.yml"), setup)
        self.assertIn("--stop-before services --json", setup)
        self.assertNotIn("--accept-rehearsal", setup)           # the real run refuses a rehearsal's file
        self.assertFalse([c for c in self.run.commands() if "backup.py restore" in c])         # setup alone restores
        env = [kw["env"] for a, kw in self.run.calls if "afclaude.py" in a and "setup" in a][0]
        self.assertEqual(env["AFCLAUDE_DATA"], self.new_data)
        self.assertEqual(env["AFCLAUDE_READERS"], "bridge")
        with open(os.path.join(self.rundir, "setup-answers.json")) as fh:
            ans = json.load(fh)
        self.assertEqual(ans["version"], 1)
        self.assertEqual(ans["restore"]["undo_history"], "take")
        self.assertEqual(ans["working_root"], self.new_root)
        self.assertNotIn("time_zone", ans)                      # as carried: the key is left out, never a placeholder string
        self.assertNotIn("carried", json.dumps(ans))

    def test_the_real_run_never_takes_the_resume_turn_and_hands_validate_the_restore_record(self):
        self.apply()
        cmds = self.run.commands()
        self.assertFalse([x for x in cmds if "--resume-turn" in x])
        self.assertTrue(all("--restore-record /cutover/restore-record.json" in x for x in cmds if "afclaude.py validate" in x))
        with open(os.path.join(self.rundir, "restore-record.json")) as fh:
            self.assertEqual(json.load(fh), {"mapped": 3, "install_epoch": 3})

    def test_no_credentials_and_a_selection_file_reach_the_move(self):
        sel = os.path.join(self.tmp, "sel.json")
        with open(sel, "w") as fh:
            json.dump(self.summary(credentials=False), fh)
        self.write_answers(credentials="none", selection_digest="0123456789abcdef", selection_file=sel)
        self.apply()
        move = [c for c in self.run.commands() if "backup.py create" in c][0]
        self.assertIn("--no-credentials", move)
        self.assertIn("--confirmed-selection /cutover/sel.json", move)
        self.assertTrue(os.path.isfile(os.path.join(self.rundir, "sel.json")))

    def test_both_env_files_get_the_new_data_folder(self):
        self.apply()
        co = os.path.join(self.new_root, "AFClaude")
        with open(os.path.join(co, "docker", ".env")) as fh:
            d = fh.read()
        with open(os.path.join(co, "quickview", ".env")) as fh:
            q = fh.read()
        self.assertIn(f"AFCLAUDE_DATA={self.new_data}", d)
        self.assertIn(f"AFCLAUDE_HOST_REPO={co}", d)
        self.assertIn("AFCLAUDE_READERS=bridge", d)
        self.assertIn("HOST_HOME=/home/x", d)
        self.assertIn(f"AFCLAUDE_DATA={self.new_data}", q)
        self.assertIn("OTHER=1", q)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(co, "docker", ".env")).st_mode), 0o600)
        with open(self.env_file) as fh:
            self.assertEqual(fh.read(), OLD_ENV)                      # the old side is never touched

    def test_the_bootstrap_clones_sets_the_hooks_path_and_makes_the_venv(self):
        self.apply()
        t = "\n".join(self.run.commands())
        self.assertIn(f"git clone --branch main ssh://remote/proj.git {os.path.join(self.new_root, 'Other')}", t)
        self.assertIn(f"git -C {os.path.join(self.new_root, 'AFClaude')} config core.hooksPath .githooks", t)
        # made with the image's Python, not the driver's own interpreter (the server's `python3` is older)
        self.assertIn(f"{shutil.which('python3.12')} -I -m venv " + os.path.join(self.new_root, "AFClaude", ".venv"), t)
        co = os.path.join(self.new_root, "AFClaude")
        self.assertIn(f"{co}/.venv/bin/python {co}/tools/sync_venv.py", t)

    def test_a_clone_at_another_commit_fails(self):
        orig = self.run.__call__
        n = [0]

        def run(argv, **kw):
            if argv[:1] == ["git"] and argv[1] == "-C" and argv[3:5] == ["rev-parse", "HEAD"] and n[0] > 0 and self.new_root in argv[2]:
                return Done("f" * 40 + "\n")
            if argv[:2] == ["git", "clone"]:
                n[0] += 1
            return orig(argv, **kw)
        c, rc = self.apply(run=run)
        self.assertEqual(rc, 1)
        self.assertIn("clone of", self.state()["failed"]["reason"])

    def test_a_project_that_changed_after_the_preflight_stops_before_the_fence(self):
        """The starting task-manager may still commit or push: the clone would be at another commit, with the old install already down."""
        pushed = {self.other: "f" * 40 + "\trefs/heads/main\n"}
        for name, change, needle in (
                ("pushed", lambda: self.run.remote_by.update(pushed), "project Other changed since the preflight: its remote is at fffffff"),
                ("no such branch any more", lambda: self.run.remote_by.update({self.other: ""}), "its remote is at nothing"),
                ("edited", lambda: self.run.git.update(status=" M a\n"), "has uncommitted changes since the preflight")):
            with self.subTest(name):
                self.reset_world()
                self.run.remote_by, self.run.git = {}, {}
                c = self.make(apply=True)
                orig = c.do_pause
                c.do_pause = lambda: (orig(), change())[0]                    # after the preflight
                self.assertEqual(c.go(foreground=True), 1)
                self.assertIn(needle, self.state()["phases"]["sessions_end"]["detail"])
                self.assertFalse(self.fenced)
                self.assertFalse(any("create" in x and "--move" in x for x in self.run.commands()))

    def test_the_hosts_afclaude_command_must_reach_the_new_install(self):
        c = self.make(apply=True, environ={"AFCLAUDE_DATA": "/x", "HOME": "/h"})
        self.assertEqual(c.go(foreground=True), 0, self.text())
        env = next(kw["env"] for a, kw in self.run.calls if a == ["afclaude", "status"])
        self.assertEqual([k for k in env if k.startswith("AFCLAUDE_")], [])
        self.assertIn("/.local/bin:", env["PATH"])
        self.assertLess(self.run.index("deploy.py --cutover"), self.run.index("afclaude status"))
        for name, answer in (("another install answers", "restore: into /elsewhere (record of x)\n"),
                             ("the old one answers", "restore: this install was not restored with a Claude part\n")):
            with self.subTest(name):
                self.reset_world()
                self.run.wrapper = answer
                self.assertEqual(self.make(apply=True).go(foreground=True), 1)
                self.assertIn("does not reach the new install", self.state()["phases"]["services_up"]["detail"])
        self.reset_world()
        self.run.timeouts = {"afclaude status"}
        self.assertEqual(self.make(apply=True).go(foreground=True), 1)
        self.assertIn("afclaude command does not work", self.state()["phases"]["services_up"]["detail"])

    def test_a_carried_login_that_does_not_work_names_the_sign_in(self):
        self.run.login_rc = 1
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn(c.login_line(), self.state()["phases"]["login"]["detail"])

    def test_the_password_is_private_never_in_argv_env_log_or_state_and_deleted_after_setup(self):
        seen = {}
        orig = self.run.__call__

        def run(argv, **kw):
            pw = os.path.join(self.rundir, "move.pw")
            if "backup.py" in argv and "create" in argv:
                seen["mode"] = stat.S_IMODE(os.stat(pw).st_mode)
                seen["pw"] = open(pw).read().strip()
            if "afclaude.py" in argv and "setup" in argv:
                seen["still_there_at_setup"] = os.path.exists(pw)
            if "afclaude.py" in argv and "validate" in argv:
                seen["gone_by_validate"] = not os.path.exists(pw)
            return orig(argv, **kw)
        self.apply(run=run)
        self.assertEqual(seen["mode"], 0o600)
        self.assertGreaterEqual(len(seen["pw"]), 40)
        self.assertTrue(seen["still_there_at_setup"])
        self.assertTrue(seen["gone_by_validate"])
        blob = "\n".join(self.run.commands()) + json.dumps([kw.get("env") for _, kw in self.run.calls], default=str) + self.text() \
            + open(os.path.join(self.rundir, "state.json")).read() + open(os.path.join(self.rundir, "cutover.log")).read() \
            + open(os.path.join(self.rundir, "setup-answers.json")).read() + "".join(self.pushes)
        self.assertNotIn(seen["pw"], blob)

    def test_the_log_is_beside_the_state_file(self):
        self.apply()
        self.assertTrue(os.path.getsize(os.path.join(self.rundir, "cutover.log")) > 0)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.rundir, "state.json")).st_mode), 0o600)

    def test_milestones_are_pushed_in_plain_words_and_ready_says_resume(self):
        self.apply()
        self.assertGreaterEqual(len(self.pushes), 3)
        self.assertIn("resume", self.pushes[-1])
        self.assertIn("docker exec -it afclaude-runner afclaude setup", self.pushes[-1])      # the steps after `--stop-before services`
        self.assertTrue(all(len(p) < 600 for p in self.pushes))

    def test_a_push_that_fails_is_noted_not_swallowed_and_does_not_stop_the_move(self):
        c = self.make(apply=True, push=lambda text: "push failed: down")
        self.assertEqual(c.go(foreground=True), 0)
        self.assertTrue(c.notes)
        self.assertIn("push failed", self.text())
        self.assertIn("did NOT get this message", self.text())

    def test_an_answer_that_does_not_say_sent_is_a_failed_push(self):
        """24.12.: "Mobile push not sent (Remote Control inactive)" counted as sent and the owner heard nothing for five hours."""
        for answer in ("Terminal notification sent. Mobile push not sent (Remote Control inactive).", "ok", None):
            with self.subTest(answer):
                c = self.make(apply=True, push=lambda text: answer)
                c.push("sign in")
                self.assertIn("sign in", c.notes[-1])
                self.assertIn("did NOT get this message", c.notes[-1])

    def test_the_steps_for_the_owner_are_on_the_new_dashboard_page(self):
        import actions
        self.write_answers(credentials="none")
        self.on_sleep = lambda: self.sign_in(self.config_dir, "OWNER") if self.slept.count(cutover_5e.LOGIN_POLL) == 2 else None
        posted = []
        c = self.make(apply=True)
        real = c.tell_on_page
        c.tell_on_page = lambda key, title, text: (posted.append((key, title, text)), real(key, title, text))
        self.assertEqual(c.go(foreground=True), 0, self.text())
        self.assertEqual([k.split(":")[0] for k, _t, _x in posted], ["login", "ready"])
        self.assertIn(c.login_line(), posted[0][2])
        self.assertIn(cutover_5e.SETUP_REST, posted[1][2])
        self.assertIn(cutover_5e.RESUME_NEW, posted[1][2])      # the page has no button for it
        self.assertNotRegex(posted[1][2], r"(?i)\btap\b")
        for _k, title, text in posted:
            self.assertEqual(actions.notice_unreadable(title, text.replace(self.config_dir, "/srv/new/.claude-afclaude")), [])
        cmds = self.run.commands()
        self.assertEqual(sum("tasks.py notice post --cutover" in x for x in cmds), 2, cmds)
        self.assertEqual(sum("export_quickview.py" in x for x in cmds), 2)

    def test_a_page_that_can_not_be_written_is_said_and_does_not_stop(self):
        c = self.make(apply=True)
        c.new_db_facts = lambda: None
        c.tell_on_page("login:x", "Sign in", "text")
        self.assertIn("does NOT show", c.notes[-1])

    def test_the_continue_line_is_a_start_insert_per_task_manager_not_a_hand_off(self):
        self.new_facts = {"task_managers": ["sid-1", "sid-2"], "paused": True, "writes": []}
        self.apply()
        inserts = [a for a, _ in self.run.calls if "start-insert" in a and "add" in a]
        self.assertEqual(len(inserts), 2)
        self.assertEqual([a[a.index("--session") + 1] for a in inserts], ["sid-1", "sid-2"])
        text = inserts[0][inserts[0].index("--text") + 1]
        self.assertIn(self.new_root, text)
        self.assertIn("retired", text)
        self.assertIn("fenced", text)
        self.assertIn("do not use any old path", text)
        self.assertIn("cutover-5e", inserts[0][inserts[0].index("--source") + 1])
        self.assertFalse([c for c in self.run.commands() if "handoff" in c])
        self.assertEqual(self.state()["continue_line"], text)

    def test_no_task_manager_in_the_new_database_fails_the_phase(self):
        self.new_facts = {"task_managers": [], "paused": True, "writes": []}
        c, rc = self.apply()
        self.assertEqual(rc, 1)
        f = self.state()["failed"]
        self.assertEqual(f["phase"], "continue_line")
        self.assertIn("nobody to give", f["reason"])

    def test_validation_items_are_stored_and_a_failed_item_fails_the_phase_naming_it(self):
        self.apply()
        self.assertEqual(self.state()["validation"]["a"][0]["item"], 1)
        self.reset_world()
        self.run.validate_out["a"] = json.dumps({"part": "a", "ok": False, "items": [{"item": 3, "name": "claude files", "ok": False, "detail": "x missing"}]})
        c, rc = self.apply()
        self.assertEqual(rc, 1)
        self.assertIn("item 3 claude files: x missing", self.state()["failed"]["reason"])

    def test_the_contracts_exit_1_still_stores_the_items_and_names_the_failed_ones(self):
        """X6 exits 1 on a failed item: the JSON is read first (it used to be lost behind 300 characters of raw output)."""
        self.run.validate_rc = 1
        self.run.validate_out["a"] = json.dumps({"part": "a", "ok": False, "items": [{"item": 1, "name": "ok one", "ok": True, "detail": ""},
                                                                                       {"item": 3, "name": "claude files", "ok": False, "detail": "x missing"}]})
        c, rc = self.apply()
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.state()["validation"]["a"]), 2)
        self.assertIn("item 3 claude files: x missing", self.state()["failed"]["reason"])
        self.assertIn("rc 1", self.state()["failed"]["reason"])
        self.reset_world()
        self.run.validate_rc = 1
        self.run.validate_out["a"] = "Traceback ..."                      # exit 1 with no JSON: the run itself failed
        c, rc = self.apply()
        self.assertEqual(rc, 1)
        self.assertIn("did not answer the JSON of X6's contract (rc 1", self.state()["failed"]["reason"])

    def test_an_alert_that_cannot_be_written_after_the_fence_is_said_and_goes_into_the_new_install(self):
        """Post-fence the old database refuses writes: the alert failing must not hide the failure, the push still goes, and the same alert is
        written into the NEW install's alerts doc once its database exists."""
        self.run.fail = lambda cmd: 1 if "--part a" in cmd else 0
        outer = self

        def bad_alert(subject, body):
            raise RuntimeError("the database is fenced")
        self.new_facts = {"task_managers": ["sid-1"], "paused": True, "writes": []}
        c = self.make(apply=True)
        c.alert = bad_alert
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn("the alert could not be written (RuntimeError: the database is fenced)", self.text())
        self.assertTrue([p for p in self.pushes if "stopped" in p])
        doc = [x for x in self.run.commands() if "tasks.py doc append" in x]
        self.assertEqual(len(doc), 1)
        self.assertIn("--project AFClaude alerts", doc[0])
        env = [kw["env"] for a, kw in self.run.calls if "doc" in a and "append" in a][0]
        self.assertEqual(env["AFCLAUDE_DATA"], self.new_data)                                  # the NEW side's one-off
        self.assertIn("validation part A", doc[0])
        self.assertTrue(outer.state()["failed"])

    def test_setup_output_without_the_install_epoch_is_refused_not_a_reason_to_skip_the_epoch_check(self):
        for rec in (None, {"mapped": 3}, {"install_epoch": "3"}, {"install_epoch": True}):
            self.reset_world()
            self.run.setup_out = json.dumps({"steps": [{"name": "restore", "status": "done"}], "restore_record": rec, "paused": True})
            c, rc = self.apply()
            self.assertEqual(rc, 1, rec)
            self.assertIn("no restore_record.install_epoch", self.state()["failed"]["reason"])
            self.assertTrue(os.path.exists(os.path.join(self.rundir, "move.pw")))

    def test_setup_that_leaves_steps_open_or_the_install_running_fails_and_keeps_the_password(self):
        self.run.setup_out = json.dumps({"steps": [{"name": "restore", "status": "done"}, {"name": "provision", "status": "failed"}], "paused": True})
        c, rc = self.apply()
        self.assertEqual(rc, 1)
        self.assertIn("provision: failed", self.state()["failed"]["reason"])
        self.assertTrue(os.path.exists(os.path.join(self.rundir, "move.pw")))        # not done: a --continue-run still needs it
        self.run.setup_out = "not json"
        self.assertEqual(self.make(apply=True).go(continue_run=True, foreground=True), 1)
        self.assertIn("did not answer the JSON", self.state()["failed"]["reason"])


class LoginTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_signed_in_goes_straight_on(self):
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 0)
        self.assertFalse(any("claude auth login" in p for p in self.pushes))
        self.assertFalse(any("Practice run" in p for p in self.pushes))
        # the ready push names the command that works, never a button (the quickview has none)
        self.assertIn(f"`python3 {os.path.join(self.new_root, 'AFClaude', 'tasks.py')} automation resume`", self.pushes[-1])
        self.assertNotRegex(self.text() + "".join(self.pushes), r"(?i)\btap\b")

    def calls(self):
        return [(a, kw) for a, kw in self.run.calls if a[:2] == ["claude", "-p"]]

    def test_a_login_is_proved_with_one_small_isolated_call_of_that_folder(self):
        c = self.make(apply=True, environ={"ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "k", "PATH": "/bin", "CLAUDE_CONFIG_DIR": self.owner_dir})
        self.assertEqual(c.go(foreground=True), 0, self.text())
        (argv, kw), = self.calls()
        for flag in ("--strict-mcp-config", "--tools=", "--setting-sources=", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertEqual(argv[argv.index("--max-turns") + 1], "1")
        self.assertEqual(kw["env"], {"PATH": "/bin", "CLAUDE_CONFIG_DIR": self.config_dir, "DISABLE_AUTOUPDATER": "1"})
        self.assertFalse(any("auth status" in x for x in self.run.commands()))      # says "logged in" of a dead login

    def test_a_missing_login_pushes_the_line_and_goes_on_by_itself_once_it_works(self):
        self.write_answers(credentials="none")
        self.on_sleep = lambda: self.sign_in(self.config_dir, "OWNER") if self.slept.count(cutover_5e.LOGIN_POLL) == 200 else None
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 0, self.text())
        line = [p for p in self.pushes if "claude auth login" in p]
        self.assertEqual(len(line), 1)
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.config_dir} claude auth login", line[0])
        self.assertIn("not `/login`", line[0])                    # the paused new copy's own alert names /login, which signs in the default folder
        self.assertEqual(len(self.calls()), 1)                                      # hours of waiting cost no model call
        self.assertEqual(self.state()["phases"]["login"]["detail"], "signed in by the owner")

    def test_a_sign_in_claude_refuses_is_said_and_the_next_one_counts(self):
        self.write_answers(credentials="none")
        self.run.login_rc = 1

        def on_sleep():
            n = self.slept.count(cutover_5e.LOGIN_POLL)
            if n in (3, 6):
                self.sign_in(self.config_dir, f"OWNER{n}")
                self.run.login_rc = 1 if n == 3 else 0
        self.on_sleep = on_sleep
        self.assertEqual(self.make(apply=True).go(foreground=True), 0, self.text())
        self.assertEqual(len(self.calls()), 2)
        again = [p for p in self.pushes if "did not accept" in p]
        self.assertEqual(len(again), 1)
        self.assertIn("claude auth login", again[0])

    def test_nobody_signing_in_for_24_hours_fails_with_the_documented_state(self):
        self.write_answers(credentials="none")
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        f = self.state()["failed"]
        self.assertEqual(f["phase"], "login")
        self.assertIn("24 hours", f["reason"])
        self.assertEqual(sum("Reminder" in p for p in self.pushes), 1)
        self.assertEqual(self.calls(), [])
        self.sign_in(self.config_dir, "OWNER")                                      # later than that: the same run goes on from here
        self.assertEqual(self.make(apply=True).go(continue_run=True, foreground=True), 0, self.text())

    def test_carried_credentials_that_do_not_work_are_a_failure_not_a_wait(self):
        self.run.login_rc = 1
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn("carried", self.state()["failed"]["reason"])

    def test_a_call_that_fails_for_another_reason_is_tried_again_and_never_taken_for_signed_out(self):
        orig, answers = self.run.__call__, [Done("", 1, "API Error: 529 overloaded"), None]

        def run(argv, **kw):
            done = orig(argv, **kw)
            return (answers.pop(0) if answers else None) or done if argv[:2] == ["claude", "-p"] else done
        self.assertEqual(self.make(apply=True, run=run).go(foreground=True), 0, self.text())
        answers += [Done("", 1, "API Error: 529 overloaded")] * 3
        FailureTest.reset_world(self)
        orig = self.run.__call__
        self.assertEqual(self.make(apply=True, run=run).go(foreground=True), 1)
        self.assertIn("529 overloaded", self.state()["failed"]["reason"])
        self.assertEqual(self.signed_in(self.config_dir), "CARRIED")

    LIMITED = Done(json.dumps({"type": "result", "is_error": True, "result": "You've hit your session limit \u00b7 resets 3pm"}), 1)

    def limited_run(self):
        orig = self.run.__call__
        return lambda argv, **kw: LoginTest.LIMITED if argv[:2] == ["claude", "-p"] else orig(argv, **kw)

    def test_a_used_up_usage_limit_after_the_owners_sign_in_does_not_stop_the_cut_over(self):
        self.write_answers(credentials="none")
        self.on_sleep = lambda: self.sign_in(self.config_dir, "OWNER") if self.slept.count(cutover_5e.LOGIN_POLL) == 3 else None
        self.assertEqual(self.make(apply=True, run=self.limited_run()).go(foreground=True), 0, self.text())
        self.assertEqual(self.state()["phases"]["login"]["detail"], "signed in by the owner")
        self.assertIn("usage limit is reached", self.text())
        self.assertFalse(any("did not accept" in p for p in self.pushes))

    def test_carrying_a_login_x0_found_unsafe_to_share_is_refused(self):
        self.write_answers(credentials="carry", x0_login_copy="unsafe")
        self.refused("--credentials none")
        self.write_answers(credentials="none", x0_login_copy="unsafe")
        self.assertTrue(self.make().preflight(), self.text())


class FailureTest(Base):
    """Each phase's failure: recorded, alerted, pushed; before the fence the old install is paused with nothing moved, after it the
    old one stays fenced and the new one paused; the next step is named; nothing later runs."""

    def setUp(self):
        super().setUp()
        self.ready()

    def run_failing(self, needle, rc=1):
        self.run.fail = lambda cmd: rc if has_tokens(cmd, needle) else 0
        c = self.make(apply=True)
        return c, c.go(foreground=True)

    def check(self, phase, fenced, later):
        st = self.state()
        self.assertEqual(st["failed"]["phase"], phase)
        self.assertEqual(st["phases"][phase]["status"], "failed")
        self.assertEqual(bool(st.get("fenced")), fenced)
        self.assertEqual(len(self.alerts), 1)
        self.assertIn(phase, self.alerts[0][0])
        self.assertIn("Next", self.alerts[0][1])
        self.assertIn(st["failed"]["next_step"], self.pushes[-1])
        if later:
            self.assertFalse([c for c in self.run.commands() if has_tokens(c, later)], later)
        return st["failed"]

    def test_sessions_that_will_not_end_abort_before_the_fence(self):
        self.live = [{"session_id": "rv", "kind": "review", "tmux": "t9"}]
        c = self.make(apply=True)
        c.check_sessions = lambda: None           # the sessions started waiting after the preflight
        self.assertEqual(c.go(foreground=True), 1)
        f = self.check("sessions_end", False, "backup.py create")
        self.assertIn("still alive after 15 minutes", f["reason"])
        self.assertIn("Nothing was moved", f["state"])
        self.assertIn("paused", f["state"])
        self.assertEqual(self.saved, ["t9"])                          # the save prompt went once
        self.assertNotIn("move_file", self.state()["phases"])

    def test_the_task_manager_itself_must_end_too(self):
        c = self.make(apply=True)
        self.live = [{"session_id": "tm-1", "kind": "task-manager", "tmux": "t1"}]
        self.assertEqual(c.go(foreground=True), 1)
        self.check("sessions_end", False, "backup.py create")
        self.assertFalse(getattr(self, "saved", []))                  # the starter gets no save prompt: it saved before it started the driver

    def test_sessions_that_end_in_time_let_the_move_go_on(self):
        c = self.make(apply=True)
        tm = [{"session_id": "tm-1", "kind": "task-manager", "tmux": "t1"}]
        script = [tm, tm, []]
        c.live_sessions = lambda: script.pop(0) if len(script) > 1 else []
        c.check_sessions = lambda: None
        self.assertEqual(c.go(foreground=True), 0, self.text())
        self.assertEqual(self.slept.count(15), 2)

    def test_a_move_that_fails_before_the_fence_leaves_the_old_install_paused(self):
        c, rc = self.run_failing("backup.py create")
        self.assertEqual(rc, 1)
        f = self.check("move_file", False, "backup.py verify")
        self.assertIn("Nothing was moved", f["state"])
        self.assertIn("resume the old copy", f["next_step"])
        self.assertFalse(os.path.exists(os.path.join(self.rundir, "move.pw")))   # nothing moved: the password has no move file to protect

    def test_a_move_that_fails_with_the_fence_standing_says_so(self):
        orig = self.run.__call__

        def run(argv, **kw):
            if "backup.py" in argv and "create" in argv:
                self.fenced = True
                return Done("", 1, "install.moved failed")
            return orig(argv, **kw)
        c = self.make(apply=True, run=run)
        self.assertEqual(c.go(foreground=True), 1)
        f = self.check("move_file", True, "backup.py verify")
        self.assertIn("may be closed", f["state"])
        self.assertIn("rollback", f["next_step"])

    def test_a_move_that_times_out_is_treated_as_possibly_fenced(self):
        self.fenced = True
        self.run.timeouts = {"backup.py create"}
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        f = self.check("move_file", True, "backup.py verify")
        self.assertIn("did not finish", f["reason"])

    def test_the_move_must_make_exactly_one_file(self):
        orig = self.run.__call__

        def run(argv, **kw):
            r = orig(argv, **kw)
            if "backup.py" in argv and "create" in argv:
                os.unlink(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"))
            return r
        c = self.make(apply=True, run=run)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn("expected one new move file", self.state()["failed"]["reason"])

    def test_phases_after_the_fence_leave_old_fenced_new_paused_and_name_continue_or_rollback(self):
        cases = (("verify", "backup.py verify", "git clone"), ("old_down", "quickview/docker-compose.yml", "git clone"),
                 ("checkout", "git clone", "afclaude.py setup"), ("setup", "afclaude.py setup", "afclaude.py validate"),
                 ("validate_a", "validate --part a", "deploy.py"), ("services_up", "deploy.py", "validate --part b"),
                 ("validate_b", "validate --part b", "start-insert"), ("continue_line", "start-insert add", None))
        for phase, needle, later in cases:
            with self.subTest(phase):
                self.reset_world()
                c, rc = self.run_failing(needle)
                self.assertEqual(rc, 1)
                f = self.check(phase, True, later)
                self.assertIn("fenced", f["state"])
                self.assertIn("paused", f["state"])
                self.assertIn("--continue-run", f["next_step"])
                self.assertIn("rollback", f["next_step"])
                self.assertIn(os.path.join(self.old, "tools", "cutover_5e.py"), f["next_step"])      # the old checkout's absolute path

    def test_a_long_failure_never_cuts_the_next_step_off_the_alert(self):
        """The setup's and the start insert's commands and errors are long: both alerts (the old install's and the new one's) keep the state
        and the whole next step, and name the one-off's shell script by a placeholder."""
        cases = (("setup", "afclaude.py setup", Done(json.dumps({"error": "restore: " + "x" * 580 + " disk full"}), 1)),
                 ("continue_line", "start-insert add", Done("", 1, "y" * 280 + " disk full")))
        for phase, needle, done in cases:
            with self.subTest(phase):
                self.reset_world()
                orig = self.run.__call__

                def run(argv, **kw):
                    r = orig(argv, **kw)
                    return done if "append" not in argv and has_tokens(" ".join(argv), needle) else r
                c = self.make(apply=True, run=run)
                self.assertEqual(c.go(foreground=True), 1)
                f = self.check(phase, True, None)
                self.assertIn("'<known_hosts script>'", f["reason"])
                self.assertNotIn("KH=", f["reason"])
                self.assertIn("KH=", self.text())                        # the log has the whole command
                new = [a[-1].split("\n  ", 1)[1] for a, _ in self.run.calls if "doc" in a and "append" in a]
                self.assertEqual(len(new), 1)
                for text in (self.alerts[0][1], new[0]):
                    self.assertTrue(text.endswith(f". {f['state']} Next: {f['next_step']}"), text)
                    self.assertLessEqual(len(text), cutover_5e.ALERT_CHARS)
                    self.assertIn(" disk full", text)
                    self.assertNotIn("KH=", text)

    def test_the_alert_text_shortens_the_reason_and_never_the_end(self):
        self.assertEqual(cutover_5e.alert_text("short", ". end"), "short. end")
        end = ". The state. Next: " + "n" * 400
        text = cutover_5e.alert_text("what failed " + "c" * 5000 + " the error", end)
        self.assertEqual(len(text), cutover_5e.ALERT_CHARS)
        self.assertTrue(text.startswith("what failed "))
        self.assertIn(" [...] ", text)
        self.assertTrue(text.endswith(" the error" + end))
        long_end = ". " + "n" * cutover_5e.ALERT_CHARS                     # no room at all: the end still is whole
        self.assertEqual(cutover_5e.alert_text("reason", long_end), " [...] " + long_end)

    def test_a_setup_that_times_out_names_the_script_by_the_placeholder_too(self):
        self.run.timeouts = {"afclaude.py setup"}
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        reason = self.state()["failed"]["reason"]
        self.assertIn("did not finish", reason)
        self.assertIn("'<known_hosts script>'", reason)
        self.assertNotIn("KH=", reason)

    def reset_world(self):
        for f in os.listdir(self.rundir):
            p = os.path.join(self.rundir, f)
            shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
        for d in (self.new_root, self.new_data):
            shutil.rmtree(d, True)
        self.fenced = self.paused = False
        self.alerts.clear()
        self.pushes.clear()
        self.timeline.clear()
        self.run = FakeRun(self)
        self.ready()

    def test_every_post_fence_phase_continues_to_the_end_without_redoing_the_move(self):
        for phase, needle in (("verify", "backup.py verify"), ("old_down", "quickview/docker-compose.yml"), ("checkout", "git clone"),
                              ("setup", "afclaude.py setup"), ("validate_a", "validate --part a"), ("services_up", "deploy.py"),
                              ("validate_b", "validate --part b"), ("continue_line", "start-insert add")):
            with self.subTest(phase):
                self.reset_world()
                c, rc = self.run_failing(needle)
                self.assertEqual(rc, 1)
                self.run = FakeRun(self)
                self.alerts.clear()
                c = self.make(apply=True)
                self.assertEqual(c.go(continue_run=True, foreground=True), 0, self.text())
                cmds = self.run.commands()
                self.assertFalse([x for x in cmds if "backup.py create" in x or "tasks.py automation pause" in x])
                self.assertTrue([x for x in cmds if needle in x], needle)
                self.assertTrue(self.state()["finished"])
                self.assertEqual(self.alerts, [])

    def test_a_partial_clone_is_removed_and_made_again_a_good_one_is_kept(self):
        self.reset_world()
        c, rc = self.run_failing("-m venv")                     # checkout fails after both clones were made
        self.assertEqual(rc, 1)
        self.assertEqual(self.state()["failed"]["phase"], "checkout")
        open(os.path.join(self.new_root, "Other", "stray"), "w").close()
        self.run = FakeRun(self)
        orig = self.run.__call__

        def run(argv, **kw):
            if argv[:1] == ["git"] and argv[1] == "-C" and argv[2] == os.path.join(self.new_root, "Other") and argv[3:5] == ["rev-parse", "HEAD"] \
                    and os.path.exists(os.path.join(self.new_root, "Other", "stray")):
                return Done("f" * 40 + "\n")         # not the recorded commit: a partial one (until it is made again)
            return orig(argv, **kw)
        c = self.make(apply=True, run=run)
        self.assertEqual(c.go(continue_run=True, foreground=True), 0, self.text())
        clones = [x for x in self.run.commands() if x.startswith("git clone")]
        self.assertEqual(len(clones), 1)
        self.assertIn(os.path.join(self.new_root, "Other"), clones[0])
        self.assertFalse(os.path.exists(os.path.join(self.new_root, "Other", "stray")))

    def test_a_failed_pause_says_the_old_install_may_not_be_paused(self):
        c, rc = self.run_failing("tasks.py automation pause")
        self.assertEqual(rc, 1)
        f = self.state()["failed"]
        self.assertEqual(f["phase"], "pause")
        self.assertIn("may NOT be paused", f["state"])
        self.assertFalse([x for x in self.run.commands() if "backup.py create" in x])

    def test_the_old_install_is_paused_before_anything_waits_and_stays_paused_when_sessions_do_not_end(self):
        self.live = [{"session_id": "rv", "kind": "review", "tmux": "t9"}]
        c = self.make(apply=True)
        c.check_sessions = lambda: None
        self.assertEqual(c.go(foreground=True), 1)
        self.assertTrue(self.paused)                                       # the state of the install, not a text
        first_wait = [i for i, x in enumerate(self.timeline) if x == "live_sessions"]
        pause_at = [i for i, x in enumerate(self.timeline) if "pause" in x and x != "live_sessions"][0]
        self.assertTrue(all(i > pause_at for i in first_wait[1:]))           # every look during sessions_end came after the pause
        f = self.state()["failed"]
        self.assertIn("paused by the driver", f["state"])

    def test_a_continue_line_failure_is_a_failure(self):
        c, rc = self.run_failing("start-insert add")
        self.assertEqual(rc, 1)
        self.check("continue_line", True, None)

    def test_a_ctrl_c_is_recorded_and_re_raised(self):
        orig = self.run.__call__

        def run(argv, **kw):
            if "afclaude.py" in argv and "setup" in argv:
                raise KeyboardInterrupt
            return orig(argv, **kw)
        c = self.make(apply=True, run=run)
        with self.assertRaises(KeyboardInterrupt):
            c.go(foreground=True)
        self.assertEqual(self.state()["failed"]["phase"], "setup")

    def test_an_exception_out_of_a_parser_is_recorded_not_raised(self):
        self.run.validate_out["a"] = json.dumps(["not", "an", "object"])
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertEqual(self.state()["failed"]["phase"], "validate_a")

    def test_a_timeout_removes_the_named_container_before_it_reports(self):
        self.run.timeouts = {"backup.py create"}
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        cmds = self.run.commands()
        self.assertIn("docker rm -f afclaude-cutover-5e-old-backup-create", cmds)
        self.assertIn("was removed", self.state()["failed"]["reason"])
        self.assertLess(cmds.index("docker rm -f afclaude-cutover-5e-old-backup-create"), len(cmds))

    def test_a_container_that_survives_the_removal_is_named_loudly(self):
        self.run.timeouts = {"backup.py create"}
        self.run.ps_out = "afclaude-cutover-5e-old-backup-create\n"
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn("STILL RUNNING", self.state()["failed"]["reason"])

    def test_a_docker_ps_that_fails_does_not_report_the_container_as_removed(self):
        self.run.timeouts = {"backup.py create"}
        self.run.fail = lambda cmd: 1 if cmd.startswith("docker ps -a") else 0
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn("could NOT be shown gone", self.state()["failed"]["reason"])
        self.assertNotIn("was removed", self.state()["failed"]["reason"])

    def test_a_failed_move_file_names_status_and_rollback_not_a_move_file_nobody_can_use(self):
        self.run.fail = lambda cmd: 1 if "backup.py create" in cmd else 0
        self.fenced = True                                           # the move may have placed the fence before it failed
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        nxt = self.state()["failed"]["next_step"]
        self.assertNotIn("task-manager", nxt)
        self.assertIn("status", nxt)
        self.assertIn("rollback", nxt)
        self.assertIn("start a new run", nxt)

    def test_every_one_off_container_is_named(self):
        self.apply = None
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 0)
        runs = [a for a, _ in self.run.calls if "run" in a and "--rm" in a]
        self.assertTrue(runs)
        for a in runs:
            self.assertIn("--name", a)

    def test_a_failed_rehearsal_is_not_fenced_resets_the_streak_and_leaves_nothing(self):
        self.write_rehearsal(streak=1)
        os.makedirs(os.path.join(self.new_data, "bridge"))
        self.run.fail = lambda cmd: 1 if "afclaude.py setup" in cmd else 0
        c = self.make(apply=True, mode="rehearse")
        self.assertEqual(c.go(foreground=True), 1)
        self.assertFalse(self.state().get("fenced"))
        with open(os.path.join(self.rundir, "rehearsal.json")) as fh:
            self.assertEqual(json.load(fh)["streak"], 0)
        self.assertFalse(os.path.exists(os.path.join(self.rundir, "move.pw")))
        self.assertFalse(os.path.exists(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc")))
        self.assertEqual(os.listdir(self.new_root), [])
        self.assertEqual(os.listdir(self.new_data), ["bridge"])
        self.assertGreaterEqual(len(self.pushes), 2)
        self.assertTrue(all(p.startswith("Practice run") for p in self.pushes), self.pushes)     # never read as the real move


class ContinueRunTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_continue_run_resumes_at_the_first_unfinished_phase(self):
        self.run.fail = lambda cmd: 1 if "afclaude.py setup" in cmd else 0
        self.make(apply=True).go(foreground=True)
        self.run = FakeRun(self)
        self.fenced = True
        self.alerts.clear()
        c = self.make(apply=True)
        self.assertEqual(c.go(continue_run=True, foreground=True), 0, self.text())
        cmds = self.run.commands()
        self.assertFalse([x for x in cmds if "backup.py create" in x or "backup.py verify" in x or "git clone" in x])
        self.assertTrue([x for x in cmds if "afclaude.py setup" in x])
        self.assertTrue(self.state()["finished"])
        self.assertNotIn("failed", self.state())

    def test_continue_run_refuses_other_folders_than_the_run_was_started_with(self):
        """A changed `plan --save` between the failure and the continue would clone and restore elsewhere than the fence's --destination."""
        self.run.fail = lambda cmd: 1 if "afclaude.py setup" in cmd else 0
        self.make(apply=True).go(foreground=True)
        self.run = FakeRun(self)
        self.fenced = True
        other = os.path.join(self.tmp, "Other-data")
        self.write_answers(new_data=other)
        self.new_data = other
        self.host_json["data_dirs"] = [other]
        c = self.make(apply=True)
        self.assertEqual(c.go(continue_run=True, foreground=True), 1)
        self.assertIn("are not the ones this run was started with", self.text())
        self.assertIn("new_data", self.text())
        self.assertEqual(self.run.changing(), [])

    def test_continue_run_needs_a_move_file(self):
        c = self.make(apply=True)
        self.assertEqual(c.go(continue_run=True, foreground=True), 1)
        self.assertIn("--continue-run needs", self.text())

    def test_a_new_run_while_the_old_install_is_fenced_by_an_unfinished_one_is_refused(self):
        self.run.fail = lambda cmd: 1 if "afclaude.py setup" in cmd else 0
        self.make(apply=True).go(foreground=True)
        self.run = FakeRun(self)
        os.unlink(os.path.join(self.rundir, "move.pw")) if os.path.exists(os.path.join(self.rundir, "move.pw")) else None
        self.fenced = True
        shutil.rmtree(self.new_root, True)
        shutil.rmtree(self.new_data, True)
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn("would move twice", self.text())


class DetachedTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_apply_starts_the_driver_in_tmux_on_a_private_socket(self):
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=False), 0, self.text())
        tm = [a for a, _ in self.run.calls if a[:1] == ["tmux"]]
        new = [a for a in tm if "new-session" in a][0]
        self.assertEqual(new[:3], ["tmux", "-S", os.path.join(self.rundir, "tmux.sock")])
        self.assertIn("cutover", new[-1])
        self.assertIn("--foreground", new[-1])
        self.assertIn("--apply", new[-1])
        for a in tm:
            self.assertEqual(a[1], "-S", a)                           # never the default socket
        self.assertFalse([c for c in self.run.commands() if "backup.py" in c])     # the parent does no phase work
        self.assertNotIn("password", new[-1].lower())

    def test_a_second_apply_is_refused_while_a_run_holds_the_lock(self):
        lock = RunLock(os.path.join(self.rundir, "run.lock"))
        lock.acquire()
        self.addCleanup(lock.release)
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=False), 1)
        self.assertIn("already going", self.text())
        self.assertFalse([a for a, _ in self.run.calls if "new-session" in a])
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)                     # the foreground path too
        self.assertIn("already going", self.text())

    def test_a_second_apply_is_refused_while_the_tmux_session_exists(self):
        self.run.tmux_rc = 0
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=False), 1)
        self.assertIn("exists", self.text())
        self.assertFalse([a for a, _ in self.run.calls if "new-session" in a])

    def test_the_lock_is_exclusive_and_released(self):
        a, b = RunLock(os.path.join(self.tmp, "l")), RunLock(os.path.join(self.tmp, "l"))
        a.acquire()
        with self.assertRaises(CutoverError):
            b.acquire()
        self.assertTrue(b.held_elsewhere())
        a.release()
        self.assertFalse(b.held_elsewhere())
        b.acquire()
        b.release()


SESSION_OF_THE_TASK_MANAGER = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "00000000-0000-4000-8000-000000000001",
                               "AFCLAUDE_AGENT_ID": "a0000000000000001", "CLAUDE_GUARD_DISABLE": "1"}


class UsedByTheDriverTest(Base):
    """The rollback looks at a REAL database of the new install: what the driver itself writes there (its deploy's drain, its failure alert) and
    what the runner's doc import takes in from the unchanged clones is not use; a person's or a session's write is."""

    def setUp(self):
        super().setUp()
        self.ready()
        self.new_facts = None                                   # no stub: the driver reads the database
        self.db = os.path.join(self.new_data, deploy.DB_NAME)
        self.run = DeployRun(self)

    def make_new_db(self):
        os.makedirs(self.new_data, exist_ok=True)
        conn = store.connect(self.db, create=True)
        self.addCleanup(conn.close)
        actions.perform(conn, "project.add", {"name": "AFClaude", "path": os.path.join(self.new_root, "AFClaude")}, actor="cli", via="cli")
        time.sleep(0.02)
        store.set_meta(conn, "restored_at", store.now_iso())
        store.set_meta(conn, "install_epoch", 3)
        conn.commit()
        time.sleep(0.02)
        actions.perform(conn, "automation.set", {"paused": True, "reason": "restored"}, actor="cli", via="cli")

    def on_oneoff(self, argv):
        super().on_oneoff(argv)
        if "afclaude.py" in argv and "setup" in argv:
            self.make_new_db()
        if "tasks.py" in argv and ("append" in argv or "notice" in argv):            # the failure alert and notice, by the real tasks.py on the new database
            r = self.tasks(argv[argv.index("tasks.py") + 1:])
            self.assertEqual(r.returncode, 0, r.stderr)

    def tasks(self, args, **env):
        return subprocess.run([sys.executable, os.path.join(HERE, "tasks.py"), *args], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "HOME": self.tmp, "AFCLAUDE_DATA": self.new_data, "AFCLAUDE_DB": self.db, **env})

    def audit(self, action):
        conn = store.connect(self.db)
        try:
            return [r[0] for r in conn.execute("SELECT actor FROM audit_log WHERE action = ? ORDER BY id", (action,))]
        finally:
            conn.close()

    def go_failing_at(self, needle):
        self.run.fail = lambda cmd: 1 if has_tokens(cmd, needle) else 0
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1, self.text())
        self.run.fail = lambda cmd: 0
        self.lines.clear()
        return c

    def test_a_failed_validation_can_be_rolled_back(self):
        self.go_failing_at("validate --part a")
        self.assertEqual(self.audit("doc.append"), ["runner:cutover"])
        self.assertEqual(self.audit("notice.post_once"), ["runner:cutover"])               # the owner's notice is no use of the new install
        self.assertEqual(self.make().rollback(), 0, self.text())

    def test_after_the_services_start_a_rollback_works_and_an_owner_write_stops_it(self):
        self.go_failing_at("validate --part b")
        self.assertEqual(self.audit("runner_state.save"), ["runner:cutover"])              # the deploy's drain, the real deploy.main
        self.assertEqual(self.audit("doc.append"), ["runner:cutover"])
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        actions.perform(conn, "doc.sync", {"project": "AFClaude", "name": "progress", "text": "- from the clone\n"},
                        actor="runner:import", via="runner")
        looks = self.make()
        looks.derive()
        looks.state = looks.load_state()
        self.assertEqual(looks.resumed_reason(), "", self.text())
        actions.perform(conn, "task.add", {"title": "the owner's", "project": "AFClaude"}, actor="cli", via="cli")
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("writes since the restore: task.add", self.text())

    def test_a_rollback_after_the_services_start_takes_the_new_side_down_and_opens_the_old_one(self):
        """services_up (the real deploy.main, docker stubbed) and then the whole rollback, in that order of commands."""
        self.go_failing_at("validate --part b")
        started = len(self.run.calls)
        driver = self.make()
        self.assertEqual(driver.rollback(), 0, self.text())
        lines = [" ".join(argv) for argv, _kw in self.run.calls[started:]]
        at = [next(n for n, ln in enumerate(lines) if all(w in ln.split() for w in words.split()))
              for words in ("name=^afclaude-runner$", "down", "backup.py unfence --new-server-not-running", "up -d")]
        self.assertEqual(at, sorted(at), lines)      # the new containers are looked for and removed, then the fence ends, then the old ones start
        self.assertTrue(driver.state["rolled_back"])

    def owner_writes_while_asked(self, prompt):
        """The `type yes` question, with a task the owner adds in the new install while it waits."""
        conn = store.connect(self.db)
        try:
            actions.perform(conn, "task.add", {"title": "the owner's", "project": "AFClaude"}, actor="cli", via="cli")
        finally:
            conn.close()
        return "yes"

    def rollback_with_use_after_the_question(self):
        self.go_failing_at("validate --part b")
        started = len(self.run.calls)
        driver = self.make()
        driver.ask = self.owner_writes_while_asked
        self.assertEqual(driver.rollback(), 1, self.text())
        return driver, [" ".join(argv) for argv, _kw in self.run.calls[started:]]

    def test_use_that_arrives_while_the_rollback_asks_keeps_the_old_copy_closed(self):
        driver, lines = self.rollback_with_use_after_the_question()
        self.assertFalse([ln for ln in lines if "backup.py unfence" in ln], lines)
        removed = next(n for n, ln in enumerate(lines) if "name=^afclaude-runner$" in ln)
        self.assertTrue([ln for ln in lines[removed:] if ln.endswith("tools/deploy.py --cutover")], lines)     # the new side is put back
        self.assertIn("task.add", self.state()["resumed"])
        self.assertNotIn("rolled_back", self.state())
        self.assertEqual(self.alerts[-1][0], "5e rollback refused")
        self.assertIn("Do not unfence", self.alerts[-1][1])
        self.assertIn("started again", self.alerts[-1][1])

    def make_new_db_with_a_task_manager(self):
        """A continued run writes the start insert: the new install needs somebody to get it."""
        self.make_new_db_plain()
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE projects SET manager_session = '00000000-0000-4000-8000-000000000009'")
        conn.commit()
        conn.close()

    make_new_db_plain = make_new_db

    def lines_since(self, started):
        return [" ".join(argv) for argv, _kw in self.run.calls[started:]]

    def refused_with_a_restart_that_fails(self, stage, fails):
        """A run (failed at `stage`, or finished when None), use that arrives while the rollback asks, and a restart that fails at `fails`;
        then --continue-run."""
        self.make_new_db = self.make_new_db_with_a_task_manager
        if stage:
            self.go_failing_at(stage)
        else:
            self.assertEqual(self.make(apply=True).go(foreground=True), 0, self.text())
            self.assertTrue(self.state()["finished"])
        self.run.fail = lambda cmd: int(fails(cmd))
        driver = self.make()
        driver.ask = self.owner_writes_while_asked
        self.assertEqual(driver.rollback(), 1, self.text())
        phases = self.state()["phases"]
        self.assertEqual([phases[n]["status"] for n in ("services_up", "validate_b") if n in phases].count("done"), 0, phases)
        self.assertFalse(self.state()["finished"])
        alert = self.alerts[-1][1]
        self.assertIn("did NOT finish", alert)
        self.assertIn("cutover --apply --continue-run", alert)
        self.assertNotIn("start them with", alert)                       # deploy.py by hand would start no quickview
        self.assertFalse([1 for argv, _kw in self.run.calls if "unfence" in argv])
        # still failing: the continued run fails too and does not say finished
        self.assertEqual(self.make(apply=True).go(foreground=True, continue_run=True), 1, self.text())
        self.assertFalse(self.state()["finished"])
        self.run.fail = lambda cmd: 0
        started = len(self.run.calls)
        self.assertEqual(self.make(apply=True).go(foreground=True, continue_run=True), 0, self.text())
        lines = self.lines_since(started)
        self.assertTrue([ln for ln in lines if ln.endswith("tools/deploy.py --cutover")], lines)
        self.assertTrue([ln for ln in lines if STAGES["quickview"](ln)], lines)
        self.assertTrue([ln for ln in lines if "validate --part b" in ln], lines)
        self.assertTrue(self.state()["finished"])
        return alert

    def test_a_failed_restart_after_a_failed_validation_is_done_again_by_continue_run(self):
        self.refused_with_a_restart_that_fails("validate --part b", STAGES["deploy"])

    def test_a_failed_restart_after_a_failed_start_insert_is_done_again_by_continue_run(self):
        self.refused_with_a_restart_that_fails("start-insert add", STAGES["deploy"])

    def test_a_quickview_that_will_not_start_again_is_named_and_started_by_continue_run(self):
        alert = self.refused_with_a_restart_that_fails("start-insert add", STAGES["quickview"])
        self.assertIn("quickview", alert)

    def test_a_finished_run_whose_restart_fails_is_no_longer_finished(self):
        self.refused_with_a_restart_that_fails(None, STAGES["deploy"])

    def test_a_restart_that_works_leaves_the_state_as_it_was(self):
        self.go_failing_at("validate --part b")
        before = self.state()["phases"]
        driver = self.make()
        driver.ask = self.owner_writes_while_asked
        self.assertEqual(driver.rollback(), 1, self.text())
        self.assertEqual(self.state()["phases"], before)

    def test_services_removed_by_a_rollback_that_then_failed_are_started_by_continue_run(self):
        self.make_new_db = self.make_new_db_with_a_task_manager
        self.go_failing_at("start-insert add")
        self.run.fail = lambda cmd: int("quickview" in cmd and cmd.endswith(" down"))
        self.assertEqual(self.make().rollback(), 1, self.text())
        self.run.fail = lambda cmd: 0
        started = len(self.run.calls)
        self.assertEqual(self.make(apply=True).go(foreground=True, continue_run=True), 0, self.text())
        self.assertTrue([ln for ln in self.lines_since(started) if ln.endswith("tools/deploy.py --cutover")])

    def test_continue_run_never_starts_the_new_side_once_the_old_fence_is_gone(self):
        self.go_failing_at("validate --part b")
        self.fenced = False
        started = len(self.run.calls)
        self.assertEqual(self.make(apply=True).go(foreground=True, continue_run=True), 1, self.text())
        self.assertIn("not fenced any more", self.text())
        self.assertFalse([ln for ln in self.lines_since(started) if "deploy.py" in ln])

    def test_a_rollback_that_fails_before_the_fence_ends_never_says_to_unfence(self):
        self.go_failing_at("validate --part b")
        self.run.fail = lambda cmd: 1 if "quickview" in cmd and cmd.endswith(" down") else 0
        self.alerts.clear()
        self.assertEqual(self.make().rollback(), 1, self.text())
        self.assertIn("Do not unfence", self.alerts[-1][1])
        self.assertIn("again", self.alerts[-1][1])
        self.assertNotIn("new services down, `backup.py unfence", self.alerts[-1][1])

    def test_a_rollback_is_refused_from_a_claude_session(self):
        for var in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_GUARD_DISABLE"):
            self.assertFalse(Cutover(self.run, apply=False, environ={var: "1"}).is_human_owner(), var)
        self.assertTrue(Cutover(self.run, apply=False, environ={"PATH": "/usr/bin"}).is_human_owner())

    def test_the_tmux_start_hands_neither_the_server_nor_the_driver_the_session(self):
        c = self.make(apply=True, environ=dict(SESSION_OF_THE_TASK_MANAGER, PATH="/usr/bin"))
        self.assertEqual(c.go(foreground=False), 0, self.text())
        argv, kw = next((a, kw) for a, kw in self.run.calls if "new-session" in a)
        for var in SESSION_OF_THE_TASK_MANAGER:
            self.assertNotIn(var, kw["env"])
            self.assertIn(f"-u {var} ", argv[-1])
        self.assertTrue(argv[-1].startswith("env -u "), argv[-1])
        self.assertEqual(kw["env"]["PATH"], "/usr/bin")

    @unittest.skipUnless(shutil.which("tmux"), "needs tmux")
    def test_the_driver_does_not_ask_its_own_private_tmux_server_for_the_sessions(self):
        """24.12.: the driver's $TMUX pointed at its private server, so the live task-manager counted as gone. A real server: what the
        driver's command starts must not see its $TMUX."""
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=False), 0, self.text())
        start = next(a for a, _ in self.run.calls if "new-session" in a)[-1]
        prefix = shlex.split(start)[:shlex.split(start).index(sys.executable)]
        d = tempfile.mkdtemp(prefix="afc-tm-", dir="/tmp")          # a socket path has at most about 100 characters
        self.addCleanup(shutil.rmtree, d, True)
        sock, out = os.path.join(d, "s"), os.path.join(d, "out")
        self.addCleanup(subprocess.run, ["tmux", "-S", sock, "kill-server"], capture_output=True)
        probe = 'printf "%s" "[$TMUX$TMUX_PANE]" > ' + out + ".part && mv " + out + ".part " + out
        subprocess.run(["tmux", "-S", sock, "new-session", "-d", shlex.join([*prefix, "sh", "-c", probe])], check=True, timeout=30)
        for _ in range(100):
            if os.path.exists(out):
                break
            time.sleep(0.1)
        with open(out) as fh:
            self.assertEqual(fh.read(), "[]")

    def rollback_after_a_session_started_the_driver(self, fails):
        """The driver runs with the task-manager's session variables and fails at the command `fails` picks; then the real rollback()."""
        self.run.fail = lambda cmd: 1 if fails(cmd) else 0
        c = self.make(apply=True, environ=dict(SESSION_OF_THE_TASK_MANAGER, PATH=os.environ["PATH"]))
        self.assertEqual(c.go(foreground=True), 1, self.text())
        self.run.fail = lambda cmd: 0
        self.lines.clear()
        self.assertTrue(c.state["fenced"], self.text())                            # the failure came after the fence
        self.assertEqual(self.make().rollback(), 0, self.text())

    def import_a_doc(self):
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        actions.perform(conn, "doc.sync", {"project": "AFClaude", "name": "progress", "text": "- from the clone\n"},
                        actor="runner:import", via="runner")

    def test_rollback_and_clean_after_the_runner_imported_the_docs_of_an_unchanged_clone(self):
        self.go_failing_at("validate --part b")
        self.import_a_doc()
        self.assertEqual(self.make().rollback(), 0, self.text())
        self.fenced = False                                         # the unfence, which only the real command does
        self.assertEqual(self.make(apply=True).clean(), 0, self.text())
        self.assertEqual(os.listdir(self.new_root), [])

    def test_an_owner_edit_of_an_imported_doc_is_a_clear_refusal_of_rollback_and_of_clean(self):
        self.go_failing_at("validate --part b")
        self.import_a_doc()
        self.run.git["status"] = " M PROGRESS.md\n"
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("doc files were changed in its folders and imported: AFClaude", self.text())
        self.run.git["status"] = ""
        state = os.path.join(self.rundir, "state.json")
        with open(state) as fh:
            doc = json.load(fh)
        del doc["resumed"]                                          # the latch of the refusal above: clean must look itself
        doc["rolled_back"] = True
        with open(state, "w") as fh:
            json.dump(doc, fh)
        self.fenced = False
        self.run.git["status"] = " M PROGRESS.md\n"
        self.lines.clear()
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertIn("doc files were changed", self.text())
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "AFClaude")))

    def test_what_a_runner_writes_on_its_own_is_not_use_and_the_same_by_a_session_is(self):
        """The real actions on the real database: the backup's banner, the key check, a model notice and a held triage."""
        self.make_new_db()
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        owner = {"actor": "owner", "via": "dashboard"}
        project = conn.execute("SELECT id FROM projects WHERE name = 'AFClaude'").fetchone()[0]
        conn.execute("UPDATE projects SET manager_session = ? WHERE id = ?", (SESSION_OF_THE_TASK_MANAGER["CLAUDE_CODE_SESSION_ID"], project))
        conn.commit()
        actions.perform(conn, "inbox.post", {"project": project, "text": "a message"}, **owner)
        message = conn.execute("SELECT MAX(id) FROM inbox_messages").fetchone()[0]
        actions.perform(conn, "refusal.import", {"rows": [{"uid": "u1", "at": "2026-01-01T00:00:00+00:00", "session": "", "tool": "Bash",
                                                           "wanted": "x", "cause": "hook", "reason": "", "cwd": ""}]},
                        actor="runner:refusals_import", via="runner")
        self.assertIn("refusal.import", cutover_5e.db_facts(self.db)["writes"])         # a session was refused a call: use
        refusal = conn.execute("SELECT MAX(id) FROM permission_refusals").fetchone()[0]
        before = len(cutover_5e.db_facts(self.db)["writes"])
        for name, params, actor in (
                ("backup.problem_set", {"source": "backup", "kind": "scheduled", "cause": "other", "subject": "s", "detail": "d"}, "runner:backup"),
                ("backup.problem_clear", {"source": "backup"}, "runner:backup"),
                ("masterkey.check", {"value": "a" * 64, "key_id": "k"}, "runner:masterkey"),
                ("notice.post_once", {"title": "A newer model is in use", "text": "AFClaude now uses it.", "source": "models:x"}, "runner:models"),
                ("refusal.followed", {"rows": [{"id": refusal, "did_next": None}]}, "runner:refusals_import"),
                ("inbox.triage_hold", {"message_id": message, "reason": "login expired", "retry_after": "2099-01-01T00:00:00Z"}, "runner:inbox")):
            with self.subTest(name):
                actions.perform(conn, name, params, actor=actor, via="runner")
                self.assertIn(name, [r[0] for r in conn.execute("SELECT action FROM audit_log")])
                self.assertEqual(cutover_5e.db_facts(self.db)["writes"][before:], [])
        actions.perform(conn, "notice.post_once", {"title": "Another one", "text": "From a session.", "source": "models:y"}, **owner)
        self.assertEqual(cutover_5e.db_facts(self.db)["writes"][before:], ["notice.post_once"])
        for name in ("inbox.deliver", "driven.set", "driven.launched", "request.add", "request.wake", "request.start", "request.finish"):
            self.assertNotIn(name, cutover_5e.UPKEEP_ACTIONS)

    def test_a_database_only_the_container_writes_still_gets_its_first_start(self):
        """The real deploy.main on a real DB marked writers=container, before any runner container exists."""
        self.make_new_db()
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (store.WRITERS_KEY, store.WRITERS_CONTAINER))
        conn.commit()
        conn.close()
        calls = []
        self.run.docker = lambda argv, **kw: calls.append(argv[1:3]) or Done("")        # `ps -a` lists nothing
        self.assertEqual(self.run.deploy(["--cutover"]), 0, self.text())
        self.assertNotIn("exec", [c[0] for c in calls])
        self.assertIn(["ps", "-a"], calls)

    def test_a_persons_alert_line_and_a_sessions_claim_count_as_use(self):
        self.make_new_db()
        self.assertEqual(self.make().resumed_reason(), "")
        for extra, env in (([], {}), (["--cutover"], {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "00000000-0000-4000-8000-000000000001"})):
            with self.subTest(extra=extra):
                before = len(self.audit("doc.append"))
                r = self.tasks(["doc", "append", *extra, "--project", "AFClaude", "alerts", "- a line"], **env)
                self.assertEqual(r.returncode, 0, r.stderr)
                actors = self.audit("doc.append")
                self.assertEqual(len(actors), before + 1, r.stdout)
                self.assertFalse(actors[-1].startswith("runner:"), actors)
                self.assertIn("doc.append", self.make().resumed_reason())

    def test_an_imported_edit_of_a_doc_file_in_the_new_folder_counts_as_use(self):
        """Real git: the check is the clone's commit and `status` of the doc files, ignored ones too."""
        self.make_new_db()
        dest = os.path.join(self.new_root, "AFClaude")
        os.makedirs(dest)

        def git(*args):
            return subprocess.run(["git", "-C", dest, "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], capture_output=True,
                                  text=True, check=True).stdout.strip()
        git("init", "-q")
        for name, text in (("PROGRESS.md", "- one\n"), (".gitignore", "EXCEPTIONS.md\n"), ("code.py", "x = 1\n")):
            with open(os.path.join(dest, name), "w") as fh:
                fh.write(text)
        git("add", "-A")
        git("commit", "-qm", "one")
        sha = git("rev-parse", "HEAD")
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        actions.perform(conn, "doc.sync", {"project": "AFClaude", "name": "progress", "text": "- one\n"}, actor="runner:import", via="runner")

        def why():
            c = self.make(run=subprocess.run)
            c.state = {"projects": [{"name": "AFClaude", "slug": "AFClaude", "sha": sha}]}
            return c.resumed_reason()
        self.assertEqual(why(), "")
        with open(os.path.join(dest, "code.py"), "a") as fh:            # not a doc file
            fh.write("y = 2\n")
        self.assertEqual(why(), "")
        for name in ("PROGRESS.md", "GOALS.md", "EXCEPTIONS.md"):        # edited, new, ignored
            with self.subTest(name):
                with open(os.path.join(dest, name), "a") as fh:
                    fh.write("- by hand\n")
                self.assertIn("doc files were changed", why())
                if name == "PROGRESS.md":
                    git("checkout", "--", name)
                else:
                    os.unlink(os.path.join(dest, name))
                self.assertEqual(why(), "")
        git("commit", "-qam", "two")
        self.assertIn("doc files were changed", why())
        shutil.rmtree(dest)
        with self.assertRaises(CutoverError):
            why()


class DeployRun(FakeRun):
    """The driver's commands with docker stubbed, but `tools/deploy.py` really run (in process) on the new database: only docker's edge and the
    host's gates are stubs."""

    def __call__(self, argv, **kw):
        done = super().__call__(argv, **kw)
        if done.returncode == 0 and any(a.endswith(os.path.join("tools", "deploy.py")) for a in argv):
            return Done("", self.deploy([a for a in argv[2:]], kw.get("env")))
        return done

    def docker(self, argv, **kw):
        return Done("")

    def deploy(self, args, env=None):
        t = self.t
        environ = {k: v for k, v in os.environ.items() if k not in cutover_5e.SESSION_ENV}     # the test's own session is not the driver's
        environ.update(env or {})                                                              # what the driver hands the command IS
        environ["AFCLAUDE_DATA"] = t.new_data

        def check_data():
            store.DB_PATH = t.db
            return t.db
        gates = {"layout": "services", "check_scheduler_mode": True, "check_machine_host": True, "check_quickview_env": True,
                 "check_old_container": True, "check_host_kit": True, "check_start_guard": True,
                 "code_version": VER, "drop_stale_mcp": False, "wait_healthy": True, "cleanup_after_deploy": None, "container_processes": []}
        with mock.patch.dict(os.environ, environ, clear=True), mock.patch.object(store, "DB_PATH", t.db), \
                mock.patch.object(deploy, "check_data", check_data), mock.patch.object(deploy, "alert", lambda s, b: t.fail(f"{s}: {b}")), \
                mock.patch.object(deploy.subprocess, "run", self.docker), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(deploy.runner, "wake", return_value=True), \
                mock.patch.multiple(deploy, **{k: mock.DEFAULT for k in gates}) as mocks:
            for k, v in gates.items():
                mocks[k].return_value = v
            return deploy.main(args)


# one test per stage after the fence: what fails is a command of that stage
STAGES = {"verify": lambda cmd: has_tokens(cmd, "backup.py verify"), "clone": lambda cmd: has_tokens(cmd, "git clone"),
          "setup": lambda cmd: has_tokens(cmd, "afclaude.py setup"), "validate_a": lambda cmd: has_tokens(cmd, "validate --part a"),
          "deploy": lambda cmd: has_tokens(cmd, "deploy.py --cutover"),
          "quickview": lambda cmd: "AFClaude-work/AFClaude/quickview/docker-compose.yml" in cmd and cmd.endswith(" up -d"),
          "validate_b": lambda cmd: has_tokens(cmd, "validate --part b"), "start_insert": lambda cmd: has_tokens(cmd, "start-insert add")}
for _stage, _fails in STAGES.items():
    setattr(UsedByTheDriverTest, f"test_a_session_started_run_that_fails_at_{_stage}_can_be_rolled_back",
            lambda self, fails=_fails: self.rollback_after_a_session_started_the_driver(fails))


class RollbackTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()
        self.fenced = True
        self.new_facts = {"task_managers": [], "paused": True, "writes": []}
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"bundle": os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"), "fenced": True, "phases": {}}, fh)
        os.makedirs(os.path.join(self.rundir, "move"), exist_ok=True)
        open(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"), "w").close()
        with open(os.path.join(self.rundir, "move.pw"), "w") as fh:
            fh.write("secret")
        os.makedirs(os.path.join(self.new_root, "AFClaude"))

    def test_a_failure_pause_by_the_runner_does_not_block_the_rollback_and_a_task_change_does(self):
        """H2: the audit rows are made by the real write path: the new install pausing itself after a failure (D-235) is exactly when the owner
        wants the old copy back."""
        path, conn = self.real_db("new.db")
        actions.perform(conn, "automation.set", {"paused": True, "reason": "the runner failed"}, actor="runner:keepalive", via="runner")
        self.new_facts = cutover_5e.db_facts(path)
        self.assertEqual(self.make().rollback(), 0, self.text())
        self.fenced = True
        self.lines.clear()
        actions.perform(conn, "task.add", {"title": "work the old copy lacks"}, actor="cli", via="cli")
        self.new_facts = cutover_5e.db_facts(path)
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("writes since the restore: task.add", self.text())
        conn.close()

    def test_a_later_restore_on_the_new_install_cannot_make_it_look_unused(self):
        """H1: a restore resets meta.restored_at, so the audit window is empty again; the install epoch moved, and the state latch holds."""
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"fenced": True, "phases": {}, "restore_record": {"install_epoch": 3}}, fh)
        self.new_facts = {"task_managers": [], "paused": True, "writes": [], "resumed": False, "install_epoch": 4}
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("restored again since the setup (install epoch 4, the setup recorded 3)", self.text())
        self.assertTrue(self.state()["resumed"])                                  # latched: found used once, used for good
        self.new_facts = {"task_managers": [], "paused": True, "writes": [], "resumed": False, "install_epoch": 3}
        self.lines.clear()
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("found used earlier", self.text())

    def test_a_resume_followed_by_a_pause_still_counts(self):
        self.new_facts = {"task_managers": [], "paused": True, "writes": [], "resumed": True}
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("resumed once", self.text())

    def test_a_rollback_during_the_login_wait_says_how_to_end_the_driver(self):
        lock = RunLock(os.path.join(self.rundir, "run.lock"))
        lock.acquire()
        self.addCleanup(lock.release)
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn(f"kill-session -t {cutover_5e.TMUX_SESSION}", self.text())
        self.assertIn(os.path.join(self.rundir, "tmux.sock"), self.text())

    def test_refused_by_a_non_owner(self):
        self.human = False
        c = self.make()
        self.assertEqual(c.rollback(), 1)
        self.assertIn("only a human owner", self.text())
        self.assertEqual(self.run.changing(), [])
        self.assertTrue(self.fenced)

    def test_refused_without_a_terminal(self):
        self.tty = False
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("without a terminal", self.text())
        self.assertEqual(self.run.changing(), [])

    def test_refused_after_the_first_resume(self):
        self.new_facts = {"task_managers": [], "paused": False, "writes": []}
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("was resumed", self.text())
        self.assertEqual(self.run.changing(), [])

    def test_refused_when_the_new_database_holds_work_even_though_it_is_paused_again(self):
        self.new_facts = {"task_managers": [], "paused": True, "writes": ["task.answer", "inbox.add"]}
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("writes since the restore: inbox.add, task.answer", self.text())
        self.assertEqual(self.run.changing(), [])
        self.assertTrue(self.fenced)

    def test_refused_when_the_state_says_resumed(self):
        with open(os.path.join(self.rundir, "state.json")) as fh:
            st = json.load(fh)
        st["resumed"] = "automation was resumed"
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump(st, fh)
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("found used earlier", self.text())

    def test_refused_when_the_old_install_is_not_fenced(self):
        self.fenced = False
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("not fenced", self.text())

    def test_refused_while_a_run_is_going(self):
        lock = RunLock(os.path.join(self.rundir, "run.lock"))
        lock.acquire()
        self.addCleanup(lock.release)
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("is going", self.text())

    def test_not_confirmed_changes_nothing(self):
        self.said = "no"
        self.assertEqual(self.make().rollback(), 1)
        self.assertEqual(self.run.changing(), [])
        self.assertTrue(self.fenced)

    def test_the_rollback_in_order_and_what_it_leaves(self):
        c = self.make()
        self.assertEqual(c.rollback(), 0, self.text())
        cmds = self.run.commands()
        up_old = [i for i, x in enumerate(cmds) if "compose" in x and " up -d" in x and self.old in x]
        unfence = self.run.index("backup.py unfence --new-server-not-running")
        qv_down = self.run.index("quickview/docker-compose.yml")
        self.assertTrue(qv_down < unfence < up_old[0])
        self.assertFalse(self.fenced)
        self.assertFalse(os.path.exists(os.path.join(self.rundir, "move.pw")))
        self.assertFalse(os.path.exists(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc")))
        self.assertTrue(self.state()["rolled_back"])
        self.assertTrue(os.path.isdir(self.new_root))                       # the new folders stay for a look
        self.assertFalse([x for x in cmds if "automation resume" in x])    # automation stays paused
        self.assertIn("paused", self.pushes[-1])
        self.assertIn(f"`python3 {os.path.join(self.old, 'tasks.py')} automation resume`", self.pushes[-1])
        self.assertNotRegex(self.pushes[-1], r"(?i)\btap\b")

    def test_a_failed_rollback_is_an_alert_with_the_way_on(self):
        self.run.fail = lambda cmd: 1 if "unfence" in cmd else 0
        self.assertEqual(self.make().rollback(), 1)
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("by hand", self.alerts[0][1])
        self.assertTrue(os.path.exists(os.path.join(self.rundir, "move.pw")))


class StatusAndCleanTest(Base):
    def test_status_shows_the_phases_and_the_failure(self):
        self.ready()
        self.run.fail = lambda cmd: 1 if "backup.py verify" in cmd else 0
        self.make(apply=True).go(foreground=True)
        self.lines.clear()
        self.assertEqual(self.make().status(), 0)
        t = self.text()
        self.assertIn("move_file", t)
        self.assertIn("FAILED in verify", t)
        self.assertIn("log tail", t)

    def test_status_without_a_run(self):
        shutil.rmtree(self.rundir)
        self.assertEqual(self.make().status(), 1)

    def test_clean_empties_the_targets_but_keeps_the_bridge_copy(self):
        os.makedirs(os.path.join(self.new_data, "bridge"))
        open(os.path.join(self.new_data, "bridge", "k"), "w").close()
        open(os.path.join(self.new_data, "afclaude.db"), "w").close()
        os.makedirs(os.path.join(self.new_root, ".claude-afclaude", "projects"))
        self.assertEqual(self.make(apply=True).clean(), 0, self.text())
        self.assertEqual(os.listdir(self.new_data), ["bridge"])
        self.assertEqual(os.listdir(self.new_root), [])

    def checkout_with_a_restored_file(self) -> tuple[str, str]:
        """A real clone under the new root, the state that records it, and a new database whose restore wrote one untracked file
        (BACKLOG.md is not ignored in this project) and one ignored file."""
        dest = os.path.join(self.new_root, "proj")
        os.makedirs(dest)

        def git(*args: str) -> str:
            return subprocess.run(["git", "-C", dest, "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git("init", "-q", "-b", "main")
        for name, text in ((".gitignore", "local.md\n"), ("code.py", "x = 1\n")):
            with open(os.path.join(dest, name), "w") as fh:
                fh.write(text)
        git("add", "-A")
        git("commit", "-qm", "one")
        files = {}
        for name in ("BACKLOG.md", "local.md"):
            with open(os.path.join(dest, name), "w") as fh:
                fh.write(f"restored {name}\n")
            files[f"root/proj/{name}"] = backup._sha256(os.path.join(dest, name))
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"mode": "cutover", "rolled_back": True, "phases": {},
                       "projects": [{"name": "Proj", "slug": "proj", "sha": git("rev-parse", "HEAD")}]}, fh)
        os.makedirs(self.new_data, exist_ok=True)
        conn = sqlite3.connect(os.path.join(self.new_data, "afclaude.db"))
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO meta VALUES ('restore_files', ?)", (json.dumps(files),))
        conn.commit()
        conn.close()
        return dest, git("rev-parse", "HEAD")

    def clean_with_real_git(self) -> int:
        c = self.make(apply=True)
        c.read = lambda argv, **kw: (subprocess.run(argv, capture_output=True, text=True) if argv[:2] == ["git", "-C"]
                                     else Cutover.read(c, argv, **kw))
        c.resumed_reason = lambda: ""                          # the fixture's database holds only what the restore wrote
        return c.clean()

    def test_clean_takes_a_checkout_as_the_clone_and_the_restore_left_it(self):
        self.checkout_with_a_restored_file()
        self.assertEqual(self.clean_with_real_git(), 0, self.text())
        self.assertEqual(os.listdir(self.new_root), [])

    def test_clean_keeps_a_checkout_that_holds_work(self):
        def write(dest: str, name: str, text: str) -> None:
            with open(os.path.join(dest, name), "a") as fh:
                fh.write(text)

        def commit(dest: str, *before: str) -> None:
            for args in (before, ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "mine")):
                if args:
                    subprocess.run(["git", "-C", dest, *args], check=True, capture_output=True)

        def stash(dest: str) -> None:
            write(dest, "code.py", "y = 2\n")
            subprocess.run(["git", "-C", dest, "-c", "user.name=t", "-c", "user.email=t@t", "stash"], check=True, capture_output=True)

        def side_branch(dest: str) -> None:
            write(dest, "code.py", "y = 2\n")
            commit(dest, "checkout", "-qb", "side")
            subprocess.run(["git", "-C", dest, "checkout", "-q", "main"], check=True, capture_output=True)

        def committed(dest: str) -> None:
            write(dest, "code.py", "y = 2\n")
            commit(dest)

        cases: Dict[str, tuple[Callable[[str], None], str]] = {
            "an edited file": (lambda d: write(d, "code.py", "y = 2\n"), "code.py (M)"),
            "a new file": (lambda d: write(d, "notes.txt", "mine\n"), "notes.txt (??)"),
            "a restored file edited": (lambda d: write(d, "BACKLOG.md", "mine\n"), "BACKLOG.md"),
            "an ignored restored file edited": (lambda d: write(d, "local.md", "mine\n"), "local.md (changed since the restore)"),
            "a commit": (committed, "a commit other than the cloned"),
            "a commit on another branch": (side_branch, "a commit other than the cloned"),
            "a stash": (stash, "a commit other than the cloned"),
        }
        for what, (change, told) in cases.items():
            with self.subTest(what):
                shutil.rmtree(self.new_root, ignore_errors=True)
                shutil.rmtree(self.new_data, ignore_errors=True)
                dest, _ = self.checkout_with_a_restored_file()
                change(dest)
                self.lines.clear()
                self.assertEqual(self.clean_with_real_git(), 1, self.text())
                self.assertIn(told, self.text())
                self.assertTrue(os.path.isfile(os.path.join(dest, "code.py")))
                self.assertTrue(os.path.exists(os.path.join(self.new_data, "afclaude.db")))

    def test_clean_names_what_nothing_of_the_move_made_at_the_top_of_the_new_root(self):
        def loose(root: str) -> str:
            with open(os.path.join(root, "notes.txt"), "w") as fh:
                fh.write("mine\n")
            return "notes.txt"

        def folder(root: str) -> str:
            os.makedirs(os.path.join(root, "scratch"))
            with open(os.path.join(root, "scratch", "a.py"), "w") as fh:
                fh.write("mine\n")
            return "scratch"

        def empty_folder(root: str) -> str:
            os.makedirs(os.path.join(root, "later"))
            return "later"

        def link(root: str) -> str:
            os.symlink(self.ws, os.path.join(root, ".claude-afclaude"))
            return ".claude-afclaude"

        for make in (loose, folder, empty_folder, link):
            with self.subTest(make.__name__):
                shutil.rmtree(self.new_root, ignore_errors=True)
                shutil.rmtree(self.new_data, ignore_errors=True)
                self.checkout_with_a_restored_file()
                name = make(self.new_root)
                self.lines.clear()
                self.assertEqual(self.clean_with_real_git(), 1, self.text())
                self.assertIn(f"{os.path.join(self.new_root, name)}: not made by the clone", self.text())
                self.assertTrue(os.path.lexists(os.path.join(self.new_root, name)))

    def test_clean_takes_the_setups_folder_restored_files_and_ignored_files_in_a_clone(self):
        dest, _ = self.checkout_with_a_restored_file()
        os.makedirs(os.path.join(self.new_root, ".claude-afclaude", "projects"))
        with open(os.path.join(self.new_root, "top.md"), "w") as fh:
            fh.write("restored top\n")
        conn = sqlite3.connect(os.path.join(self.new_data, "afclaude.db"))
        files = json.loads(conn.execute("SELECT value FROM meta WHERE key = 'restore_files'").fetchone()[0])
        files["root/top.md"] = backup._sha256(os.path.join(self.new_root, "top.md"))
        conn.execute("UPDATE meta SET value = ? WHERE key = 'restore_files'", (json.dumps(files),))
        conn.commit()
        conn.close()
        self.assertEqual(self.clean_with_real_git(), 0, self.text())
        self.assertEqual(os.listdir(self.new_root), [])

    def test_clean_keeps_a_checkout_the_run_has_no_record_of(self):
        os.makedirs(os.path.join(self.new_root, "mine", ".git"))
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertIn("no record of cloning", self.text())
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "mine")))

    def test_clean_refuses_any_folder_that_is_not_one_of_the_two_targets(self):
        for what in (self.old_data, self.old, self.ws, os.path.join(self.tmp, "home"), self.tmp, os.path.join(self.ws, "x")):
            os.makedirs(what, exist_ok=True)
            marker = os.path.join(what, "keep.txt")
            open(marker, "w").close()
            for kw in ({"new_data": what}, {"new_root": what}):
                c = self.make(apply=True)
                for k, v in kw.items():
                    setattr(c, k, v)
                self.lines.clear()
                self.assertEqual(c.clean(), 1, (what, kw, self.text()))
                self.assertTrue(os.path.exists(marker), what)
        # a folder that is outside the old ones but is not what D-396 names or the owner recorded
        other = os.path.join(self.tmp, "Something-else")
        os.makedirs(other)
        open(os.path.join(other, "keep.txt"), "w").close()
        c = self.make(apply=True)
        c.new_root = other
        self.assertEqual(c.clean(), 1)
        self.assertIn("not one of AFClaude's two folders", self.text())
        self.assertTrue(os.path.exists(os.path.join(other, "keep.txt")))
        # recorded by the owner with plan --save: allowed
        self.write_answers(new_root=other)
        os.unlink(os.path.join(other, "keep.txt"))
        os.makedirs(os.path.join(other, ".claude-afclaude"))
        c = self.make(apply=True)
        c.new_root = other
        self.assertEqual(c.clean(), 0, self.text())
        self.assertEqual(os.listdir(other), [])

    def test_clean_refuses_a_symlinked_target(self):
        real = os.path.join(self.tmp, "real")
        os.makedirs(real)
        open(os.path.join(real, "keep.txt"), "w").close()
        os.symlink(real, self.new_root)
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertTrue(os.path.exists(os.path.join(real, "keep.txt")))

    def test_clean_refuses_during_a_fenced_unfinished_cutover_and_leaves_the_state_alone(self):
        os.makedirs(os.path.join(self.new_root, ".claude-afclaude"))
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"mode": "cutover", "finished": False, "phases": {"move_file": {"status": "done"}}, "fenced": True}, fh)
        self.fenced = True
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertIn("reached the fence and did not finish", self.text())
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, ".claude-afclaude")))
        # after a rollback it is allowed again
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"mode": "cutover", "finished": False, "rolled_back": True, "phases": {}}, fh)
        self.fenced = False
        self.assertEqual(self.make(apply=True).clean(), 0)
        self.assertEqual(os.listdir(self.new_root), [])

    def test_clean_refuses_after_a_finished_cutover_that_was_not_rolled_back(self):
        """H1: the old install is closed for good and the new folders are the one that runs: whatever `finished` says, and even before the first
        resume (no audit rows, paused), they are not emptied."""
        os.makedirs(os.path.join(self.new_root, "AFClaude"))
        phases = {"move_file": {"status": "done"}, "ready": {"status": "done"}}
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"mode": "cutover", "finished": True, "phases": phases, "fenced": True}, fh)
        self.fenced = True
        self.new_facts = {"task_managers": [], "paused": True, "writes": [], "resumed": False}
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertIn("reached the fence and finished", self.text())
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "AFClaude")))
        # even when the state file is gone, a fenced old database is enough
        os.unlink(os.path.join(self.rundir, "state.json"))
        self.lines.clear()
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertIn("old database is fenced", self.text())
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "AFClaude")))

    def test_clean_fence_guard_covers_a_state_without_a_mode(self):
        os.makedirs(os.path.join(self.new_root, ".claude-afclaude"))
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"finished": True, "phases": {"move_file": {"status": "done"}}}, fh)      # no "mode": taken as a cut-over
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertIn("reached the fence", self.text())
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, ".claude-afclaude")))
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:                             # a rehearsal's state is not a fence
            json.dump({"mode": "rehearse", "phases": {"move_file": {"status": "done"}}}, fh)
        self.assertEqual(self.make(apply=True).clean(), 0, self.text())

    def test_clean_refuses_while_a_container_of_the_new_side_runs(self):
        os.makedirs(os.path.join(self.new_root, "AFClaude"))
        self.new_running = ["afclaude-afclaude-runner"]
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertIn("a container of the new side runs", self.text())
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "AFClaude")))

    def test_the_new_side_containers_are_told_from_the_old_ones_by_their_data_mount(self):
        """The old and the new services carry the same names: only the one mounting the new data folder (or a driver one-off named -new-) counts."""
        mounts = {"afclaude-afclaude-runner": f"true {self.old_data} /x", "afclaude-afclaude-web": f"true {self.new_data} /x"}
        orig = self.run.__call__

        def run(argv, **kw):
            if argv[:2] == ["docker", "inspect"]:
                return Done(mounts.get(argv[-1], ""), 0 if argv[-1] in mounts else 1)
            if argv[:2] == ["docker", "ps"]:
                return Done("afclaude-cutover-5e-new-afclaude.py-setup\n")
            return orig(argv, **kw)

        class C(Cutover):
            def new_services(s):
                return ["afclaude-afclaude-runner", "afclaude-afclaude-web", "afclaude-afclaude-gone"]
        c = C(run, apply=False, old_checkout=self.old, new_data=self.new_data, new_root=self.new_root)
        self.assertEqual(c.new_side_running(), ["afclaude-cutover-5e-new-afclaude.py-setup", "afclaude-afclaude-web"])
        self.run.fail = lambda cmd: 1 if "docker ps" in cmd else 0
        with self.assertRaises(CutoverError):
            Cutover(self.run, apply=False, old_checkout=self.old, new_data=self.new_data).new_side_running()

    def test_clean_refused_after_the_new_install_was_resumed(self):
        self.new_facts = {"task_managers": [], "paused": False, "writes": []}
        os.makedirs(os.path.join(self.new_root, "AFClaude"))
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "AFClaude")))

    def test_a_dry_run_clean_changes_nothing(self):
        os.makedirs(os.path.join(self.new_root, ".claude-afclaude"))
        self.assertEqual(self.make().clean(), 0)
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, ".claude-afclaude")))


class RehearseTest(Base):
    def setUp(self):
        super().setUp()
        self.write_answers()

    def test_what_claudes_cleanup_removed_since_the_confirmation_is_said_again_in_the_run(self):
        """The move names it on stderr; the step's logged output is cut off, so the driver prints that line itself."""
        note = "removed by Claude's own cleanup since: 1 (abc)"
        orig = self.run.__call__

        def run(argv, **kw):
            done = orig(argv, **kw)
            return Done(done.stdout, 0, f"other\n{note}\n") if "backup.py create" in " ".join(argv) else done
        c = self.make(apply=True, mode="rehearse", run=run)
        self.assertEqual(c.go(foreground=True), 0, self.text())
        self.assertIn(f"\n  {note}", self.text())

    def test_a_rehearsal_does_what_the_real_run_does_except_the_fence_and_leaves_nothing(self):
        os.makedirs(os.path.join(self.new_data, "bridge"))
        seen = {}
        orig = self.run.__call__

        def run(argv, **kw):
            if "afclaude.py" in argv and "setup" in argv:
                seen["pw"] = os.path.exists(os.path.join(self.rundir, "move.pw"))
                seen["bundle"] = os.path.exists(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"))
            return orig(argv, **kw)
        c = self.make(apply=True, mode="rehearse", run=run)
        self.assertEqual(c.go(foreground=True), 0, self.text())
        t = "\n".join(self.run.commands())
        create = [x for x in self.run.commands() if "backup.py create" in x][0]
        self.assertIn("--with-wal-archive", create)
        self.assertIn("--with-claude", create)                                      # the Claude part is in the rehearsal's bundle
        self.assertIn("--password-file /cutover/move.pw", create)                   # and the password envelope
        self.assertNotIn("--move", create)
        self.assertIn("backup.py verify", t)
        self.assertIn("afclaude.py setup", t)
        self.assertIn("--part a", t)
        self.assertIn("--part b", t)
        self.assertNotIn("deploy.py", t)
        self.assertNotIn("docker stop", t)
        self.assertNotIn("tasks.py automation pause", t)
        self.assertEqual(seen, {"pw": True, "bundle": True})
        self.assertFalse(self.fenced)
        self.assertEqual(os.listdir(self.new_data), ["bridge"])
        self.assertEqual(os.listdir(self.new_root), [])
        self.assertFalse(os.path.exists(os.path.join(self.rundir, "move.pw")))
        self.assertEqual(os.listdir(os.path.join(self.rundir, "move")), [])          # the bundle (plain DB and master key) is deleted too
        phases = self.state()["phases"]
        self.assertNotIn("sessions_end", phases)
        self.assertNotIn("old_down", phases)
        self.assertEqual(self.signed_in(self.lender), "THROWAWAY")

    def rehearse(self, **kw):
        return self.make(apply=True, mode="rehearse", **kw).go(foreground=True)

    def lent(self):
        with open(os.path.join(self.rundir, "throwaway-login.json")) as fh:
            return json.load(fh)["holder"]

    def during(self, needle, do):
        """A runner that does `do()` before the first command that has `needle`."""
        orig, todo = self.run.__call__, [do]

        def run(argv, **kw):
            if needle in " ".join(argv) and todo:
                todo.pop()()
            return orig(argv, **kw)
        return run

    def assert_back(self, name="THROWAWAY"):
        self.assertEqual(self.signed_in(self.lender), name)
        self.assertEqual(os.listdir(self.new_root) if os.path.isdir(self.new_root) else [], [])
        self.assertEqual(self.lent(), "throwaway")

    def test_the_throwaway_login_is_moved_into_the_rehearsal_and_back_and_never_the_owners(self):
        """The bundle carries no login (always --no-credentials, whatever X0's verdict); the login phase moves the throwaway folder's in: one
        folder has it at any time."""
        self.write_answers(credentials="carry", x0_login_copy="unsafe")
        self.sign_in(self.owner_dir, "OWNER")
        seen = {}

        def look():
            seen["here"], seen["there"], seen["journal"] = self.signed_in(self.config_dir), self.signed_in(self.lender), self.lent()
            with open(os.path.join(self.config_dir, ".claude.json")) as fh:
                seen["account"] = json.load(fh)
            seen["mode"] = stat.S_IMODE(os.stat(os.path.join(self.config_dir, ".credentials.json")).st_mode)
        self.assertEqual(self.rehearse(run=self.during("--part b", look)), 0, self.text())
        self.assertIn("--no-credentials", [x for x in self.run.commands() if "backup.py create" in x][0])
        with open(os.path.join(self.rundir, "setup-answers.json")) as fh:
            self.assertEqual(json.load(fh)["credentials"], "none")            # setup restores no login either, whatever X0 said
        self.assertEqual(seen, {"here": "THROWAWAY", "there": None, "journal": "rehearsal", "mode": 0o600,
                                "account": {"oauthAccount": {"email": "throwaway@example.invalid"}}})          # no API key, no settings
        self.assert_back()
        self.assertEqual(self.signed_in(self.owner_dir), "OWNER")
        self.assertNotIn("THROWAWAY", self.text() + json.dumps(self.state()))

    def test_what_a_rehearsal_renewed_is_what_the_next_one_uses(self):
        for n in (1, 2, 3):
            self.run = FakeRun(self)
            renew = self.during("--part b", lambda: self.sign_in(self.config_dir, f"RENEWED{n}", FAR + n))
            self.assertEqual(self.rehearse(run=renew), 0, self.text())
            self.assert_back(f"RENEWED{n}")
        with open(os.path.join(self.rundir, "rehearsal.json")) as fh:
            self.assertEqual(json.load(fh)["streak"], 3)

    def test_a_failure_in_validation_b_gives_the_login_back(self):
        self.run.fail = lambda cmd: 1 if "--part b" in cmd else 0
        self.assertEqual(self.rehearse(), 1)
        self.assert_back()
        self.assertEqual(self.state()["failed"]["phase"], "validate_b")

    def test_an_interrupt_and_a_killed_terminal_give_it_back_too(self):
        for what, end in (("Ctrl-C", KeyboardInterrupt), ("kill-session", SystemExit)):
            with self.subTest(what):
                self.run = FakeRun(self)

                def stop():
                    if end is KeyboardInterrupt:
                        raise KeyboardInterrupt
                    signal.getsignal(signal.SIGHUP)(signal.SIGHUP, None)        # what the interpreter calls; no signal is sent
                before = signal.getsignal(signal.SIGHUP)
                with self.assertRaises(end):
                    self.rehearse(run=self.during("--part b", stop))
                self.assertIs(signal.getsignal(signal.SIGHUP), before)
                self.assert_back()

    def test_a_dead_terminal_does_not_keep_the_login_from_going_back(self):
        c = self.make(apply=True, mode="rehearse", run=self.during("--part b", lambda: setattr(c, "out_fn", dead)))

        def dead(text):
            raise OSError(5, "Input/output error")
        self.assertEqual(c.go(foreground=True), 0)
        self.assert_back()
        with open(os.path.join(self.rundir, "cutover.log")) as fh:
            self.assertIn("Dress rehearsal passed", fh.read())

    def crash(self, renewed="RENEWED"):
        """A rehearsal that died without a word while the login was with it."""
        os.makedirs(self.config_dir)
        os.unlink(os.path.join(self.lender, ".credentials.json"))
        self.sign_in(self.config_dir, renewed)
        with open(os.path.join(self.rundir, "throwaway-login.json"), "w") as fh:
            json.dump({"holder": "rehearsal", "src": self.lender, "dst": self.config_dir, "at": "2026-12-25T11:00:00Z"}, fh)

    def test_after_a_crash_the_next_start_gives_it_back_before_anything_is_emptied(self):
        self.crash()
        self.refused("an interrupted rehearsal still has it", self.make(mode="rehearse"))     # a look changes nothing
        self.assertEqual(self.signed_in(self.config_dir), "RENEWED")
        self.assertEqual(self.rehearse(), 1)                            # the folders of the dead run are in the way ...
        self.assertIn("clean --apply", self.text())
        self.assertEqual(self.signed_in(self.lender), "RENEWED")          # ... but the login is home already
        self.assertEqual(self.make(apply=True).clean(), 0, self.text())
        self.assertEqual(self.rehearse(), 0, self.text())
        self.assert_back("RENEWED")

    def test_after_a_crash_clean_gives_it_back_first(self):
        self.crash()
        self.assertEqual(self.make().clean(), 0)
        self.assertEqual(self.signed_in(self.config_dir), "RENEWED")
        self.assertEqual(self.make(apply=True).clean(), 0, self.text())
        self.assert_back("RENEWED")

    def test_a_login_that_cannot_go_back_keeps_the_folders(self):
        self.crash()
        with open(os.path.join(self.config_dir, ".credentials.json"), "w") as fh:
            fh.write("{half")
        for go in (self.make(apply=True).clean, self.rehearse):
            self.assertEqual(go(), 1)
            self.assertTrue(os.path.exists(os.path.join(self.config_dir, ".credentials.json")))
        self.assertIn("could not be read", self.text())
        self.assertEqual(self.lent(), "rehearsal")

    def test_a_failure_to_give_it_back_is_in_the_alert_and_nothing_is_emptied(self):
        def broken():
            with open(os.path.join(self.config_dir, ".credentials.json"), "w") as fh:
                fh.write("{half")
        self.assertEqual(self.rehearse(run=self.during("--part b", broken)), 1)
        self.assertTrue(os.path.exists(os.path.join(self.config_dir, ".credentials.json")))
        self.assertIn("NOT deleted", self.alerts[0][1])
        self.assertIn("clean --apply", self.alerts[0][1])
        self.assertNotIn("half", self.alerts[0][1])

    def test_a_second_start_does_not_take_the_login_from_a_rehearsal_that_is_going(self):
        self.crash()
        lock = RunLock(os.path.join(self.rundir, "run.lock"))
        lock.acquire()
        self.addCleanup(lock.release)
        self.assertEqual(self.rehearse(), 1)
        self.assertEqual(self.signed_in(self.config_dir), "RENEWED")

    def test_a_throwaway_login_claude_refuses_fails_the_rehearsal_and_says_what_is_needed(self):
        self.run.login_rc = 1
        self.assertEqual(self.rehearse(), 1)
        self.assertEqual(self.state()["failed"]["phase"], "login")
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.lender} claude auth login", self.alerts[0][1])
        self.assert_back("")
        self.refused("signed out", self.make(mode="rehearse"))

    def test_a_usage_limit_stops_the_rehearsal_at_once_and_gives_the_login_back(self):
        calls, limited = [], LoginTest.limited_run(self)

        def run(argv, **kw):
            calls.append(argv)
            return limited(argv, **kw)
        self.assertEqual(self.make(apply=True, mode="rehearse", run=run).go(foreground=True), 1)
        self.assertEqual(self.state()["failed"]["phase"], "login")
        self.assertIn("rehearse again after its reset", self.state()["failed"]["reason"])
        self.assertEqual(sum(a[:2] == ["claude", "-p"] for a in calls), 1)
        self.assert_back()

    def test_the_sources_a_rehearsal_refuses(self):
        def link(target, *path):
            os.symlink(target, os.path.join(*path))
            return os.path.join(*path)
        cred = os.path.join(self.lender, ".credentials.json")
        kit_dir = os.path.join(self.tmp, "kitdir")
        self.host_json["config_dirs"]["other"] = kit_dir
        self.sign_in(self.owner_dir, "OWNER")
        self.sign_in(kit_dir, "KIT")
        inner = os.path.join(self.owner_dir, "sub")
        self.sign_in(inner, "X")
        afc = os.path.join(self.ws, ".claude-afclaude")
        self.sign_in(afc, "OWN")
        copy = os.path.join(self.tmp, "copy")
        self.sign_in(copy, "OWNER", FAR + 5)
        cases = [("not recorded", None, "no throwaway"), ("relative", "throwaway", "plain absolute"), ("missing", "/nope", "not a folder"),
                 ("the owner's", self.owner_dir, "in use"), ("inside the owner's", inner, "in use"), ("around it", os.path.dirname(self.owner_dir), "in use"),
                 ("the kit's", kit_dir, "in use"), ("AFClaude's own", afc, "in use"), ("the old data", self.old_data, "in use"),
                 ("a link", link(self.lender, self.tmp, "alias"), "without links"), ("the same login elsewhere", copy, "the same login as")]
        for what, src, needle in cases:
            with self.subTest(what):
                self.write_answers(x0_throwaway_dir=src)
                self.refused(needle, self.make(mode="rehearse"))
        self.write_answers()
        self.assertTrue(self.make(mode="rehearse").preflight(), self.text())
        with self.subTest("a hard link"):
            os.link(cred, os.path.join(self.tmp, "second"))
            self.refused("second name", self.make(mode="rehearse"))
            os.unlink(os.path.join(self.tmp, "second"))
        with self.subTest("others can read it"):
            os.chmod(self.lender, 0o755)
            self.refused("mode 700", self.make(mode="rehearse"))
            self.sign_in(self.lender, "THROWAWAY", mode=0o644)
            self.refused("mode 600", self.make(mode="rehearse"))
        with self.subTest("ended"):
            self.sign_in(self.lender, "THROWAWAY", ends=1000)
            self.refused("has ended", self.make(mode="rehearse"))
        with self.subTest("ends before two rehearsals are through"):
            now = self.make(mode="rehearse").now().timestamp()
            self.sign_in(self.lender, "THROWAWAY", ends=(now + 3600) * 1000)
            self.refused("ends within 12 hours", self.make(mode="rehearse"))
            self.sign_in(self.lender, "THROWAWAY", ends=(now + 13 * 3600) * 1000)
            self.assertTrue(self.make(mode="rehearse").preflight(), self.text())
        with self.subTest("a login that is a link"):
            os.unlink(cred)
            os.symlink(os.path.join(self.owner_dir, ".credentials.json"), cred)
            self.refused("is a link", self.make(mode="rehearse"))

    def test_the_rehearsals_validation_b_takes_the_one_turn_resume_and_the_real_one_does_not(self):
        c = self.make(apply=True, mode="rehearse")
        self.assertEqual(c.go(foreground=True), 0, self.text())
        parts = {x.split("--part ")[1].split()[0]: x for x in self.run.commands() if "afclaude.py validate" in x}
        self.assertIn("--resume-turn", parts["b"])
        self.assertNotIn("--resume-turn", parts["a"])
        self.assertIn("--restore-record /cutover/restore-record.json", parts["b"])

    def test_a_rehearsal_whose_last_cleanup_fails_has_not_passed(self):
        c = self.make(apply=True, mode="rehearse")

        def boom():
            raise OSError("folder not empty")
        c.rehearsal_cleanup = boom
        self.assertEqual(c.go(foreground=True), 1)
        self.assertEqual(self.state()["failed"]["phase"], "cleanup")
        self.assertIn("by hand", self.alerts[0][1])
        with open(os.path.join(self.rundir, cutover_5e.REHEARSAL_FILE)) as fh:
            self.assertEqual(json.load(fh)["streak"], 0)
        self.assertEqual((self.signed_in(self.lender), self.lent()), ("THROWAWAY", "throwaway"))

    def test_status_says_a_passed_rehearsal_passed(self):
        self.assertEqual(self.rehearse(), 0, self.text())
        self.assertEqual(self.make().status(), 0)
        self.assertIn("(rehearse): passed", self.text())

    def test_a_rehearsal_cleanup_that_fails_in_any_way_is_still_alerted(self):
        self.run.fail = lambda cmd: 1 if "afclaude.py setup" in cmd else 0
        c = self.make(apply=True, mode="rehearse")

        def boom():
            raise RuntimeError("disk gone")
        c.rehearsal_cleanup = boom
        self.assertEqual(c.go(foreground=True), 1)
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("the clean-up failed: RuntimeError: disk gone", self.alerts[0][1])
        self.assertIn("by hand", self.alerts[0][1])

    def test_the_streak_counts_runs_on_one_commit(self):
        for want in (1, 2):
            self.run = FakeRun(self)
            c = self.make(apply=True, mode="rehearse")
            self.assertEqual(c.go(foreground=True), 0, self.text())
            with open(os.path.join(self.rundir, "rehearsal.json")) as fh:
                self.assertEqual(json.load(fh)["streak"], want)

    def test_a_rehearsal_is_never_continued_so_it_cannot_count_toward_the_streak(self):
        self.run.fail = lambda cmd: 1 if "afclaude.py setup" in cmd else 0
        self.assertEqual(self.make(apply=True, mode="rehearse").go(foreground=True), 1)
        self.run = FakeRun(self)
        c = self.make(apply=True, mode="rehearse")
        self.assertEqual(c.go(continue_run=True, foreground=True), 1)
        self.assertIn("never continued", self.text())
        with open(os.path.join(self.rundir, "rehearsal.json")) as fh:
            self.assertEqual(json.load(fh)["streak"], 0)

    def test_a_dry_run_rehearsal_prints_and_runs_nothing_that_changes(self):
        self.run.strict = True
        self.assertEqual(self.make(mode="rehearse").go(), 0, self.text())
        self.assertIn("rehearsal: no session end", self.text())
        self.assertIn("--with-claude", self.text())


class DefaultsTest(Base):
    def test_the_default_worker_hold_reader_names_the_agents(self):
        import worker_hold
        d = worker_hold.hold_dir(os.path.join(self.old_data, "afclaude.db"))
        worker_hold.hold(d, ["agent-7"])
        c = Cutover(mock.Mock(), apply=False, old_checkout=self.old)
        with mock.patch.object(Cutover, "old_data", return_value=self.old_data):
            self.assertEqual(c.worker_holds(), ["agent-7"])

    def test_db_facts_counts_real_audit_rows_a_pause_and_a_runners_upkeep_are_not_use(self):
        import sqlite3
        path, conn = self.real_db()
        # the runner's own D-235 pause of a failing new install, an owner's pause, a project pause, a runner's upkeep: none is use
        actions.perform(conn, "automation.set", {"paused": True, "reason": "backup failed"}, actor="runner:keepalive", via="runner")
        actions.perform(conn, "automation.set", {"paused": True, "reason": "owner"}, actor="owner", via="cli")
        conn.execute("INSERT INTO audit_log(ts, actor, via, action) VALUES (?, 'runner:retention', 'runner', 'log.prune')", (store.now_iso(),))
        conn.commit()
        shapes = [json.loads(r[0]) for r in conn.execute("SELECT after FROM audit_log WHERE action = 'automation.set' ORDER BY id")]
        self.assertEqual(shapes[0], {"reason": "backup failed", "value": True})  # the real shape; the second only changes the reason: no flag
        self.assertNotIn("value", shapes[1])
        f = cutover_5e.db_facts(path)
        self.assertEqual((f["writes"], f["paused"], f["resumed"], f["install_epoch"]), ([], True, False, 3))
        # an owner's task change after the restore is use
        actions.perform(conn, "task.add", {"title": "after"}, actor="cli", via="cli")
        self.assertEqual(cutover_5e.db_facts(path)["writes"], ["task.add"])
        # a resume is use even when a pause follows it
        actions.perform(conn, "automation.set", {"paused": False}, actor="owner", via="cli")
        actions.perform(conn, "automation.set", {"paused": True, "reason": "again"}, actor="runner:keepalive", via="runner")
        f = cutover_5e.db_facts(path)
        self.assertEqual((f["paused"], f["resumed"]), (True, True))
        conn.close()
        with self.assertRaises(sqlite3.OperationalError):             # read-only: a write is refused
            c2 = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            c2.execute("DELETE FROM meta")

    def test_a_runners_session_traces_count_as_use_only_its_upkeep_does_not(self):
        path, conn = self.real_db("t.db")
        for actor, action in (("runner:backup", "backup.record"), ("runner:deploy", "prompt.defaults_sync"), ("runner:retention", "log.prune"),
                              ("runner:keepalive", "runner_state.save"), (phone_push.ACTOR, "typed.record")):
            conn.execute("INSERT INTO audit_log(ts, actor, via, action) VALUES (?, ?, 'runner', ?)", (store.now_iso(), actor, action))
        conn.commit()
        self.assertEqual(cutover_5e.db_facts(path)["writes"], [])
        conn.execute("INSERT INTO audit_log(ts, actor, via, action) VALUES (?, 'runner:hook', 'runner', 'run.open')", (store.now_iso(),))
        conn.commit()
        self.assertEqual(cutover_5e.db_facts(path)["writes"], ["run.open"])
        conn.close()

    def test_db_facts_with_an_unreadable_audit_log_raises_instead_of_reading_as_unused(self):
        import sqlite3
        path = os.path.join(self.tmp, "z.db")
        conn = sqlite3.connect(path)
        conn.executescript("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT); CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                           "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, rank INTEGER, path TEXT, manager_session TEXT);")
        conn.commit()
        conn.close()
        with self.assertRaises(CutoverError) as cm:
            cutover_5e.db_facts(path)
        self.assertIn("not taken for unused", str(cm.exception))
        with self.assertRaises(CutoverError):
            cutover_5e.db_facts(os.path.join(self.tmp, "missing", "none.db"))

    def test_the_default_live_sessions_reads_read_only_and_never_runs_the_stores_init(self):
        import sqlite3
        import driven
        import store
        db = os.path.join(self.old_data, "afclaude.db")
        conn = sqlite3.connect(db)
        conn.executescript("CREATE TABLE driven_sessions (session_id TEXT, tmux TEXT, kind TEXT, started_at TEXT, ended_at TEXT);"
                           "INSERT INTO driven_sessions VALUES ('s1', 't1', 'review', '2026-12-25', NULL), ('s2', 't2', 'review', '2026-12-24', 'x');")
        conn.commit()
        conn.close()
        c = Cutover(mock.Mock(), apply=False, old_checkout=self.old)
        with mock.patch.object(Cutover, "old_data", return_value=self.old_data), mock.patch.object(store, "connect", side_effect=AssertionError("store.connect")), \
                mock.patch.object(driven, "tmux_alive", return_value=True):
            self.assertEqual(c.live_sessions(), [{"session_id": "s1", "kind": "review", "tmux": "t1"}])


class MainTest(Base):
    def test_plan_prints_the_folders_and_the_install_line_and_saves_the_answers(self):
        buf = io.StringIO()
        with mock.patch.object(Cutover, "old_db_facts", return_value={"working_root": self.ws, "projects": [], "task_managers": [], "paused": True}), \
                mock.patch.object(Cutover, "old_data", return_value=self.old_data), contextlib.redirect_stdout(buf):
            rc = cutover_5e.main(["plan", "--save", "--credentials", "none", "--selection-digest", "dd", "--claude-plan", "team"])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("AFClaude-data", text)
        self.assertIn("--add-data", text)
        self.assertIn("--add-config-dir afc=", text)
        self.assertIn(f"--data {self.old_data} ", text)
        self.assertIn("--claude-config-mode shared", text)
        self.assertIn("--add-repo ", text)
        line = next(x for x in text.splitlines() if "install_host_bridge.sh" in x)
        self.assertEqual(os.path.dirname(shlex.split(line)[0]), os.path.join(cutover_5e.HERE, "docker"))      # runs from any folder
        self.assertTrue(line.endswith("--claude-config-mode shared"), line)                 # nothing but the command
        for opt in ("--from", "--bin", "--claude ", "--root "):                             # the installer takes them from the install
            self.assertNotIn(opt, line)
        self.assertIn("login included", text)                                               # what shared mode opens, and for how long (D-416)
        self.assertIn("14 days", text)
        narrow = shlex.split(next(x for x in text.splitlines() if x.endswith("--claude-config-mode separate")).split("right after the move: ")[1])
        self.assertEqual(narrow[1:], ["--data", text.split("new data folder ")[1].splitlines()[0], "--drop-data", self.old_data, "--drop-repo", cutover_5e.HERE, "--claude-config-mode",
                                      "separate"])
        with open(os.path.join(self.old_data, "cutover-5e", "answers.json")) as fh:
            self.assertEqual(json.load(fh), {"claude_plan": "team", "credentials": "none", "selection_digest": "dd"})

    def test_plan_prints_the_folder_line_first_when_this_user_cannot_make_the_folders(self):
        buf = io.StringIO()
        facts = {"working_root": "/zz-no-such/ws", "projects": [], "task_managers": [], "paused": True}
        with mock.patch.object(Cutover, "old_db_facts", return_value=facts), mock.patch.object(Cutover, "old_data", return_value=self.old_data), \
                mock.patch.object(Cutover, "mcp_configured", return_value=False), contextlib.redirect_stdout(buf):
            self.assertEqual(cutover_5e.main(["plan"]), 0)
        text = buf.getvalue()
        line = next(x for x in text.splitlines() if x.startswith("  sudo install -d "))
        self.assertEqual(shlex.split(line)[-4:], ["-m", "700", "/zz-no-such/AFClaude-data", "/zz-no-such/AFClaude-work"])
        self.assertLess(text.index(line), text.index("install_host_bridge.sh"))
        self.assertIn("COMPOSE_PROFILES=mcp", text)

    def plan_save(self, facts_plan, *argv):
        buf = io.StringIO()
        facts = {"working_root": self.ws, "projects": [], "task_managers": [], "paused": True, "claude_plan": facts_plan}
        with mock.patch.object(Cutover, "old_db_facts", return_value=facts), mock.patch.object(Cutover, "old_data", return_value=self.old_data), \
                contextlib.redirect_stdout(buf):
            rc = cutover_5e.main(["plan", "--save", *argv])
        path = os.path.join(self.old_data, "cutover-5e", "answers.json")
        saved = json.load(open(path)) if os.path.isfile(path) else {}
        return rc, buf.getvalue(), saved

    def test_plan_save_proposes_the_old_databases_plan_else_requires_one_and_never_defaults(self):
        rc, _, saved = self.plan_save("team")                       # the old database has one: recorded as it is
        self.assertEqual((rc, saved.get("claude_plan")), (0, "team"))
        os.unlink(os.path.join(self.old_data, "cutover-5e", "answers.json"))
        for unset in ("unset", None):
            rc, text, saved = self.plan_save(unset)
            self.assertEqual(rc, 1)
            self.assertIn("--claude-plan", text)
            self.assertNotIn("claude_plan", saved)
        rc, _, saved = self.plan_save("unset", "--claude-plan", "pro")   # the option wins and is recorded
        self.assertEqual((rc, saved["claude_plan"]), (0, "pro"))

    def test_plan_option_must_be_a_known_plan(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.plan_save(None, "--claude-plan", "unset")

    def test_a_failed_setup_alerts_with_the_json_error_not_the_start_of_the_progress(self):
        progress = "Restoring x into /d ...\n== host_checks\n" + "  [ok] check\n" * 40 + "error: ProgressTail\n"
        r = subprocess.CompletedProcess([], 1, stdout=json.dumps({"steps": [], "error": "StepError: the host checks did not pass"}), stderr=progress)
        self.assertEqual(Cutover.setup_failure(r), "StepError: the host checks did not pass")
        r = subprocess.CompletedProcess([], 1, stdout="", stderr=progress)
        self.assertIn("ProgressTail", Cutover.setup_failure(r))

    def test_the_preflight_refuses_answers_without_a_plan_and_the_setup_answers_carry_it(self):
        self.write_answers(claude_plan=None)
        c = self.make()
        self.assertFalse(c.preflight())
        self.assertIn("Claude plan", " ".join(c.problems))
        self.write_answers(claude_plan="gold")
        c = self.make()
        self.assertFalse(c.preflight())
        self.write_answers()
        c = self.make()
        c.derive()
        c.state["bundle"] = "/x/move.tar.gz.enc"
        c.state["answers"] = c.answers()
        self.assertEqual(json.loads(c.setup_answers_text())["claude_plan"], "team")

    def test_dry_run_is_the_default_and_the_runner_is_subprocess_run(self):
        with mock.patch.object(cutover_5e, "Cutover") as C:
            C.return_value.go.return_value = 0
            cutover_5e.main(["cutover"])
        self.assertIs(C.call_args[0][0], subprocess.run)
        self.assertFalse(C.call_args[1]["apply"])

    def test_the_old_checkout_is_never_written_by_a_run(self):
        self.ready()
        before = {}
        for d, _, fs in os.walk(self.old):
            for f in fs:
                before[os.path.join(d, f)] = open(os.path.join(d, f)).read()
        self.make(apply=True).go(foreground=True)
        after = {}
        for d, _, fs in os.walk(self.old):
            for f in fs:
                after[os.path.join(d, f)] = open(os.path.join(d, f)).read()
        self.assertEqual(before, after)

    def test_no_real_command_is_made_anywhere_but_the_runner(self):
        self.ready()
        with mock.patch("subprocess.run", side_effect=AssertionError("a real command")), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("a real command")), \
                mock.patch("os.system", side_effect=AssertionError("a real command")):
            self.assertEqual(self.make(apply=True).go(foreground=True), 0, self.text())


REHEARSE = os.environ.get("AFCLAUDE_REHEARSE_5E")


@unittest.skipUnless(REHEARSE, "R1 on throwaway folders: opt-in, AFCLAUDE_REHEARSE_5E=<a private scratch folder> (docs/phase5e_plan.md E5)")
class Rehearsal(unittest.TestCase):
    """R1 (E5): the steps of the cut-over from this checkout's commit on a copy of the live install, read only on the live side (rehearsal_testkit
    has the stage and its limits). The scratch folder (mode 700, off the system disk) holds `tools/bin/litestream`; the run's own folder in it is
    deleted when the run ends, pass or fail; `report.json` (counts, sizes, times) stays. AFCLAUDE_REHEARSE_KEEP_SELECTION=1 also leaves the
    selection's list in `selection/` for the owner (private)."""

    def setUp(self):
        import rehearsal_testkit as kit
        self.kit = kit
        self.scratch = os.path.realpath(REHEARSE)
        st = os.stat(self.scratch)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700, "the scratch folder must be private")
        self.assertNotEqual(st.st_dev, os.stat("/").st_dev, "not on the system disk")
        self.assertGreater(shutil.disk_usage(self.scratch).free, kit.FREE_FLOOR, "too little space for a run")
        self.litestream = os.path.join(self.scratch, "tools", "bin", "litestream")
        self.assertTrue(os.access(self.litestream, os.X_OK), self.litestream)
        self.assertEqual(self.git("status", "--porcelain"), "", "a rehearsal is of a commit: commit first")
        common = self.git("rev-parse", "--path-format=absolute", "--git-common-dir")
        self.checkout = os.path.dirname(common)                       # the live checkout this worktree belongs to
        self.assertNotEqual(self.checkout, HERE, "run it from a worktree, never from the live checkout")
        lock = open(os.path.join(self.scratch, "r1.lock"), "w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)               # one run at a time: a leftover below is a killed run's, never a running one's
        for name in os.listdir(self.scratch):
            if name.startswith("r1-"):
                self.wipe(os.path.join(self.scratch, name))
        term = signal.signal(signal.SIGTERM, lambda *_a: sys.exit("terminated"))      # so the run folder goes then too
        self.addCleanup(signal.signal, signal.SIGTERM, term)

    def git(self, *args):
        return subprocess.run(["git", "-C", HERE, *args], capture_output=True, text=True, check=True).stdout.strip()

    def live(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("AFCLAUDE_")}
        r = subprocess.run([sys.executable, os.path.join(HERE, "rehearsal_testkit.py"), "live", self.checkout], capture_output=True, text=True,
                           env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def wipe(self, run):
        subprocess.run(["chmod", "-R", "u+rwX", run], capture_output=True)      # overlay's work folder has mode 000
        shutil.rmtree(run)

    def test_r1(self):
        before = self.live()
        run = tempfile.mkdtemp(prefix="r1-", dir=self.scratch)
        self.addCleanup(self.wipe, run)
        for name in ("app", "old"):
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", HERE, os.path.join(run, name)], check=True)
            subprocess.run(["git", "-C", os.path.join(run, name), "checkout", "-q", "-B", "r1", self.git("rev-parse", "HEAD")], check=True)
        os.mkdir(os.path.join(run, "venv"))
        home = os.path.expanduser("~")
        env = {"HOME": home, "USER": os.path.basename(home), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
               "PATH": os.path.dirname(self.litestream) + ":/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
        with open(os.path.join(run, "inner.log"), "w+", encoding="utf-8") as log:
            r = subprocess.run(["unshare", "-Urpfm", "--net", "--mount-proc", "/usr/bin/python3.12", os.path.join(HERE, "rehearsal_testkit.py"),
                                "inner", run, self.checkout, self.litestream], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            log.seek(0)
            tail = log.read()[-3000:]
        try:
            with open(os.path.join(run, "report.json"), encoding="utf-8") as fh:
                report = json.load(fh)
        except FileNotFoundError:
            report = {"passed": False, "error": "no report"}
        after = self.live()
        report["live_unchanged"] = before == after
        report["live_changed"] = sorted(k for k in before if before[k] != after[k])
        self.kit.write_private(os.path.join(self.scratch, "report.json"), json.dumps(report, indent=1, sort_keys=True))
        if os.environ.get("AFCLAUDE_REHEARSE_KEEP_SELECTION") and os.path.exists(os.path.join(run, "private.json")):
            keep = os.path.join(self.scratch, "selection")
            os.makedirs(keep, mode=0o700, exist_ok=True)
            with open(os.path.join(run, "private.json"), encoding="utf-8") as fh:
                self.kit.write_private(os.path.join(keep, "selection.json"), fh.read())
        self.assertEqual(r.returncode, 0, f"{report.get('error')}\n{tail}")
        self.assertEqual([k for k in report["live_changed"] if k not in self.kit.LIVE_ON_ITS_OWN], [])


if __name__ == "__main__":
    unittest.main()
