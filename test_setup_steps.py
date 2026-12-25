#!/usr/bin/env python3
"""Tests for `afclaude setup` after the data folder (setup_steps.py, setupstate.py, plans.py, the actions install.setup_step and
install.working_root, the launch gate; phase 5d step X3 of docs/phase5d_plan.md §5; D-187, D-180, D-398, D-229, D-195, D-173,
D-296, D-338, D-031, D-235). The host kit is test_claudehome's stub over temporary directories, the host checks a scripted
list; no real login, no container, no host call, nothing signalled:

  a full new-install run to "ready, paused"; every step refusing to skip ahead (in the runner and in the action); an empty
  root answer refused; the restore branch asking for the root (the old one for reference only); an interrupted setup resumed;
  the printed host.json line (never written here); the gate on launches, and the live install (the legacy root, no
  setup_state) running unchanged.

    .venv/bin/python -m unittest test_setup_steps
"""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import json
import os
import shutil
import tempfile
import unittest
from typing import Any
from unittest import mock

import actions
import hostcheck
import plans
import setup_cli
import setup_steps
import setupstate
import store
import workroot
from test_claudehome import ApplyStub, GUARD_BASH, GUARD_EDIT, owner_settings
from test_export import put


def outcomes(**status: str) -> list[hostcheck.Outcome]:
    return [hostcheck.Outcome(n, True, status.get(n, "ok"), f"{n} detail", f"fix {n}" if status.get(n) == "fail" else "", 1, "8")
            for n in setup_steps.HOST_CHECKS]


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="afclaude-setup-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "workroot")
        self.cdir = os.path.join(self.root, ".claude-afclaude")
        self.owner = os.path.join(self.tmp, "owner-root")
        os.makedirs(self.root)
        put(f"{self.owner}/.claude/settings.json", json.dumps(owner_settings()).replace("{base}", self.owner))
        put(f"{self.owner}/.claude/hooks/guard-destructive-bash.sh", GUARD_BASH)
        put(f"{self.owner}/.claude/hooks/guard-sensitive-edit.sh", GUARD_EDIT)
        self.db = os.path.join(self.tmp, "data", "afclaude.db")
        os.makedirs(os.path.dirname(self.db))
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)
        self.kit = ApplyStub(self.cdir, self.root, self.owner)
        self.kit.status = (1, json.dumps({"loggedIn": False}))
        self.prompts: list[str] = []
        self.said: list[str] = []
        self.answers: list[str] = []
        self.machine = False
        self.check_result = outcomes()
        self.slept = 0

    def logged_in(self) -> None:
        self.kit.status = (0, json.dumps({"loggedIn": True, "authMethod": "claude.ai", "configDirectory": self.cdir}))

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"unscripted question: {prompt}")
        a = self.answers.pop(0)
        if callable(a):
            return str(a())
        return a

    def sleep(self, s: float) -> None:
        self.slept += 1
        self.logged_in()                    # the owner signs in while the setup waits

    def env(self, **kw: Any) -> setup_steps.Env:
        d: dict[str, Any] = dict(conn=self.conn, kit=self.kit, actor="cli", ask=self.ask, out=self.said.append,
                                 checks=lambda c, names: self.check_result, machine_registered=lambda c: self.machine,
                                 sleep=self.sleep, login_poll=0.0, repo_dir=lambda: "/srv/afclaude")
        d.update(kw)
        return setup_steps.Env(**d)

    def state(self) -> dict[str, Any]:
        return actions.setup_state(self.conn)

    def setting(self, k: str) -> Any:
        return actions.get_setting(self.conn, k)

    def new_install_answers(self) -> list[Any]:
        def register() -> str:
            self.machine = True
            return "done"
        return [self.root, "", "team", "yes", register, ""]


