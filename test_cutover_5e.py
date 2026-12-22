#!/usr/bin/env python3
"""Tests for tools/cutover_5e.py (phase 5e E4): a dry-run runs only read-only commands, every preflight refusal, each phase's failure
leaves the documented state and names the next step, the password file (D-397) is private, never in argv/env/log and gone after the
setup, a second --apply is refused, the driver starts detached on a private tmux socket, and the rollback is refused without a
terminal, after a resume or by a non-owner (D-383). No test touches docker, git, tmux, the host kit or the live database: the runner
is a stub that records argv and answers from a table."""
import testenv  # noqa: F401  (first: the hermetic DB and data dirs)
import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "tools"))
import cutover_5e  # noqa: E402
import deploy  # noqa: E402
from cutover_5e import Cutover, CutoverError, RunLock, is_read_only  # noqa: E402

SHA = "a" * 40
VER = "aaaaaaa"
HEALTHY = json.dumps([{"State": {"Status": "running", "Health": {"Status": "healthy", "Log": []}}}])
OLD_ENV = "AFCLAUDE_HOST_REPO=/old/repo\nHOST_HOME=/home/x\nAFCLAUDE_BRIDGE_USER=x\nAFCLAUDE_DATA=/old/data\nAFCLAUDE_SCHEDULER=runner\n"
HOST_JSON = {"roots": [], "data": "", "data_dirs": [], "config_dirs": {}}