class FullRun(Fixture):
    def test_a_new_install_reaches_ready_paused(self) -> None:
        self.answers = self.new_install_answers()
        self.assertEqual(setup_steps.run(self.env()), 0)
        rec = self.state()
        self.assertTrue(setupstate.finished(rec))
        self.assertEqual(rec["mode"], "new")
        self.assertEqual(list(rec["steps"]), list(setupstate.STEPS))
        self.assertEqual((self.setting("working_root"), self.setting("working_root_origin"), self.setting("claude_config_mode"),
                          self.setting("claude_plan")), (self.root, "setup", "separate", "team"))
        self.assertTrue(self.setting("automation_paused"))               # ready, paused
        self.assertEqual(self.setting("window_tz"), "Europe/Berlin")      # D-031: kept
        rec_cfg = actions.claude_config_record(self.conn)
        self.assertEqual(rec_cfg["config_dir"], self.cdir)
        self.assertEqual(self.slept, 1)                                   # it waited for the sign-in once
        self.assertTrue(any(f"CLAUDE_CONFIG_DIR={self.cdir} claude auth login" in s for s in self.said))
        self.assertEqual(self.prompts[0].split(" (")[0], "Working folder on this host")
        self.assertTrue(any("Team" in s and "weekly limit" in s for s in self.said))   # the plan's defaults are shown
        # each step is one audited action
        n = self.conn.execute("SELECT count(*) FROM audit_log WHERE action='install.setup_step'").fetchone()[0]
        self.assertEqual(n, len(setupstate.STEPS))
        # a finished setup lifts the gate: the real launch plan answers
        place = testenv.real_launch_plan(self.conn, None, None)
        self.assertEqual((place.root, place.config_dir), (self.root, self.cdir))
        self.assertEqual(setup_steps.run(self.env()), 0)                  # again: nothing to do, nothing asked
        self.assertEqual(self.answers, [])

    def test_the_checkout_inside_the_working_folder_is_accepted(self) -> None:
        """D-396: the checkout is <working folder>/AFClaude, the data folder a sibling of the working folder."""
        checkout = os.path.join(self.root, "AFClaude")
        conf = {**self.kit.host_config(), "repo": checkout, "data": os.path.join(self.tmp, "data")}
        with mock.patch.object(self.kit, "host_config", lambda: conf):
            self.answers = self.new_install_answers()
            self.assertEqual(setup_steps.run(self.env(repo_dir=lambda: checkout)), 0)
        self.assertTrue(setupstate.finished(self.state()))
        self.assertEqual(self.setting("working_root"), self.root)
        self.assertFalse([s for s in self.said if s.startswith("refused")])

    def test_a_working_folder_that_is_the_checkout_or_in_it_or_holds_the_data_is_refused(self) -> None:
        for conf in ({"repo": self.root, "data": "/d"}, {"repo": self.tmp, "data": "/d"},
                     {"repo": os.path.join(self.root, "AFClaude"), "data": os.path.join(self.root, "AFClaude", "data")}):
            with self.subTest(conf=conf), mock.patch.object(self.kit, "host_config", lambda: {"roots": [], **conf}):
                self.answers = [self.root] * setup_steps.MAX_TRIES
                with self.assertRaises(setup_steps.StepError):
                    setup_steps.step_working_root(self.env())
                self.assertIsNone(self.setting("working_root"))

    def test_host_json_is_not_written_here_the_line_is_printed_and_waited_on(self) -> None:
        self.kit.listed = False
        self.new_install_answers()
        answers = self.new_install_answers()
        answers.insert(3, lambda: setattr(self.kit, "listed", True) or "")      # the owner runs the line, presses Enter
        self.answers = answers
        setup_steps.run(self.env())
        line = [s for s in self.said if "install_host_bridge.sh" in s]
        self.assertEqual(len(line), 1)
        self.assertIn(f"--root {self.root}", line[0])
        self.assertIn(f"--claude-config-dir {self.cdir}", line[0])
        self.assertIn("D-338", line[0])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "host.json")))
        self.assertTrue(setupstate.finished(self.state()))

    def test_host_json_never_listing_the_dir_stops_the_step(self) -> None:
        self.kit.listed = False
        self.answers = [self.root, "", "team", "", "", ""]
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run(self.env())
        self.assertIn("host.json still does not list", str(cm.exception))
        self.assertEqual(setupstate.next_step(self.state()), "provision")

    def test_shared_mode_in_a_new_root_is_offered_and_provisions_nothing(self) -> None:
        """X7 lifted the refusal: the kit hands ka_resume.sh the host.json root of the cwd as its trust root, and the provision
        step requires the working root in host.json, so a launch in the new root is trusted without a kit change."""
        def register() -> str:
            self.machine = True
            return "done"
        self.answers = [self.root, "shared", "team", register, ""]
        self.assertEqual(setup_steps.run(self.env()), 0)
        self.assertTrue(setupstate.finished(self.state()))
        self.assertEqual((self.setting("working_root"), self.setting("working_root_origin"), self.setting("claude_config_mode")),
                         (self.root, "setup", "shared"))
        self.assertIsNone(actions.claude_config_record(self.conn))            # nothing provisioned in shared mode
        place = testenv.real_launch_plan(self.conn, None, None)
        self.assertEqual((place.root, place.config_dir, place.config_arg), (self.root, workroot.DEFAULT_DIR, None))
        self.assertTrue(any("marks its folder trusted" in s for s in self.said))

    def test_shared_mode_needs_the_root_in_host_json(self) -> None:
        self.kit.roots = [self.owner]                                          # host.json does not list the new root yet
        self.answers = [self.root, "shared", "team", "", "", ""]
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run(self.env())
        self.assertIn("host.json still does not list the working folder", str(cm.exception))
        line = [s for s in self.said if "install_host_bridge.sh" in s]
        self.assertTrue(line and f"--claude-config-dir {self.cdir}" not in line[0] and f"--root {self.root}" in line[0])

    def test_a_login_that_never_comes_stops_at_the_login(self) -> None:
        self.answers = [self.root, "", "team"]
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run(self.env(login_timeout=0.0, sleep=lambda s: None))
        self.assertIn("no login", str(cm.exception))
        self.assertEqual(setupstate.next_step(self.state()), "login")


class Order(Fixture):
    def test_no_step_skips_ahead(self) -> None:
        env = self.env()
        setup_steps.begin(env)
        for name in setup_steps.STEP_FUNCS:
            if name == "host_checks":
                continue
            with self.assertRaises(setup_steps.StepError, msg=name) as cm:
                setup_steps.run_step(env, name)
            self.assertIn("host_checks", str(cm.exception))
        self.assertEqual(self.prompts, [])                                # nothing was asked, nothing was done
        self.assertIsNone(self.setting("working_root"))
        self.assertEqual(list(self.state()["steps"]), ["data_dir", "install_mode"])

    def test_the_action_refuses_too(self) -> None:
        setup_steps.begin(self.env())
        for step in ("working_root", "finish", "trust"):
            with self.assertRaises(ValueError) as cm:
                actions.perform(self.conn, "install.setup_step", {"step": step}, actor="cli", via="cli")
            self.assertIn("host_checks", str(cm.exception))
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "install.setup_step", {"step": "nonsense"}, actor="cli", via="cli")
        with self.assertRaises(ValueError):                                # a step is not done twice
            actions.perform(self.conn, "install.setup_step", {"step": "data_dir"}, actor="cli", via="cli")
        with self.assertRaises(ValueError):                                # install_mode needs a mode
            fresh = self.state()
            setupstate.add_step({**fresh, "steps": {"data_dir": fresh["steps"]["data_dir"]}}, "install_mode", {}, "t")

    def test_a_failed_host_check_stops_there(self) -> None:
        self.check_result = outcomes(tmux="fail")
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run(self.env())
        self.assertIn("fix tmux", str(cm.exception))
        self.assertEqual(setupstate.next_step(self.state()), "host_checks")
        self.assertEqual(self.prompts, [])
        self.check_result = outcomes()                                     # fixed: the same run goes on
        self.answers = self.new_install_answers()
        setup_steps.run(self.env())
        self.assertTrue(setupstate.finished(self.state()))

    def test_a_skipped_check_is_not_a_pass(self) -> None:
        self.check_result = outcomes(clock="skip")
        with self.assertRaises(setup_steps.StepError):
            setup_steps.run(self.env())