class Done:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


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
        self.handoff = json.dumps({"id": 3, "body": {"summary": "s", "notes": "n1"}})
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
                return Done(self.upstream + "\n")
            if sub[0] == "rev-parse":
                return Done(SHA + "\n")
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
            return Done("")
        if argv[:3] == ["claude", "auth", "status"]:
            return Done("", self.login_rc)
        if argv[:1] == ["tmux"] and "has-session" in argv:
            return Done("", self.tmux_rc)
        if argv[:1] == ["tmux"]:
            return Done("")
        if len(argv) == 1 and argv[0].endswith("host_exec.py"):
            return Done(json.dumps(self.t.host_json))
        if argv[:2] == ["docker", "compose"] and "run" in argv:
            self.t.on_oneoff(argv)
            if "handoff" in argv and "show" in argv:
                return Done(self.handoff)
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
            fh.write("AFCLAUDE_DATA=/old/data\nOTHER=1\n")
        self.new_data = os.path.join(self.tmp, "AFClaude-data")
        self.new_root = os.path.join(self.tmp, "AFClaude-work")
        self.rundir = os.path.join(self.tmp, "AFClaude-cutover")
        self.config_dir = os.path.join(self.new_root, ".claude-afclaude")
        self.host_json = {"roots": [self.ws, self.new_root], "data": self.old_data, "data_dirs": [self.new_data],
                          "config_dirs": {"afc": self.config_dir}}
        self.alerts, self.pushes, self.lines, self.slept = [], [], [], []
        self.fenced = False
        self.guard = self.kit = True
        self.interfaces = []
        self.live = []
        self.holds = []
        self.free = 50 * 1024 ** 3
        self.system_disk = False
        self.new_facts = None
        self.human = True
        self.tty = True
        self.said = "yes"
        self.fail_oneoff = lambda argv: 0
        self.projects = [{"name": "AFClaude", "path": self.old}, {"name": "Other", "path": self.other}]
        for p in (mock.patch.object(deploy, "ENV_FILE", self.env_file),
                  mock.patch.object(deploy, "mcp_enabled", return_value=False),
                  mock.patch.object(deploy, "name_prefix", return_value="afclaude")):
            p.start()
            self.addCleanup(p.stop)
        self.run = FakeRun(self)
        self.clock_t = [0.0]
        os.makedirs(self.rundir, exist_ok=True)

    def on_oneoff(self, argv):
        """What a one-off container does to the world (the stub's side effects)."""
        if "backup.py" in argv and "create" in argv:
            os.makedirs(os.path.join(self.rundir, "move"), exist_ok=True)
            with open(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"), "w") as fh:
                fh.write("x")
            if "--move" in argv:
                self.fenced = True
        if "unfence" in argv:
            self.fenced = False

    def write_rehearsal(self, commit=VER, streak=2):
        with open(os.path.join(self.rundir, "rehearsal.json"), "w") as fh:
            json.dump({"commit": commit, "streak": streak}, fh)

    def write_answers(self, **kw):
        doc = {"credentials": "carry", "selection_digest": "abc"}
        doc.update(kw)
        with open(os.path.join(self.rundir, "answers.json"), "w") as fh:
            json.dump(doc, fh)

    def make(self, apply=False, mode="cutover", run=None, **kw):
        outer = self

        class C(Cutover):
            def old_data(s):
                return outer.old_data

            def old_db_facts(s):
                return {"working_root": outer.ws, "paused": True, "task_managers": [], "projects": [dict(p) for p in outer.projects]}

            def new_db_facts(s):
                return outer.new_facts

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
                return list(outer.live)

            def worker_holds(s):
                return list(outer.holds)

            def ask_save(s, session):
                outer.saved = getattr(outer, "saved", []) + [session["tmux"]]

            def old_fenced(s):
                return outer.fenced

            def is_human_owner(s):
                return outer.human
        t = [0.0]

        def sleep(sec):
            self.slept.append(sec)
            t[0] += sec
        kw.setdefault("push", lambda text: self.pushes.append(text) or "ok")
        kw.setdefault("old_checkout", self.old)
        c = C(run or self.run, apply=apply, mode=mode, new_root=self.new_root, new_data=self.new_data, rundir=self.rundir,
              out=self.lines.append, alert=lambda s, b: self.alerts.append((s, b)),
              sleep=sleep, clock=lambda: t[0], now=lambda: datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc),
              environ={}, task_manager="tm-1", isatty=lambda: self.tty, ask=lambda p: self.said, **kw)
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
        self.assertTrue(is_read_only(["claude", "auth", "status"]))
        self.assertTrue(is_read_only(["tmux", "-S", "/s", "has-session", "-t", "=x"]))
        self.assertTrue(is_read_only(["docker", "ps", "-a"]))
        self.assertTrue(is_read_only([kit], {"SSH_ORIGINAL_COMMAND": "host-config get"}))
        self.assertTrue(is_read_only([kit], {"SSH_ORIGINAL_COMMAND": "kit-version"}))

    def test_what_it_may_not(self):
        kit = deploy.installed_kit_exec()
        for argv, env in ((["git", "-C", "/r", "checkout", "x"], None), (["git", "-C", "/r", "remote", "add", "o", "u"], None),
                          (["git", "clone", "a", "b"], None), (["git", "push"], None), (["claude", "auth", "login"], None),
                          (["claude", "-p", "x"], None), (["tmux", "new-session", "-d"], None), (["tmux", "kill-server"], None),
                          (["tmux", "has-session", "-t", "x"], None),               # the DEFAULT socket: never
                          ([kit], None), ([kit], {"SSH_ORIGINAL_COMMAND": "claude-restore afc 0"}),
                          (["docker", "compose", "run", "--rm", "x"], None), (["docker", "stop", "c"], None), (["rm", "-rf", "/"], None), ([], None)):
            self.assertFalse(is_read_only(argv, env), argv)

    def test_read_refuses_a_changing_command_and_the_runner_has_no_default(self):
        c = Cutover(mock.Mock(), apply=False)
        with self.assertRaises(ValueError):
            c.read(["git", "clone", "a", "b"])
        c.run.assert_not_called()
        with self.assertRaises(TypeError):
            Cutover()