class WorkingRoot(Fixture):
    def run_to_root(self) -> None:
        env = self.env()
        setup_steps.begin(env)
        setup_steps.run_step(env, "host_checks")

    def test_an_empty_answer_is_refused_and_nothing_is_set(self) -> None:
        self.run_to_root()
        self.answers = ["", "   ", ""]
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run_step(self.env(), "working_root")
        self.assertIn("no valid answer", str(cm.exception))
        self.assertEqual(sum("empty answer is refused" in s for s in self.said), 3)
        self.assertIsNone(self.setting("working_root"))
        self.assertNotIn("working_root", self.state()["steps"])
        self.assertNotIn("[", self.prompts[0].split(":")[0])             # no prefilled path in the question

    def test_bad_roots_are_refused_then_a_good_one_taken(self) -> None:
        self.run_to_root()
        home = os.path.expanduser("~")
        self.answers = ["relative/dir", "/", self.tmp, os.path.join(self.owner, "sub"), self.root]
        # the owner's root is listed in host.json: a root inside it is refused, one that holds it too
        with self.assertRaises(setup_steps.StepError):
            setup_steps.run_step(self.env(), "working_root")
        self.assertEqual(len([s for s in self.said if s.startswith("refused")]), 3)
        self.answers = [self.tmp, os.path.join(self.owner, "sub"), self.root]
        self.said.clear()
        setup_steps.run_step(self.env(), "working_root")
        self.assertEqual([s.startswith("refused") for s in self.said].count(True), 2)
        self.assertTrue(any("hold" in s or "inside" in s for s in self.said))
        self.assertEqual(self.setting("working_root"), self.root)
        self.assertNotEqual(home, self.root)

    def test_the_restore_branch_asks_and_shows_the_old_root_for_reference(self) -> None:
        old = "/srv/old-host/work"
        store.set_meta(self.conn, "restored_from", json.dumps({"install_id": "x"}))
        store.put_setting(self.conn, "working_root", old, "cli")
        store.put_setting(self.conn, "working_root_origin", "setup", "cli")
        self.conn.commit()
        self.run_to_root()
        self.assertEqual(self.state()["mode"], "restore")
        self.answers = [self.root]
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run_step(self.env(), "working_root")
        self.assertIn("path-map restore", str(cm.exception))               # another root than the backup's: X5
        self.assertTrue(any(old in s and "reference only" in s for s in self.said))
        self.assertEqual(self.setting("working_root"), old)               # unchanged
        self.assertEqual(len(self.prompts), 1)                            # asked, not prefilled

    def test_the_restore_branch_of_a_database_without_a_root_sets_origin_restore(self) -> None:
        store.set_meta(self.conn, "restored_from", json.dumps({"install_id": "x"}))
        self.conn.commit()
        self.run_to_root()
        self.answers = [self.root]
        setup_steps.run_step(self.env(), "working_root")
        self.assertEqual((self.setting("working_root"), self.setting("working_root_origin")), (self.root, "restore"))

    def test_the_root_action_is_audited_and_idempotent(self) -> None:
        for _ in range(2):
            actions.perform(self.conn, "install.working_root", {"root": self.root, "origin": "setup"}, actor="cli", via="cli")
        rows = self.conn.execute("SELECT actor, via FROM audit_log WHERE action='install.working_root'").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("cli", "cli")])          # the second call changed nothing: no audit row
        self.assertEqual((self.setting("working_root"), self.setting("working_root_origin")), (self.root, "setup"))
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "install.working_root", {"root": self.root, "origin": "legacy"}, actor="cli", via="cli")

    def test_a_root_the_setup_cannot_replace(self) -> None:
        self.conn.execute("DELETE FROM settings WHERE key IN ('working_root', 'working_root_origin')")
        actions.perform(self.conn, "install.legacy_root", {"root": self.owner}, actor="cli", via="cli")
        with self.assertRaises(actions.Conflict):
            actions.perform(self.conn, "install.working_root", {"root": self.root, "origin": "setup"}, actor="cli", via="cli")


class Resume(Fixture):
    def test_an_interrupted_setup_resumes_where_it_stopped(self) -> None:
        self.answers = [self.root, "", "team"]
        with self.assertRaises(setup_steps.StepError):
            setup_steps.run(self.env(login_timeout=0.0, sleep=lambda s: None))     # stops at the login
        done = [s for s in setupstate.STEPS if s in self.state()["steps"]]
        self.assertEqual(done[-1], "provision")
        self.assertEqual(self.answers, [])
        # the gate holds meanwhile: a root is set but the setup is unfinished
        with self.assertRaises(workroot.SetupUnfinished) as cm:
            testenv.real_launch_plan(self.conn, None, None)
        self.assertIn("next step: login", str(cm.exception))
        # the owner signed in; a new process runs the setup again: no question about root, mode or plan
        self.logged_in()
        self.prompts.clear()
        self.said.clear()
        self.answers = ["yes", lambda: (setattr(self, "machine", True), "done")[1], ""]
        setup_steps.run(self.env())
        self.assertTrue(any(s.startswith("Resuming the setup: done so far: host_checks, working_root") for s in self.said))
        self.assertFalse(any("Working folder" in p or "Claude plan" in p for p in self.prompts))
        self.assertTrue(setupstate.finished(self.state()))
        testenv.real_launch_plan(self.conn, None, None)

    def test_a_refused_permission_keeps_the_trust_step_open(self) -> None:
        self.logged_in()
        self.answers = [self.root, "", "team", "no", "no", "no"]
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run(self.env())
        self.assertIn("not accepted", str(cm.exception))
        self.assertEqual(setupstate.next_step(self.state()), "trust")

    def test_a_state_of_another_epoch_is_not_this_installs(self) -> None:
        setup_steps.begin(self.env())
        raw = store.get_meta(self.conn, setupstate.META_KEY)
        iid = store.get_meta(self.conn, "install_id")
        self.assertEqual(len(setupstate.parse(raw, iid, 0)["steps"]), 2)
        self.assertEqual(setupstate.parse(raw, iid, 1)["steps"], {})      # a restore bumped the epoch: start again
        self.assertEqual(setupstate.parse(raw, "another", 0)["steps"], {})
        with self.assertRaises(setupstate.SetupStateError):
            setupstate.parse("{not json", iid, 0)
        bad = json.loads(raw)
        bad["steps"] = {"finish": {"at": "t", "detail": {}}}
        with self.assertRaises(setupstate.SetupStateError):
            setupstate.parse(json.dumps(bad), iid, 0)


class Gate(Fixture):
    def test_no_root_no_session(self) -> None:
        with self.assertRaises(workroot.WorkingRootUnset):
            testenv.real_launch_plan(self.conn, None, None)

    def test_the_live_install_runs_unchanged(self) -> None:
        # the legacy root, claude_config_mode shared, no setup_state: what this install has (X1's deploy step)
        actions.perform(self.conn, "install.legacy_root", {"root": self.owner}, actor="cli", via="cli")
        self.assertIsNone(store.get_meta(self.conn, setupstate.META_KEY))
        place = testenv.real_launch_plan(self.conn, None, os.path.join(self.owner, "proj"))
        self.assertEqual((place.root, place.config_dir), (self.owner, workroot.DEFAULT_DIR))
        self.assertIsNone(setupstate.gate(self.state(), "legacy"))
        # `afclaude setup` on it is not asked to change the root: the legacy root is refused as a setup answer
        with self.assertRaises(actions.Conflict):
            actions.perform(self.conn, "install.working_root", {"root": self.root, "origin": "setup"}, actor="cli", via="cli")
        self.assertEqual(self.setting("working_root"), self.owner)

    def test_a_damaged_record_does_not_block_a_legacy_install(self) -> None:
        actions.perform(self.conn, "install.legacy_root", {"root": self.owner}, actor="cli", via="cli")
        store.set_meta(self.conn, setupstate.META_KEY, "{garbage")
        store.set_meta(self.conn, "install_epoch", "not-a-number")
        testenv.real_launch_plan(self.conn, None, None)                    # no record read for the legacy origin

    def test_the_setup_refuses_a_legacy_install_before_any_write(self) -> None:
        actions.perform(self.conn, "install.legacy_root", {"root": self.owner}, actor="cli", via="cli")
        with self.assertRaises(setup_steps.StepError) as cm:
            setup_steps.run(self.env())
        self.assertIn("predates the setup", str(cm.exception))
        self.assertIsNone(store.get_meta(self.conn, setupstate.META_KEY))
        self.assertEqual(self.prompts, [])

    def test_only_the_owner_runs_the_setup_actions(self) -> None:
        import permissions
        sid = "abcdef01-0000-4000-8000-000000000001"
        for actor in ("runner:keepalive", f"task-manager:{sid}", f"agent:{sid}"):
            for name, params in (("install.setup_step", {"step": "data_dir"}),
                                 ("install.working_root", {"root": self.root, "origin": "setup"})):
                v = permissions.check(self.conn, name, params, actor, sid)
                self.assertNotEqual(v.outcome, "allowed", f"{actor} {name}")
        self.assertIs(permissions.MATRIX["install.setup_step"], permissions.OWNER)
        self.assertIs(permissions.MATRIX["install.working_root"], permissions.OWNER)

    def test_a_root_without_a_finished_setup_starts_nothing(self) -> None:
        actions.perform(self.conn, "install.working_root", {"root": self.root, "origin": "setup"}, actor="cli", via="cli")
        with self.assertRaises(workroot.SetupUnfinished) as cm:
            testenv.real_launch_plan(self.conn, None, None)
        self.assertIn("data_dir", str(cm.exception))