class FoldersTest(Base):
    def test_derived_next_to_the_workspace_folder_never_baked_in(self):
        d, w, r = cutover_5e.derive_folders("/some/where/Workspace")
        self.assertEqual((d, w, r), ("/some/where/AFClaude-data", "/some/where/AFClaude-work", "/some/where/AFClaude-cutover"))
        c = self.make()
        c.new_root = c.new_data = c.rundir = ""
        c.derive()
        self.assertEqual(c.new_data, os.path.join(self.tmp, "AFClaude-data"))
        self.assertEqual(c.new_root, os.path.join(self.tmp, "AFClaude-work"))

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
        self.assertIn("backup.py create --move", t)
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

    def refused(self, needle, c=None):
        c = c or self.make()
        self.assertFalse(c.preflight(), self.text())
        self.assertIn(needle, " ".join(c.problems))

    def test_all_good(self):
        self.assertTrue(self.make().preflight(), self.text())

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
        self.refused("inside the old working folder", c)
        c = self.make()
        c.new_data = os.path.join(self.old_data, "new")
        self.refused("old data folder", c)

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

    def test_the_system_disk_is_refused(self):
        self.system_disk = True
        self.refused("system disk")

    def test_the_session_window_guard(self):
        self.guard = False
        self.refused("session-window start guard")

    def test_the_host_kit(self):
        self.kit = False
        self.refused("host kit")

    def test_host_json_must_list_every_new_folder_and_the_old_data(self):
        for key, val in (("roots", [self.ws]), ("data_dirs", []), ("config_dirs", {}), ("data", "/elsewhere")):
            self.host_json = {"roots": [self.ws, self.new_root], "data": self.old_data, "data_dirs": [self.new_data],
                              "config_dirs": {"afc": self.config_dir}}
            self.host_json[key] = val
            self.refused("host.json")
            self.problems_reset = True

    def test_the_default_host_conf_asks_the_kit_the_read_only_way(self):
        c = self.make()
        c.preflight()
        kits = [(a, kw) for a, kw in self.run.calls if len(a) == 1 and a[0].endswith("host_exec.py")]
        self.assertTrue(kits)
        self.assertEqual(kits[0][1]["env"]["SSH_ORIGINAL_COMMAND"], "host-config get")

    def test_a_stubbed_interface_not_merged_yet_is_named(self):
        self.interfaces = ["`backup.py restore --working-root`: not in this checkout yet (X5)"]
        self.refused("X5")

    def test_missing_interfaces_reads_this_checkout(self):
        c = Cutover(mock.Mock(), apply=False, old_checkout=self.old)
        self.assertEqual(len(c.missing_interfaces()), len(cutover_5e.INTERFACES))      # a bare folder has none of them
        c = Cutover(mock.Mock(), apply=False, old_checkout=HERE)
        for what, rel, needle, step in cutover_5e.INTERFACES:
            self.assertEqual(rel in ("setup_cli.py", "backup.py", "afclaude.py", "docker/install_host_bridge.sh"), True)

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
        self.write_answers(selection_digest=None, selection_file=os.path.join(self.tmp, "nope.json"))
        self.refused("is not a file")

    def test_the_dress_rehearsal_must_have_passed_twice_on_this_commit(self):
        os.unlink(os.path.join(self.rundir, "rehearsal.json"))
        self.refused("dress rehearsal")
        self.write_rehearsal(streak=1)
        self.refused("dress rehearsal")
        self.write_rehearsal(commit="bbbbbbb")
        self.refused("dress rehearsal")

    def test_a_rehearsal_needs_neither_sessions_answers_nor_a_rehearsal(self):
        os.unlink(os.path.join(self.rundir, "rehearsal.json"))
        os.unlink(os.path.join(self.rundir, "answers.json"))
        self.live = [{"session_id": "x", "kind": "review", "tmux": "t"}]
        self.assertTrue(self.make(mode="rehearse").preflight(), self.text())


class ApplyTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def apply(self, **kw):
        c = self.make(apply=True, **kw)
        rc = c.go(foreground=True)
        return c, rc

    def test_the_happy_path_in_order(self):
        c, rc = self.apply()
        self.assertEqual(rc, 0, self.text())
        order = ["backup.py create --move", "backup.py verify", "docker stop", "git clone --branch main ssh://remote/proj.git",
                 "backup.py restore", "afclaude.py setup --answers", "afclaude.py validate --part a", "tools/deploy.py",
                 "afclaude.py validate --part b"]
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

    def test_every_phase_runs_through_the_one_runner_with_the_right_sides(self):
        self.apply()
        move = [c for c in self.run.commands() if "backup.py create --move" in c][0]
        self.assertIn(os.path.join(self.old, "docker", "compose.services.yml"), move)
        self.assertIn("--destination " + self.new_data, move)
        self.assertIn("--undo-history take --with-claude", move)
        self.assertIn("--accept-selection abc", move)
        self.assertNotIn("--no-credentials", move)
        restore = [c for c in self.run.commands() if "backup.py restore" in c][0]
        self.assertIn(os.path.join(self.new_root, "AFClaude", "docker", "compose.services.yml"), restore)
        self.assertIn("--working-root " + self.new_root, restore)
        self.assertIn("--into /app/data", restore)
        env = [kw["env"] for a, kw in self.run.calls if "backup.py" in a and "restore" in a][0]
        self.assertEqual(env["AFCLAUDE_DATA"], self.new_data)
        self.assertEqual(env["AFCLAUDE_READERS"], "bridge")

    def test_no_credentials_and_a_selection_file_reach_the_move(self):
        sel = os.path.join(self.tmp, "sel.json")
        open(sel, "w").write("{}")
        self.write_answers(credentials="none", selection_digest=None, selection_file=sel)
        self.apply()
        move = [c for c in self.run.commands() if "backup.py create --move" in c][0]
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
        self.assertIn("-m venv " + os.path.join(self.new_root, "AFClaude", ".venv"), t)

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
        self.assertTrue(all(len(p) < 600 for p in self.pushes))

    def test_a_push_that_fails_is_noted_not_swallowed_and_does_not_stop_the_move(self):
        c = self.make(apply=True, push=lambda text: "push failed: down")
        self.assertEqual(c.go(foreground=True), 0)
        self.assertTrue(c.notes)
        self.assertIn("push failed", self.text())

    def test_the_continue_line_is_appended_to_each_task_managers_hand_off(self):
        self.new_facts = {"task_managers": ["sid-1", "sid-2"], "paused": True}
        self.apply()
        writes = [c for c in self.run.commands() if "tasks.py handoff write" in c]
        self.assertEqual(len(writes), 2)
        body = json.loads([a for a, _ in self.run.calls if "write" in a and "handoff" in a][0][-1])
        self.assertTrue(body["notes"].startswith("n1\n"))
        self.assertIn(self.new_root, body["notes"])
        self.assertIn("retired", body["notes"])
        self.assertIn("fenced", body["notes"])
        self.assertIn("do not use any old path", body["notes"])

    def test_a_hand_off_that_cannot_be_read_names_the_line_to_paste(self):
        self.new_facts = {"task_managers": ["sid-1"], "paused": True}
        self.run.handoff = "not json"
        c, rc = self.apply()
        self.assertEqual(rc, 1)
        self.assertIn("paste the line by hand", self.state()["failed"]["reason"])


class LoginTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_signed_in_goes_straight_on(self):
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 0)
        self.assertFalse(any("claude auth login" in p for p in self.pushes))

    def test_a_missing_login_pushes_the_line_and_polls_until_it_works(self):
        self.write_answers(credentials="none")
        answers = iter([1, 1, 1, 0, 0, 0])
        orig = self.run.__call__

        def run(argv, **kw):
            if argv[:3] == ["claude", "auth", "status"]:
                return Done("", next(answers))
            return orig(argv, **kw)
        c = self.make(apply=True, run=run)
        self.assertEqual(c.go(foreground=True), 0, self.text())
        line = [p for p in self.pushes if "claude auth login" in p][0]
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.config_dir} claude auth login", line)
        self.assertIn(cutover_5e.LOGIN_POLL, self.slept)

    def test_nobody_signing_in_for_24_hours_fails_with_the_documented_state(self):
        self.write_answers(credentials="none")
        self.run.login_rc = 1
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        f = self.state()["failed"]
        self.assertEqual(f["phase"], "login")
        self.assertIn("24 hours", f["reason"])
        self.assertTrue(any("Reminder" in p for p in self.pushes))      # one reminder
        self.assertEqual(sum("Reminder" in p for p in self.pushes), 1)

    def test_carried_credentials_that_do_not_work_are_a_failure_not_a_wait(self):
        self.run.login_rc = 1
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertIn("carried", self.state()["failed"]["reason"])


class FailureTest(Base):
    """Each phase's failure: recorded, alerted, pushed; before the fence the old install is paused with nothing moved, after it the
    old one stays fenced and the new one paused; the next step is named; nothing later runs."""

    def setUp(self):
        super().setUp()
        self.ready()

    def run_failing(self, needle, rc=1):
        self.run.fail = lambda cmd: rc if needle in cmd else 0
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
            self.assertFalse([c for c in self.run.commands() if later in c], later)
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
        cases = (("verify", "backup.py verify", "docker compose -f " + "quickview"), ("checkout", "git clone", "backup.py restore"),
                 ("restore", "backup.py restore", "afclaude.py setup"), ("setup", "afclaude.py setup", "afclaude.py validate"),
                 ("validate_a", "validate --part a", "deploy.py"), ("services_up", "deploy.py", "validate --part b"),
                 ("validate_b", "validate --part b", "tasks.py handoff"))
        for phase, needle, later in cases:
            with self.subTest(phase):
                for f in os.listdir(self.rundir):
                    p = os.path.join(self.rundir, f)
                    shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
                for d in (self.new_root, self.new_data):
                    shutil.rmtree(d, True)
                self.fenced = False
                self.alerts.clear()
                self.pushes.clear()
                self.run = FakeRun(self)
                self.ready()
                self.new_facts = {"task_managers": ["sid-1"], "paused": True}
                c, rc = self.run_failing(needle)
                self.assertEqual(rc, 1)
                f = self.check(phase, True, later if later != "docker compose -f quickview" else None)
                self.assertIn("fenced", f["state"])
                self.assertIn("paused", f["state"])
                self.assertIn("--continue-run", f["next_step"])
                self.assertIn("rollback", f["next_step"])

    def test_a_continue_line_failure_is_a_failure(self):
        self.new_facts = {"task_managers": ["sid-1"], "paused": True}
        c, rc = self.run_failing("tasks.py handoff write")
        self.assertEqual(rc, 1)
        self.check("continue_line", True, None)

    def test_a_ctrl_c_is_recorded_and_re_raised(self):
        orig = self.run.__call__

        def run(argv, **kw):
            if "backup.py" in argv and "restore" in argv:
                raise KeyboardInterrupt
            return orig(argv, **kw)
        c = self.make(apply=True, run=run)
        with self.assertRaises(KeyboardInterrupt):
            c.go(foreground=True)
        self.assertEqual(self.state()["failed"]["phase"], "restore")

    def test_an_exception_out_of_a_parser_is_recorded_not_raised(self):
        self.new_facts = {"task_managers": ["sid-1"], "paused": True}
        self.run.handoff = json.dumps({"id": 1, "body": ["x"]})
        c = self.make(apply=True)
        self.assertEqual(c.go(foreground=True), 1)
        self.assertEqual(self.state()["failed"]["phase"], "continue_line")

    def test_a_failed_rehearsal_is_not_fenced_and_resets_the_streak(self):
        self.write_rehearsal(streak=1)
        self.run.fail = lambda cmd: 1 if "backup.py restore" in cmd else 0
        c = self.make(apply=True, mode="rehearse")
        self.assertEqual(c.go(foreground=True), 1)
        self.assertFalse(self.state().get("fenced"))
        with open(os.path.join(self.rundir, "rehearsal.json")) as fh:
            self.assertEqual(json.load(fh)["streak"], 0)


class ContinueRunTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_continue_run_resumes_at_the_first_unfinished_phase(self):
        self.run.fail = lambda cmd: 1 if "backup.py restore" in cmd else 0
        self.make(apply=True).go(foreground=True)
        self.run = FakeRun(self)
        self.fenced = True
        self.alerts.clear()
        c = self.make(apply=True)
        self.assertEqual(c.go(continue_run=True, foreground=True), 0, self.text())
        cmds = self.run.commands()
        self.assertFalse([x for x in cmds if "backup.py create" in x or "backup.py verify" in x or "git clone" in x])
        self.assertTrue([x for x in cmds if "backup.py restore" in x])
        self.assertTrue(self.state()["finished"])
        self.assertNotIn("failed", self.state())

    def test_continue_run_needs_a_move_file(self):
        c = self.make(apply=True)
        self.assertEqual(c.go(continue_run=True, foreground=True), 1)
        self.assertIn("--continue-run needs", self.text())

    def test_a_new_run_while_the_old_install_is_fenced_by_an_unfinished_one_is_refused(self):
        self.run.fail = lambda cmd: 1 if "backup.py restore" in cmd else 0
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


class RollbackTest(Base):
    def setUp(self):
        super().setUp()
        self.ready()
        self.fenced = True
        self.new_facts = {"task_managers": [], "paused": True}
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump({"bundle": os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"), "fenced": True, "phases": {}}, fh)
        os.makedirs(os.path.join(self.rundir, "move"), exist_ok=True)
        open(os.path.join(self.rundir, "move", "afclaude-move-1.tar.gz.enc"), "w").close()
        with open(os.path.join(self.rundir, "move.pw"), "w") as fh:
            fh.write("secret")
        os.makedirs(os.path.join(self.new_root, "AFClaude"))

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
        self.new_facts = {"task_managers": [], "paused": False}
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("was resumed", self.text())
        self.assertEqual(self.run.changing(), [])

    def test_refused_when_the_state_says_resumed(self):
        with open(os.path.join(self.rundir, "state.json")) as fh:
            st = json.load(fh)
        st["resumed"] = True
        with open(os.path.join(self.rundir, "state.json"), "w") as fh:
            json.dump(st, fh)
        self.assertEqual(self.make().rollback(), 1)
        self.assertIn("was resumed", self.text())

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
        os.makedirs(os.path.join(self.new_root, "AFClaude"))
        self.assertEqual(self.make(apply=True).clean(), 0)
        self.assertEqual(os.listdir(self.new_data), ["bridge"])
        self.assertEqual(os.listdir(self.new_root), [])

    def test_clean_refused_after_the_new_install_was_resumed(self):
        self.new_facts = {"task_managers": [], "paused": False}
        os.makedirs(os.path.join(self.new_root, "AFClaude"))
        self.assertEqual(self.make(apply=True).clean(), 1)
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "AFClaude")))

    def test_a_dry_run_clean_changes_nothing(self):
        os.makedirs(os.path.join(self.new_root, "AFClaude"))
        self.assertEqual(self.make().clean(), 0)
        self.assertTrue(os.path.isdir(os.path.join(self.new_root, "AFClaude")))