class Pieces(Fixture):
    def test_the_plan_table(self) -> None:
        self.assertEqual(set(plans.CHOICES), set(actions.CLAUDE_PLANS) - {actions.CLAUDE_PLAN_UNSET})
        for p in plans.CHOICES:
            d = plans.defaults(p)
            self.assertGreater(d.session_hours, 0)
            self.assertTrue(d.models)
            self.assertIn(d.label, plans.describe(p))
        with self.assertRaises(ValueError):
            plans.defaults("unset")
        with self.assertRaises(ValueError):
            plans.defaults("platinum")

    def test_plan_and_time_zone_refuse_bad_answers(self) -> None:
        env = self.env()
        self.answers = ["unset", "platinum", "pro"]
        self.assertEqual(setup_steps.step_claude_plan(env)["plan"], "pro")
        self.assertEqual(sum(s.startswith("refused") for s in self.said), 2)
        self.said.clear()
        self.answers = ["Mars/Olympus", "Europe/London"]
        self.assertEqual(setup_steps.step_time_zone(env)["tz"], "Europe/London")
        self.assertEqual(self.setting("window_tz"), "Europe/London")
        self.assertEqual(sum(s.startswith("refused") for s in self.said), 1)
        self.answers = ["maybe", "separate"]
        self.assertEqual(setup_steps.step_config_mode(env)["mode"], "separate")

    def test_the_machine_step_needs_a_registration_for_done(self) -> None:
        self.answers = ["done", "later"]
        d = setup_steps.step_machine(self.env())
        self.assertEqual(d, {"registered": False, "deferred": True})
        self.assertTrue(any("register-host" in s and "/srv/afclaude" in s for s in self.said))
        self.assertTrue(any(s.startswith("refused") for s in self.said))
        self.machine = True
        self.assertEqual(setup_steps.step_machine(self.env()), {"registered": True})
        self.assertFalse(setup_steps.machine_registered(self.conn))        # the real check: no machine user in this database

    def test_the_install_line_keeps_the_roots_in_order(self) -> None:
        conf = {"roots": ["/a", "/b"], "data": "/d"}
        self.assertEqual(setup_steps.install_line("/w", "/w/.claude-afclaude", conf),
                         "docker/install_host_bridge.sh --root /a --root /b --root /w --data /d --claude-config-dir /w/.claude-afclaude")
        self.assertNotIn("claude-config-dir", setup_steps.install_line("/b", None, conf))

    def test_setup_cli_in_the_container(self) -> None:
        with self.assertRaises(setup_cli.SetupError) as cm:
            setup_cli.run_install(db=os.path.join(self.tmp, "nothing.db"))
        self.assertIn("on the host first", str(cm.exception))
        self.answers = [""]
        self.check_result = outcomes(bridge="fail")
        with self.assertRaises(setup_cli.SetupError) as cm2:
            setup_cli.run_install(self.ask, self.said.append, db=self.db, kit=self.kit, checks=lambda c, n: self.check_result,
                                  repo_dir=lambda: "/srv/afclaude")
        self.assertIn("host checks did not pass", str(cm2.exception))
        self.assertEqual(setupstate.next_step(setupstate.parse(
            store.get_meta(store.connect(self.db), setupstate.META_KEY), store.get_meta(self.conn, "install_id"), 0)), "host_checks")


if __name__ == "__main__":
    unittest.main()