class RehearseTest(Base):
    def test_a_rehearsal_makes_a_plain_copy_never_fences_and_wipes_the_targets(self):
        os.makedirs(os.path.join(self.new_data, "bridge"))
        c = self.make(apply=True, mode="rehearse")
        self.assertEqual(c.go(foreground=True), 0, self.text())
        t = "\n".join(self.run.commands())
        self.assertIn("backup.py create --out /cutover/move --with-wal-archive", t)
        self.assertNotIn("--move", t)
        self.assertNotIn("password", t)
        self.assertNotIn("--password-file", t)
        self.assertNotIn("deploy.py", t)
        self.assertNotIn("docker stop", t)
        self.assertNotIn("--part b", t)
        self.assertFalse(self.fenced)
        self.assertEqual(os.listdir(self.new_data), ["bridge"])
        self.assertEqual(os.listdir(self.new_root), [])
        self.assertFalse(os.path.exists(os.path.join(self.rundir, "move.pw")))
        phases = self.state()["phases"]
        self.assertNotIn("sessions_end", phases)
        self.assertNotIn("old_down", phases)

    def test_the_streak_counts_runs_on_one_commit(self):
        for want in (1, 2):
            self.run = FakeRun(self)
            c = self.make(apply=True, mode="rehearse")
            self.assertEqual(c.go(foreground=True), 0, self.text())
            with open(os.path.join(self.rundir, "rehearsal.json")) as fh:
                self.assertEqual(json.load(fh)["streak"], want)
            shutil.rmtree(self.new_root, True)
            os.unlink(os.path.join(self.rundir, "state.json"))
            shutil.rmtree(os.path.join(self.rundir, "move"))

    def test_a_dry_run_rehearsal_prints_and_runs_nothing_that_changes(self):
        self.run.strict = True
        self.assertEqual(self.make(mode="rehearse").go(), 0, self.text())
        self.assertIn("rehearsal: no session end", self.text())


class DefaultsTest(Base):
    def test_the_default_worker_hold_reader_names_the_agents(self):
        import worker_hold
        d = worker_hold.hold_dir(os.path.join(self.old_data, "afclaude.db"))
        worker_hold.hold(d, ["agent-7"])
        c = Cutover(mock.Mock(), apply=False, old_checkout=self.old)
        with mock.patch.object(Cutover, "old_data", return_value=self.old_data):
            self.assertEqual(c.worker_holds(), ["agent-7"])

    def test_db_facts_reads_a_database_read_only(self):
        import sqlite3
        db = os.path.join(self.tmp, "x.db")
        conn = sqlite3.connect(db)
        conn.executescript("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT); CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, rank INTEGER, path TEXT);"
                           "CREATE TABLE driven_sessions (session_id TEXT, kind TEXT, ended_at TEXT);"
                           "INSERT INTO settings VALUES ('working_root', '\"/w\"'), ('automation_paused', 'false');"
                           "INSERT INTO projects VALUES (1, 'P', 1, '/p'), (2, 'Q', 2, NULL);"
                           "INSERT INTO driven_sessions VALUES ('s1', 'task-manager', NULL), ('s2', 'task-manager', 'x'), ('s3', 'review', NULL);")
        conn.commit()
        conn.close()
        f = cutover_5e.db_facts(db)
        self.assertEqual(f, {"working_root": "/w", "projects": [{"name": "P", "path": "/p"}], "task_managers": ["s1"], "paused": False})


class MainTest(Base):
    def test_plan_prints_the_folders_and_the_install_line_and_saves_the_answers(self):
        buf = io.StringIO()
        with mock.patch.object(Cutover, "old_db_facts", return_value={"working_root": self.ws, "projects": [], "task_managers": [], "paused": True}), \
                mock.patch.object(Cutover, "old_data", return_value=self.old_data), contextlib.redirect_stdout(buf):
            rc = cutover_5e.main(["plan", "--save", "--credentials", "none", "--selection-digest", "dd"])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("AFClaude-data", text)
        self.assertIn("--add-data", text)
        self.assertIn("--add-config-dir afc=", text)
        with open(os.path.join(self.tmp, "AFClaude-cutover", "answers.json")) as fh:
            self.assertEqual(json.load(fh), {"credentials": "none", "selection_digest": "dd"})
        shutil.rmtree(os.path.join(self.tmp, "AFClaude-cutover"), True)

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


if __name__ == "__main__":
    unittest.main()
