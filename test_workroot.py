#!/usr/bin/env python3
"""Tests for phase 5d X1 (docs/phase5d_plan.md §3.1): the working-root settings and their refusals, the launch plan,
the legacy-root deploy step, the config dir through ka_resume.sh (env -i, trust), keepalive.fire (no start while no
root, the row's config_dir and cwd), the host kit's --config-dir check, the readers over two config dirs, and a test
that lists every ka_resume.sh call site so none misses the config dir.

    python3 -m unittest test_workroot
"""
import ast
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import testenv
import actions
import afclaude_config
import host
import hostcheck
import keepalive as ka
import store
import txsource
import setupstate
import workroot
from test_host_kit import good_config, load_he, write_json
from test_txsource import StubKit

HERE = os.path.dirname(os.path.abspath(__file__))
SID = "abcdef01-0000-4000-8000-000000000001"
SID2 = "abcdef02-0000-4000-8000-000000000002"


class DB(unittest.TestCase):
    """A fresh DB per test (no settings or rows of another module), the real launch plan in place."""

    def setUp(self):
        testenv.fresh_db(self)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        p = mock.patch.object(actions, "launch_plan", testenv.real_launch_plan)
        p.start()
        self.addCleanup(p.stop)
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="workroot-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def identity(self, **values):
        """The machine identity file (afclaude_config.CONFIG_FILE) with `values`, for the length of the test."""
        path = os.path.join(self.tmp, "identity.json")
        with open(path, "w") as fh:
            json.dump(values, fh)
        patcher = mock.patch.object(afclaude_config, "CONFIG_FILE", path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def do(self, name, **params):
        return actions.perform(self.conn, name, params, actor="cli", via="cli")

    def setting(self, key):
        return actions.get_setting(self.conn, key)

    def setup_done(self):
        """The setup of this install is finished (5d X3: a root the setup chose starts no session before): every step recorded."""
        for step in setupstate.STEPS:
            self.do("install.setup_step", step=step, detail={"mode": "new"} if step == "install_mode" else {})


class CheckRoot(unittest.TestCase):
    """The refusals of workroot.check_root, one by one."""

    def refused(self, value, why, **facts):
        with self.assertRaisesRegex(ValueError, why):
            workroot.check_root(value, **facts)

    def test_a_good_root_passes_unchanged(self):
        self.assertEqual(workroot.check_root("/srv/afclaude-root", home_dirs=["/home/me"], data_dirs=["/srv/data"],
                                             other_roots=["/srv/shared"]), "/srv/afclaude-root")

    def test_every_refusal(self):
        self.refused(None, "absolute path")
        self.refused("", "absolute path")
        self.refused("   ", "absolute path")
        self.refused("relative/root", "absolute")
        self.refused("~/work", r"a `~` is not expanded")
        self.refused("/srv/a/../b", "normalised")
        self.refused("/srv/a/", "normalised")
        self.refused("/srv//a", "normalised")
        self.refused("/srv/./a", "normalised")
        self.refused("/", "must not be `/`")
        self.refused("/srv/a\nb", "control characters")
        self.refused("/home/me", "home directory", home_dirs=["/home/me"])
        self.refused("/home/other", "home directory")                       # the pattern: /home/<one name>
        self.refused("/root", "home directory")
        self.refused("/srv/data", "data directory", data_dirs=["/srv/data"])
        self.refused("/srv/data/sub/root", "data directory", data_dirs=["/srv/data"])
        self.refused("/srv/shared/new", "another configured root", other_roots=["/srv/shared"])
        self.refused("/srv/shared", "another configured root", other_roots=["/srv/shared"])

    def test_a_sibling_with_a_common_prefix_is_not_inside(self):
        self.assertEqual(workroot.check_root("/srv/data2", data_dirs=["/srv/data"]), "/srv/data2")
        self.assertEqual(workroot.check_root("/srv/shared-new", other_roots=["/srv/shared"]), "/srv/shared-new")


class Settings(DB):
    def test_defaults(self):
        self.assertIsNone(self.setting("working_root"))             # no default (D-187)
        self.assertIsNone(self.setting("working_root_origin"))
        self.assertEqual(self.setting("claude_config_mode"), "separate")
        self.assertEqual(self.setting("claude_transcript_retention_days"), 90)
        self.assertIs(self.setting("owner_session_continuation"), True)
        for k in ("working_root", "working_root_origin", "claude_config_mode", "claude_transcript_retention_days",
                  "owner_session_continuation", "claude_plan"):
            self.assertEqual(actions.SETTINGS[k].section, "host", k)
        self.assertTrue(actions.SETTINGS["working_root_origin"].readonly)

    def test_the_root_goes_through_its_refusals(self):
        self.identity(trust_root=os.path.join(self.tmp, "configured"))
        for bad in ("/", "rel", "~/x", "/srv/../x", "/home/someone", os.path.expanduser("~"),
                    os.path.join(HERE, "data"), os.path.join(HERE, "data", "inside"),
                    os.path.join(self.tmp, "configured", "new-root")):
            with self.assertRaises(ValueError, msg=bad):
                self.do("setting.set", key="working_root", value=bad)
        self.assertIsNone(self.setting("working_root"))

    def test_a_root_is_set_once_with_the_origin_setup_and_never_reset_or_changed(self):
        root = os.path.join(self.tmp, "root")
        self.do("setting.set", key="working_root", value=root)
        self.assertEqual((self.setting("working_root"), self.setting("working_root_origin")), (root, "setup"))
        self.do("setting.set", key="working_root", value=root)             # the same value: no change
        with self.assertRaisesRegex(ValueError, "move"):
            self.do("setting.set", key="working_root", value=os.path.join(self.tmp, "other"))
        with self.assertRaisesRegex(ValueError, "not reset"):
            self.do("setting.reset", key="working_root")
        self.assertEqual(actions.effective_setting(self.conn, "working_root"), (root, "db"))

    def test_separate_is_refused_while_the_root_is_the_legacy_one(self):
        self.do("install.legacy_root", root="/srv/workspace")
        with self.assertRaisesRegex(ValueError, "legacy"):
            self.do("setting.set", key="claude_config_mode", value="separate")
        self.do("setting.set", key="claude_config_mode", value="shared")          # the same as now: fine

    def test_import_respects_read_only_and_the_root(self):
        r = self.do("setting.import", source="t", values={"working_root": "/srv/r", "working_root_origin": "legacy",
                                                         "claude_transcript_retention_days": 60})
        self.assertIsNone(self.setting("working_root"))
        self.assertIsNone(self.setting("working_root_origin"))
        self.assertEqual(self.setting("claude_transcript_retention_days"), 60)
        self.assertIn("working_root", r["notes"])
        self.assertIn("working_root_origin", r["notes"])

    def test_the_origin_is_read_only(self):
        for fn, kw in (("setting.set", {"value": "restore"}), ("setting.reset", {})):
            with self.assertRaisesRegex(ValueError, "read-only"):
                self.do(fn, key="working_root_origin", **kw)
        self.assertTrue(actions.settings(self.conn)["working_root_origin"]["readonly"])

    def test_config_mode_retention_and_continuation(self):
        with self.assertRaises(ValueError):
            self.do("setting.set", key="claude_config_mode", value="both")
        self.do("setting.set", key="claude_config_mode", value="shared")
        for bad in (29, 3651, 90.5, True, "90"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.do("setting.set", key="claude_transcript_retention_days", value=bad)
        for good in (30, 3650):
            self.do("setting.set", key="claude_transcript_retention_days", value=good)
        self.do("setting.set", key="owner_session_continuation", value=False)
        self.assertIs(self.setting("owner_session_continuation"), False)


class LegacyRoot(DB):
    ROOT = "/srv/workspace"

    def test_it_records_the_three_values_audited(self):
        r = self.do("install.legacy_root", root=self.ROOT)
        self.assertEqual((self.setting("working_root"), self.setting("claude_config_mode"),
                          self.setting("working_root_origin")), (self.ROOT, "shared", "legacy"))
        self.assertEqual(r["working_root"], self.ROOT)
        rows = self.conn.execute("SELECT * FROM audit_log WHERE action='install.legacy_root'").fetchall()
        self.assertEqual(len(rows), 1)

    def test_the_same_call_again_changes_nothing(self):
        self.do("install.legacy_root", root=self.ROOT)
        n = self.conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]
        self.do("install.legacy_root", root=self.ROOT)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM audit_log").fetchone()[0], n)

    def test_a_root_the_setup_chose_is_never_overwritten(self):
        root = os.path.join(self.tmp, "chosen")
        self.do("setting.set", key="working_root", value=root)
        with self.assertRaises(actions.Conflict):
            self.do("install.legacy_root", root=self.ROOT)
        self.assertEqual((self.setting("working_root"), self.setting("working_root_origin")), (root, "setup"))

    def test_another_root_over_a_legacy_one_is_refused(self):
        self.do("install.legacy_root", root=self.ROOT)
        with self.assertRaises(actions.Conflict):
            self.do("install.legacy_root", root="/srv/elsewhere")

    def test_the_form_is_checked(self):
        for bad in ("rel", "~/x", "/", "/a/../b", None):
            with self.assertRaises(ValueError, msg=bad):
                self.do("install.legacy_root", root=bad)
        self.assertIsNone(self.setting("working_root"))

    def test_the_legacy_root_survives_the_runners_recheck(self):
        """The root holds the repo and the data dir by design: effective_setting takes it with the marker only."""
        root = os.path.dirname(HERE)
        self.do("install.legacy_root", root=root)
        self.assertEqual(actions.effective_setting(self.conn, "working_root"), (root, "db"))
        self.identity(trust_root=os.path.dirname(root))     # another configured root around it (the identity file's)
        store.put_setting(self.conn, "working_root_origin", "setup", "test")      # without the marker: refused
        self.assertEqual(actions.effective_setting(self.conn, "working_root")[0], None)

    def test_the_command_line_runs_the_action_on_the_given_db(self):
        path = testenv.fresh_db(self)
        out = workroot.legacy_root("/srv/workspace", db=path, actor="cli")
        self.assertEqual(out["working_root"], "/srv/workspace")
        conn = store.connect(path)
        try:
            self.assertEqual(actions.get_setting(conn, "working_root_origin"), "legacy")
        finally:
            conn.close()
        self.assertEqual(workroot.main(["legacy-root", "--root", "relative", "--db", path]), 1)

    def test_the_default_root_is_the_identity_files_else_the_working_root_setting_else_an_error(self):
        with self.assertRaises(afclaude_config.ConfigError):          # no baked-in place (D-235)
            workroot.legacy_default_root()
        self.do("setting.set", key="working_root", value=os.path.join(self.tmp, "root"))
        self.assertEqual(workroot.legacy_default_root(), os.path.join(self.tmp, "root"))
        self.identity(trust_root="/srv/workspace")
        self.assertEqual(workroot.legacy_default_root(), "/srv/workspace")
        for rel in ("ka_resume.sh",):         # the kit's own copy still has its default until the one kit version (plan 5e E3)
            self.assertTrue(os.path.exists(os.path.join(HERE, rel)))

class Plan(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(workroot, "SEPARATE_ENABLED", True)     # X2 flips it; the rules below are for then
        p.start()
        self.addCleanup(p.stop)

    V = {"working_root": "/srv/root", "working_root_origin": "setup", "claude_config_mode": "separate",
         "owner_session_continuation": True}

    def plan(self, kind="task-manager", cwd="/srv/root/p", **over):
        kw = {k: over.pop(k) for k in ("row_config_dir", "bridge_readers") if k in over}
        return workroot.launch_plan(dict(self.V, **over), kind, cwd, **kw)

    def test_separate_mode_uses_the_dir_under_the_root(self):
        p = self.plan()
        self.assertEqual((p.root, p.config_dir, p.config_arg, p.cwd),
                         ("/srv/root", "/srv/root/.claude-afclaude", "/srv/root/.claude-afclaude", "/srv/root/p"))

    def test_shared_mode_and_the_owners_stalled_sessions_use_the_default_dir(self):
        self.assertEqual((self.plan(claude_config_mode="shared").config_dir,
                          self.plan(claude_config_mode="shared").config_arg), ("default", None))
        p = self.plan(kind="stall", cwd="/home/o/proj")             # outside the root: the owner's own session
        self.assertEqual((p.config_dir, p.config_arg), ("default", None))

    def test_a_stalled_session_is_not_resumed_when_the_owner_switched_it_off(self):
        with self.assertRaisesRegex(workroot.WorkingRootError, "owner_session_continuation"):
            self.plan(kind="stall", cwd="/home/o/proj", owner_session_continuation=False)

    def test_no_root_no_start(self):
        with self.assertRaises(workroot.WorkingRootUnset):
            self.plan(working_root=None)
        with self.assertRaises(workroot.WorkingRootUnset):
            workroot.launch_plan({}, "review", "/srv/x")

    def test_a_root_needs_its_origin_and_the_legacy_one_only_its_marker(self):
        with self.assertRaisesRegex(workroot.WorkingRootError, "no origin"):
            self.plan(working_root_origin=None)
        with self.assertRaisesRegex(workroot.WorkingRootError, "no origin"):
            self.plan(working_root_origin="made-up")
        self.assertEqual(self.plan(working_root_origin="legacy", claude_config_mode="shared").config_dir, "default")
        with self.assertRaisesRegex(workroot.WorkingRootError, "legacy working root goes with"):
            self.plan(working_root_origin="legacy")                 # legacy with a separate config dir

    def test_a_cwd_outside_the_root_is_refused_except_for_the_owners_sessions(self):
        for kind in ("task-manager", "review", "request", None):
            with self.assertRaisesRegex(workroot.WorkingRootError, "outside the working root", msg=str(kind)):
                self.plan(kind=kind, cwd="/srv/rootx/p")
        for bad in ("relative", "/srv/root/a/../b", "/srv/root/p/"):
            with self.assertRaisesRegex(workroot.WorkingRootError, "absolute, normalised"):
                self.plan(cwd=bad)

    def test_a_resumed_session_keeps_the_dir_its_row_names(self):
        self.assertEqual(self.plan(row_config_dir="default").config_dir, "default")
        self.assertEqual(self.plan(claude_config_mode="shared", row_config_dir="/srv/other/cfg").config_dir,
                         "/srv/other/cfg")
        with self.assertRaisesRegex(workroot.WorkingRootError, "absolute, normalised"):
            self.plan(row_config_dir="~/cfg")

    def test_another_dir_needs_the_bridge_readers(self):
        with self.assertRaisesRegex(workroot.WorkingRootError, "AFCLAUDE_READERS=bridge"):
            self.plan(bridge_readers=False)
        self.assertIsNone(self.plan(claude_config_mode="shared", bridge_readers=False).config_arg)


class KaResume(unittest.TestCase):
    """A copy of ka_resume.sh with a stub tmux: the run script carries CLAUDE_CONFIG_DIR through env -i, and the trust
    mark goes to that dir's .claude.json."""

    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="ka-cfg-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        shutil.copy(os.path.join(HERE, "ka_resume.sh"), self.d)
        os.makedirs(os.path.join(self.d, "bin"))
        tmux = os.path.join(self.d, "bin", "tmux")
        with open(tmux, "w") as fh:
            fh.write('#!/bin/sh\ncase "$1" in has-session) exit 1;; esac\nexit 0\n')
        os.chmod(tmux, 0o755)
        self.cwd = os.path.join(self.d, "root", "p")
        self.cfg = os.path.join(self.d, "cfg")
        os.makedirs(self.cwd)
        os.makedirs(self.cfg)
        for path in (os.path.join(self.d, ".claude.json"), os.path.join(self.cfg, ".claude.json")):
            with open(path, "w") as fh:
                json.dump({"projects": {}}, fh)

    def run_ka(self, *extra):
        env = dict(os.environ, PATH=os.path.join(self.d, "bin") + ":" + os.environ["PATH"], HOME=self.d,
                   KA_TRUST_ROOT=os.path.join(self.d, "root"))
        env.pop("CLAUDE_CONFIG_DIR", None)
        return subprocess.run(["bash", os.path.join(self.d, "ka_resume.sh"), "--session", SID, "--tmux", "afc-cfg-test",
                               "--message", "go", "--model", "haiku", "--cwd", self.cwd, *extra], env=env, capture_output=True, text=True,
                              timeout=60)

    def script(self):
        with open(os.path.join(self.d, "run", "afc-cfg-test.sh")) as fh:
            return [ln for ln in fh.read().splitlines() if "env -i" in ln][0]

    def trusted(self, path):
        with open(path) as fh:
            return json.load(fh)["projects"].get(self.cwd, {}).get("hasTrustDialogAccepted")

    def test_the_config_dir_goes_through_the_env_i_line_and_trust_into_its_claude_json(self):
        r = self.run_ka("--config-dir", self.cfg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        line = self.script()
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.cfg} ", line)
        self.assertLess(line.index("env -i"), line.index("CLAUDE_CONFIG_DIR="))      # inside the env -i line
        self.assertLess(line.index("CLAUDE_CONFIG_DIR="), line.index(" claude "))
        self.assertIs(self.trusted(os.path.join(self.cfg, ".claude.json")), True)
        self.assertIsNone(self.trusted(os.path.join(self.d, ".claude.json")))            # not the home's

    def test_without_it_nothing_changes(self):
        r = self.run_ka()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("CLAUDE_CONFIG_DIR", self.script())
        self.assertIs(self.trusted(os.path.join(self.d, ".claude.json")), True)
        self.assertIsNone(self.trusted(os.path.join(self.cfg, ".claude.json")))

    def test_a_bad_config_dir_is_refused_before_anything_runs(self):
        for bad, why in (("relative/cfg", "absolute"), (os.path.join(self.d, "missing"), "not a directory"),
                         (os.path.join(self.d, "data"), "not a directory")):
            r = self.run_ka("--config-dir", bad)
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn(why, r.stderr)
        inside = os.path.join(self.d, "data", "cfg")                          # the container-writable data dir
        os.makedirs(inside)
        r = self.run_ka("--config-dir", inside)
        self.assertEqual(r.returncode, 2)
        self.assertIn("data dir", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "run", "afc-cfg-test.sh")))

    def test_a_dir_without_a_claude_json_is_not_started(self):
        os.unlink(os.path.join(self.cfg, ".claude.json"))
        r = self.run_ka("--config-dir", self.cfg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not set up yet", r.stderr)
        self.assertIn("not started", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "run", "afc-cfg-test.sh")))

    def test_the_default_dir_is_no_config_dir(self):
        default = os.path.join(self.d, ".claude")
        os.makedirs(default)
        r = self.run_ka("--config-dir", default)
        self.assertEqual(r.returncode, 2)
        self.assertIn("default dir", r.stderr)

    def test_a_failed_trust_mark_stops_the_launch_with_or_without_the_flag(self):
        """E3 (D-235): a mark that cannot be written is an error and nothing is started, in the default dir as in an own one."""
        os.unlink(os.path.join(self.d, ".claude.json"))
        r = self.run_ka()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not started", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "run", "afc-cfg-test.sh")))


class HostKit(unittest.TestCase):
    """The kit's whitelist takes --config-dir only for a dir host.json lists."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kit-cfg-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root, self.data, self.cfg = (os.path.join(self.tmp, n) for n in ("root", "hostdata", "cfg"))
        for d in (self.root, self.data, self.cfg):
            os.mkdir(d)
        self.hj = os.path.join(self.tmp, "host.json")
        write_json(self.hj, good_config(self.root, self.data, config_dirs={"afclaude": self.cfg}))
        self.he = load_he(self.hj)

    def args(self, *extra):
        return ["--session", SID, "--tmux", "afc-abcdef01", "--message", "go", "--model", "haiku", "--cwd", self.root, *extra]

    def test_a_listed_dir_goes_through(self):
        out = self.he.check_ka_resume(self.args("--config-dir", self.cfg))
        self.assertEqual(out[out.index("--config-dir") + 1], self.cfg)

    def test_an_unlisted_dir_is_denied(self):
        for bad in (os.path.join(self.tmp, "other"), self.cfg + "/", os.path.join(self.data, "cfg"), "~/x", "default"):
            with self.assertRaises(SystemExit, msg=bad):
                self.he.check_ka_resume(self.args("--config-dir", bad))

    def test_the_default_dir_is_denied_even_when_listed(self):
        he = load_he(self.hj, home=self.tmp)
        default = os.path.join(self.tmp, ".claude")
        os.mkdir(default)
        write_json(self.hj, good_config(self.root, self.data, config_dirs={"afclaude": self.cfg, "owner": default}))
        he = load_he(self.hj, home=self.tmp)
        with self.assertRaises(SystemExit):
            he.check_ka_resume(self.args("--config-dir", default))

    def test_no_dir_is_still_fine(self):
        self.he.check_ka_resume(self.args())


class Fire(DB):
    """keepalive.fire with stubs: no start while the root is unset, the row's config_dir and cwd, the argument."""

    def setUp(self):
        super().setUp()
        self.runs = []
        p = mock.patch.object(ka.host, "run_on_host", lambda argv, **k: self.runs.append(list(argv)) or
                              subprocess.CompletedProcess(argv, 0, "started", ""))
        p.start()
        self.addCleanup(p.stop)
        self.cwd = os.path.join(self.tmp, "root", "p")
        testenv.tmux_row(SID, "afc-p-task-manager")

    def fire(self, sid=SID, cwd=None):
        return ka.fire(sid, cwd or self.cwd, "go", "resume", driver="auto", prompt="test")

    def row(self, sid=SID):
        return store.get_driven_session(self.conn, sid)

    def launches(self):
        return [r for r in self.runs if os.path.basename(r[0]) == "ka_resume.sh"]

    def test_no_working_root_no_start_and_nothing_written(self):
        with self.assertRaises(workroot.WorkingRootUnset):
            self.fire()
        self.assertEqual(self.runs, [])
        self.assertEqual((self.row()["config_dir"], self.row()["cwd"]), (None, None))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM typed_messages WHERE session_id=?",
                                           (SID,)).fetchone()[0], 0)

    def test_the_legacy_root_starts_in_the_default_dir_and_records_both(self):
        root = os.path.join(self.tmp, "root")
        self.do("install.legacy_root", root=root)
        self.fire()
        (argv,) = self.launches()
        self.assertNotIn("--config-dir", argv)
        self.assertEqual(argv[argv.index("--cwd") + 1], self.cwd)
        self.assertEqual((self.row()["config_dir"], self.row()["cwd"]), ("default", self.cwd))

    def test_the_legacy_root_only_with_its_marker(self):
        root = os.path.join(self.tmp, "root")
        self.do("install.legacy_root", root=root)
        store.put_setting(self.conn, "working_root_origin", None, "test")        # the marker gone
        self.conn.commit()
        with self.assertRaises(workroot.WorkingRootError):
            self.fire()
        self.assertEqual(self.runs, [])

    @mock.patch.object(workroot, "SEPARATE_ENABLED", True)
    def test_separate_mode_passes_the_config_dir_and_records_it(self):
        root = os.path.join(self.tmp, "root")
        self.do("setting.set", key="working_root", value=root)
        self.setup_done()
        with mock.patch.object(txsource, "bridge_on", lambda: True):
            self.fire()
            (argv,) = self.launches()
            want = os.path.join(root, ".claude-afclaude")
            self.assertEqual(argv[argv.index("--config-dir") + 1], want)
            self.assertEqual((self.row()["config_dir"], self.row()["cwd"]), (want, self.cwd))
            self.fire()                                                         # a resume keeps what the row says
            self.assertEqual(self.launches()[-1][self.launches()[-1].index("--config-dir") + 1], want)

    @mock.patch.object(workroot, "SEPARATE_ENABLED", True)
    def test_separate_mode_with_the_mounted_readers_is_refused(self):
        self.do("setting.set", key="working_root", value=os.path.join(self.tmp, "root"))
        with mock.patch.object(txsource, "bridge_on", lambda: False), self.assertRaisesRegex(
                workroot.WorkingRootError, "AFCLAUDE_READERS=bridge"):
            self.fire()
        self.assertEqual(self.runs, [])

    def test_separate_mode_is_on_since_x2(self):
        self.assertIs(workroot.SEPARATE_ENABLED, True)

    @mock.patch.object(workroot, "SEPARATE_ENABLED", False)
    def test_separate_mode_is_refused_while_the_switch_is_off(self):
        """The kill switch (off before X2: kit 8 could not pass --config-dir): a separate-mode launch is refused with the
        reason, before anything is recorded or sent."""
        self.do("setting.set", key="working_root", value=os.path.join(self.tmp, "root"))
        with mock.patch.object(txsource, "bridge_on", lambda: True), self.assertRaisesRegex(
                workroot.WorkingRootError, "not usable yet"):
            self.fire()
        self.assertEqual(self.runs, [])
        self.assertEqual(self.row()["config_dir"], None)

    def test_a_failing_launch_place_write_leaves_no_typed_message(self):
        self.do("install.legacy_root", root=os.path.join(self.tmp, "root"))
        with mock.patch.object(ka, "record_launch_place", side_effect=RuntimeError("db")), \
                self.assertRaises(RuntimeError):
            self.fire()
        self.assertEqual(self.runs, [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM typed_messages WHERE session_id=?",
                                           (SID,)).fetchone()[0], 0)

    def test_the_owners_stalled_session_resumes_in_the_default_dir(self):
        self.do("setting.set", key="working_root", value=os.path.join(self.tmp, "root"))
        self.setup_done()
        testenv.tmux_row(SID2, "afc-stall-x-abcd", kind="stall")
        with mock.patch.object(txsource, "bridge_on", lambda: True):
            self.fire(SID2, cwd="/home/owner/proj")
        (argv,) = self.launches()
        self.assertNotIn("--config-dir", argv)
        self.assertEqual((self.row(SID2)["config_dir"], self.row(SID2)["cwd"]), ("default", "/home/owner/proj"))

    def test_a_cwd_outside_the_root_starts_nothing(self):
        self.do("setting.set", key="working_root", value=os.path.join(self.tmp, "root"))
        with mock.patch.object(txsource, "bridge_on", lambda: True), self.assertRaisesRegex(
                workroot.WorkingRootError, "outside the working root"):
            self.fire(cwd="/elsewhere/p")
        self.assertEqual(self.runs, [])

    def test_a_cleared_session_takes_the_dir_over(self):
        self.do("install.legacy_root", root=os.path.join(self.tmp, "root"))
        self.fire()
        self.assertIn("config_dir", actions.CLEARED_COPY)
        self.assertIn("cwd", actions.CLEARED_COPY)

    @mock.patch.object(workroot, "SEPARATE_ENABLED", True)
    def test_the_hostcheck_session_runs_in_the_root_with_the_dir(self):
        with self.assertRaises(workroot.WorkingRootUnset):
            actions.launch_plan(self.conn, None, None)
        root = os.path.join(self.tmp, "root")
        self.do("setting.set", key="working_root", value=root)
        self.setup_done()
        p = actions.launch_plan(self.conn, None, None)
        self.assertEqual((p.cwd, p.config_dir), (root, os.path.join(root, ".claude-afclaude")))


class Driven(DB):
    def test_launched_writes_both_and_validates(self):
        testenv.tmux_row(SID, "afc-p-task-manager")
        r = actions.perform(self.conn, "driven.launched", {"session_id": SID, "config_dir": "/srv/c", "cwd": "/srv/w"},
                            actor="runner:keepalive", via="runner")
        self.assertEqual((r["config_dir"], r["cwd"]), ("/srv/c", "/srv/w"))
        for params in ({"config_dir": "rel", "cwd": "/srv/w"}, {"config_dir": "/srv/c", "cwd": "w"},
                       {"config_dir": "/srv/c/", "cwd": "/srv/w"}, {"config_dir": "~/c", "cwd": "/srv/w"}):
            with self.assertRaises(ValueError, msg=str(params)):
                actions.perform(self.conn, "driven.launched", dict(params, session_id=SID), actor="runner:keepalive",
                                via="runner")
        with self.assertRaisesRegex(ValueError, "no driven_sessions row"):
            actions.perform(self.conn, "driven.launched", {"session_id": SID2, "config_dir": "default", "cwd": "/w"},
                            actor="runner:keepalive", via="runner")
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "driven.launched", {"session_id": SID, "config_dir": "default", "cwd": "/w"},
                            actor="mcp", via="mcp")

    def test_the_columns_are_added_to_an_older_database(self):
        import sqlite3
        path = os.path.join(self.tmp, "old.db")
        c = store.connect(path, create=True)
        c.close()
        raw = sqlite3.connect(path)
        # a driven_sessions table of before 5d X1 (this sqlite has no DROP COLUMN)
        raw.execute("ALTER TABLE driven_sessions RENAME TO driven_sessions_new")
        raw.execute("CREATE TABLE driven_sessions (session_id TEXT PRIMARY KEY, tmux TEXT, kind TEXT NOT NULL, "
                    "task_id INTEGER, started_at TEXT NOT NULL, last_seen TEXT, ended_at TEXT, holder_kind TEXT, "
                    "rc_url TEXT, project_id INTEGER REFERENCES projects(id))")
        raw.execute("DROP TABLE driven_sessions_new")
        raw.commit()
        raw.close()
        c = store.connect(path)
        try:
            cols = {r[1] for r in c.execute("PRAGMA table_info(driven_sessions)")}
        finally:
            c.close()
        self.assertTrue({"config_dir", "cwd"} <= cols)


class CallSites(unittest.TestCase):
    """Every place that builds a ka_resume.sh command is known and carries the config dir: a new launch path has to
    be added here on purpose, with its --config-dir (plan X1's risk: a launch that misses it starts in the wrong dir)."""
    KNOWN = {("keepalive.py", "fire"), ("hostcheck.py", "haiku_turn"), ("phone_push.py", "send")}
    NOT_LAUNCHES = {("host.py", "bridge_argv")}          # maps a command onto the kit's whitelist; starts nothing

    def sites(self):
        found = {}
        for base in (HERE, os.path.join(HERE, "tools"), os.path.join(HERE, "dashboard")):
            for name in sorted(os.listdir(base)):
                if not name.endswith(".py") or name.startswith("test_"):
                    continue
                with open(os.path.join(base, name)) as fh:
                    src = fh.read()
                if "ka_resume" not in src.lower() and "KA_RESUME" not in src:
                    continue
                tree = ast.parse(src)
                for fn in ast.walk(tree):
                    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue
                    for node in ast.walk(fn):
                        if isinstance(node, ast.List) and node.elts and self.is_ka(node.elts[0]):
                            found.setdefault((os.path.relpath(os.path.join(base, name), HERE), fn.name),
                                             ast.get_source_segment(src, fn))
        return found

    @staticmethod
    def is_ka(node):
        if isinstance(node, ast.Name):
            return node.id == "KA_RESUME"
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str) and node.value.endswith("ka_resume.sh")
        return isinstance(node, ast.Call) and any(isinstance(a, ast.Constant) and a.value == "ka_resume.sh"
                                                  for a in node.args)

    def test_every_launch_path_is_known_and_carries_the_config_dir(self):
        found = {k: v for k, v in self.sites().items() if k not in self.NOT_LAUNCHES}
        self.assertEqual(set(found), self.KNOWN)
        for site, src in found.items():
            self.assertIn("--config-dir", src, site)
            # haiku_turn (the e2e check's and X6's resume turn) takes the plan's config dir as its argument: check_e2e passes launch_plan's
            # phone_push.send takes it from its own _place(): the working root's plan, or host.json's while the database can't be read
            self.assertTrue("launch_place" in src or "launch_plan" in src or "config_arg: Optional[str]" in src or "_place()" in src, site)

    def test_the_callers_of_fire_go_through_it(self):
        """No module builds its own command: the callers of a launch all call keepalive.fire (which is a known site)."""
        for name in ("dispatcher.py", "inbox_worker.py", "usage_review.py"):
            with open(os.path.join(HERE, name)) as fh:
                src = fh.read()
            self.assertIn("ka.fire(", src, name)
            self.assertNotIn("ka_resume.sh", "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#")
                                                       and '"""' not in ln and "ka_resume" in ln and "[" in ln), name)


def prompt(text, ts):
    """A message the owner typed, as Claude Code stores it."""
    return {"type": "user", "timestamp": ts, "uuid": "u-" + ts, "origin": {"kind": "human"},
            "message": {"role": "user", "content": text}}


class TwoDirs(StubKit):
    """Two config dirs: the default one and the one a session row names (host.json's config_dirs)."""
    SESS = "dddddddd-0000-4000-8000-000000000001"
    SESS2 = "dddddddd-0000-4000-8000-000000000002"

    def setUp(self):
        super().setUp()
        testenv.fresh_db(self)
        self.cfg = os.path.join(self.tmp, "afclaude-cfg")
        self.cfg_projects = os.path.join(self.cfg, "projects")
        self.cfg_sessions = os.path.join(self.cfg, "sessions")
        os.makedirs(self.cfg_projects)
        os.makedirs(self.cfg_sessions)
        write_json(self.hj, good_config(self.root, self.data, config_dirs={"afclaude": self.cfg}))
        self.cfg_tx = os.path.join(self.cfg_projects, "-w-x", self.SESS + ".jsonl")
        os.makedirs(os.path.dirname(self.cfg_tx))
        with open(self.cfg_tx, "w") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
        self.other = self.tx("eeeeeeee-0000-4000-8000-000000000001.jsonl", [{"type": "user"}])
        testenv.tmux_row(self.SESS, "afc-x-review", kind="review")
        txsource.drop_listing()

    def name_dir(self, config_dir):
        c = store.connect()
        try:
            with store.transaction(c):
                store.upsert_driven_session(c, self.SESS, config_dir=config_dir)
        finally:
            c.close()
        txsource.drop_listing()


class Readers(TwoDirs):
    """txsource over the two dirs in bridge mode."""

    def test_one_default_dir_is_what_it_always_was(self):
        self.name_dir("default")
        files = txsource.listing()
        self.assertTrue(all(c[0] != "transcripts" or c[1] == "default" for c in self.calls))
        self.assertNotIn("-w-x/" + self.SESS + ".jsonl", files)
        self.assertIsNone(txsource.session_transcript(self.SESS))
        self.assertEqual(txsource.config_id_for_session(self.SESS), "default")

    def test_a_session_row_naming_a_dir_is_read_from_that_dir(self):
        self.name_dir(self.cfg)
        files = txsource.listing()
        self.assertIn("-w-x/" + self.SESS + ".jsonl", files)
        self.assertEqual({c[1] for c in self.calls if c[0] == "transcripts"}, {"default", "afclaude"})
        local = txsource.session_transcript(self.SESS)
        with open(local) as fh:
            self.assertIn('"hi"', fh.read())
        self.assertEqual([c[1] for c in self.reads()], ["afclaude"] * len(self.reads()))
        self.assertEqual(txsource.config_id_for_session(self.SESS), "afclaude")
        self.assertEqual(txsource.rel_of_host(os.path.join(self.cfg_projects, "-w-x", "a.jsonl")), "-w-x/a.jsonl")

    def test_a_row_restricts_the_lookup_to_its_dir(self):
        """Another session names the other dir (so it is listed), this one says `default`: its file in the other dir
        is not its transcript."""
        testenv.tmux_row(self.SESS2, "afc-y-review", kind="review")
        c = store.connect()
        try:
            with store.transaction(c):
                store.upsert_driven_session(c, self.SESS2, config_dir=self.cfg)
                store.upsert_driven_session(c, self.SESS, config_dir="default")
        finally:
            c.close()
        txsource.drop_listing()
        self.assertIn("-w-x/" + self.SESS + ".jsonl", txsource.listing())
        self.assertEqual(txsource.session_mains(self.SESS), [])

    def test_a_dir_host_json_does_not_list_raises(self):
        self.name_dir(os.path.join(self.tmp, "unlisted"))
        with self.assertRaisesRegex(txsource.TxError, "does not list"):
            txsource.listing()

    def test_the_same_path_in_two_dirs_raises(self):
        self.name_dir(self.cfg)
        rel = os.path.relpath(self.other, self.projects)
        dst = os.path.join(self.cfg_projects, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy(self.other, dst)
        with self.assertRaisesRegex(txsource.TxError, "two Claude config dirs"):
            txsource.listing()

    def test_a_scan_reads_one_copy_of_a_session_that_is_in_both_dirs(self):
        """After a move the old copy of AFClaude's own session stays in ~/.claude: the copy in the dir the row names
        decides, an unchanged pair is not read again, and the owner's own chat goes on being scanned."""
        import stalled
        from test_txsource import entry, notice
        self.name_dir(self.cfg)
        first = [entry("user", "hi", "2026-12-24T10:00:00Z"), notice("2026-12-24T10:05:00Z")]
        with open(self.cfg_tx, "w") as fh:
            fh.write("".join(json.dumps(e) + "\n" for e in first))
        os.utime(self.cfg_tx, (5000, 5000))
        old = self.tx(self.SESS + ".jsonl", first, mtime=9000)       # the old copy, even with the newer mtime
        own = self.tx(self.SESS2 + ".jsonl", [entry("user", "mine", "2026-12-24T11:00:00Z")])
        conn = store.connect()
        self.addCleanup(conn.close)

        def scan():
            txsource.drop_listing()
            self.calls.clear()
            st = stalled.scan(conn, None, own_list=os.path.join(self.tmp, "own.txt"))
            return st, sorted({(c[1], c[2]) for c in self.reads()})

        def add(path, *entries):
            with open(path, "a") as fh:
                fh.write("".join(json.dumps(e) + "\n" for e in entries))
        with conn:                                                   # the state the flip-flop left: the old copy's
            store.upsert_session(conn, self.SESS, path=old, last_scanned_size=os.path.getsize(old),
                                 last_scanned_offset=os.path.getsize(old))
        live, chat = f"-w-x/{self.SESS}.jsonl", os.path.relpath(own, self.projects)
        st, read = scan()
        self.assertEqual((st["files"], st["rescanned"], st["new_hits"]), (3, 1, 1))
        self.assertIn(("afclaude", live), read)
        self.assertIn(("default", chat), read)
        self.assertNotIn(os.path.relpath(old, self.projects), [r for _c, r in read])
        self.assertEqual(store.get_session(conn, self.SESS)["stalled"], 1)
        st, read = scan()
        self.assertEqual((st["changed"], st["rescanned"], st["bytes"], read), (0, 0, 0, []))
        add(self.cfg_tx, entry("assistant", "back", "2026-12-24T12:00:00Z"))
        st, read = scan()
        self.assertEqual((st["changed"], st["rescanned"], st["new_hits"], read), (1, 0, 0, [("afclaude", live)]))
        self.assertEqual(store.get_session(conn, self.SESS)["stalled"], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM limit_hits WHERE session_id=?", (self.SESS,)).fetchone()[0], 1)
        add(own, notice("2026-12-24T12:05:00Z"))
        st, read = scan()
        self.assertEqual((st["changed"], read), (1, [("default", chat)]))
        self.assertEqual(store.get_session(conn, self.SESS2)["stalled"], 1)

    def test_a_copy_outside_the_rows_dir_counts_when_it_is_the_only_one(self):
        self.name_dir(self.cfg)
        os.unlink(self.cfg_tx)
        old = self.tx(self.SESS + ".jsonl", [{"type": "user"}])
        self.assertIn(old, txsource.scan_listing(self.projects, True))

    def test_the_session_registries_of_both_dirs_are_mirrored(self):
        self.name_dir(self.cfg)
        for d, pid in ((self.sessions, "111"), (self.cfg_sessions, "222")):
            with open(os.path.join(d, pid + ".json"), "w") as fh:
                json.dump({"pid": int(pid), "sessionId": "s" + pid}, fh)
        path = txsource.sessions_dir()
        self.assertEqual(sorted(os.listdir(path)), ["111.json", "222.json"])


class LocalReaders(TwoDirs):
    """The two dirs read as files: the host's own commands (AFCLAUDE_READERS=mount)."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, {"AFCLAUDE_READERS": "mount", "KEEPALIVE_PROJECTS_DIR": self.projects}),
                  mock.patch.object(ka, "SESSIONS_DIR", self.sessions)):
            p.start()
            self.addCleanup(p.stop)
        self.old = self.tx(self.SESS + ".jsonl", [prompt("an old message of the owner", "2026-12-24T10:00:00Z")])
        with open(self.cfg_tx, "w") as fh:
            fh.write(json.dumps(prompt("the newest message of the owner", "2026-12-25T10:00:00Z")) + "\n")
        os.utime(self.old, (9_000_000_000, 9_000_000_000))          # the old copy, even with the newer mtime

    def test_a_moved_session_is_read_from_its_rows_dir(self):
        import run_metrics
        import usage_report
        for root, agent in ((self.cfg_tx, "new"), (self.old, "old")):
            d = os.path.join(root[:-len(".jsonl")], "subagents")
            os.makedirs(d)
            for name, text in ((f"agent-{agent}.jsonl", json.dumps(prompt("x", "2026-12-25T10:01:00Z")) + "\n"),
                               (f"agent-{agent}.meta.json", json.dumps({"agentType": agent}))):
                with open(os.path.join(d, name), "w") as fh:
                    fh.write(text)
        self.name_dir(self.cfg)
        self.assertEqual(ka.transcript_path(self.SESS), self.cfg_tx)
        self.assertEqual(ka.transcript_place(self.SESS), self.cfg_tx)
        self.assertEqual([os.path.basename(f) for f in ka.subagent_files(self.cfg_tx)], ["agent-new.jsonl"])
        self.assertEqual(usage_report.main_transcripts(self.SESS), [self.cfg_tx])
        self.assertEqual(list(usage_report.subagent_files(self.SESS)), ["new"])
        self.assertEqual(usage_report.load_meta(self.SESS, "new"), {"agentType": "new"})
        self.assertEqual(usage_report.load_meta(self.SESS, "old"), {})
        lo, hi = (datetime(2026, 12, d, tzinfo=timezone.utc) for d in (24, 26))
        self.assertEqual([t.day for t in run_metrics.session_activity(self.SESS, lo, hi)[0]], [25, 25])
        self.name_dir("default")
        self.assertEqual(ka.transcript_path(self.SESS), self.old)
        self.assertEqual(self.calls, [])                             # the bridge was never asked

    def test_only_the_rows_dir_counts(self):
        self.name_dir(self.cfg)
        os.unlink(self.cfg_tx)
        self.assertIsNone(ka.transcript_path(self.SESS))
        self.name_dir(os.path.join(self.tmp, "gone"))
        with self.assertRaisesRegex(txsource.TxError, "can't be read here"):
            ka.transcript_path(self.SESS)

    def test_without_a_data_folder_the_default_dir_is_read(self):
        """A worktree or a plain shell: no database, so no rows to ask. One that is named but gone raises."""
        import usage_report
        with open(os.path.join(self.sessions, "111.json"), "w") as fh:
            json.dump({"pid": 111, "sessionId": self.SESS, "entrypoint": "sdk-cli"}, fh)
        with mock.patch.dict(os.environ), mock.patch.object(store, "DB_PATH", ""), \
                mock.patch.object(store, "data_dir", side_effect=store.DataDirError("AFCLAUDE_DATA is not set")):
            os.environ.pop("AFCLAUDE_DB")
            self.assertEqual(ka.transcript_path(self.SESS), self.old)
            self.assertEqual(ka.session_entry(111)["entrypoint"], "sdk-cli")
            with mock.patch.object(usage_report, "session_ids", lambda sid: [sid]):
                self.assertEqual(usage_report.main_transcripts(self.SESS), [self.old])
        with mock.patch.object(store, "DB_PATH", os.path.join(self.tmp, "gone.db")):
            for call in (lambda: ka.transcript_path(self.SESS), lambda: ka.session_entry(111)):
                with self.assertRaisesRegex(store.DBUnavailable, "does not exist"):
                    call()

    def test_a_database_from_before_the_column_names_no_dir(self):
        db = os.path.join(self.tmp, "old.db")
        with contextlib.closing(sqlite3.connect(db)) as c:
            self.assertEqual((txsource.row_config_dirs(c), txsource.row_config_dir(self.SESS, c)), ([], None))
            c.execute("CREATE TABLE driven_sessions(session_id TEXT PRIMARY KEY)")
            c.commit()
        with mock.patch.object(store, "DB_PATH", db):
            self.assertEqual((txsource.row_config_dirs(), txsource.row_config_dir(self.SESS)), ([], None))

    def test_a_session_id_is_taken_literally(self):
        self.name_dir(self.cfg)
        for sid in ("*", self.SESS[:-1] + "?", "[d]" + self.SESS[1:]):
            self.assertIsNone(ka.transcript_path(sid), sid)
        with self.assertRaisesRegex(txsource.TxError, "not a session id"):
            ka.transcript_path("../-w-x/" + self.SESS)

    def test_a_stored_path_opens_the_copy_in_the_rows_dir(self):
        same = os.path.join(self.projects, "-w-x", self.SESS + ".jsonl")      # the stored name, with an old copy there
        os.makedirs(os.path.dirname(same))
        shutil.copy(self.old, same)
        self.assertEqual(ka.refresh(same), same)
        self.name_dir(self.cfg)
        self.assertEqual(ka.refresh(same), self.cfg_tx)

    def test_a_session_without_a_row_is_looked_for_in_the_dirs_in_use(self):
        """Started by hand (or cleared a moment ago) in AFClaude's dir: found there while another row names that dir; the
        default dir goes first."""
        hand = os.path.join(self.cfg_projects, "-w-x", self.SESS2 + ".jsonl")
        shutil.copy(self.cfg_tx, hand)
        self.assertIsNone(ka.transcript_path(self.SESS2))            # no row names the dir: nobody vouches for it
        self.name_dir(self.cfg)
        self.assertEqual(ka.transcript_path(self.SESS2), hand)
        own = self.tx(self.SESS2 + ".jsonl", [{"type": "user"}])
        self.assertEqual(ka.transcript_path(self.SESS2), own)

    def test_the_callers_environment_does_not_choose_the_owners_words(self):
        import owner_words
        fake = os.path.join(self.tmp, "fake")
        for d in (os.path.join(fake, "projects", "-w-x"), os.path.join(fake, "-w-x")):
            os.makedirs(d)
            with open(os.path.join(d, self.SESS + ".jsonl"), "w") as fh:
                fh.write(json.dumps(prompt("words the owner never wrote", "2026-12-25T11:00:00Z")) + "\n")

        def words():
            conn = store.connect()
            try:
                return [m.text for m in owner_words.transcript_messages(conn, self.SESS)]
            finally:
                conn.close()
        self.name_dir(self.cfg)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": fake, "KEEPALIVE_PROJECTS_DIR": fake}), \
                mock.patch.object(ka, "PROJECTS_DIR", fake):         # as a process started with that variable has it
            self.assertEqual(words(), ["the newest message of the owner"])
        self.name_dir("default")
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": fake}):
            self.assertEqual(words(), ["an old message of the owner"])

    def test_the_registries_of_both_dirs_are_read(self):
        def reg(d, pid, sid, mtime):
            path = os.path.join(d, f"{pid}.json")
            with open(path, "w") as fh:
                json.dump({"pid": pid, "sessionId": sid}, fh)
            os.utime(path, (mtime, mtime))
        reg(self.sessions, 111, "chat", 1000)
        reg(self.sessions, 222, "stale", 1000)
        reg(self.cfg_sessions, 222, self.SESS, 2000)
        with mock.patch.object(ka, "pid_alive", lambda pid: True):
            self.assertEqual(ka.registry_holders(self.SESS), set())
            self.name_dir(self.cfg)
            self.assertEqual(ka.registry_holders(self.SESS), {222})
            self.assertEqual(ka.registry_holders("chat"), {111})
            self.assertEqual(ka.registry_holders("stale"), set())    # the pid's newer file decides
        self.assertEqual(ka.session_entry(222)["sessionId"], self.SESS)
        self.assertEqual(ka.session_entry(333), {})

    def test_scans_by_hand_store_what_the_runners_do(self):
        """Mount and bridge mode name a transcript alike and read the same copy: no rescan when they take turns."""
        import compact_timing
        import stalled
        import usage_sampler
        self.name_dir(self.cfg)
        conn = store.connect()
        self.addCleanup(conn.close)

        def scan(mode):
            txsource.drop_listing()
            with mock.patch.dict(os.environ, {"AFCLAUDE_READERS": mode}):
                return stalled.scan(conn, None, own_list=os.path.join(self.tmp, "own.txt"))
        scan("bridge")
        stored = store.get_session(conn, self.SESS)["path"]
        self.assertEqual(stored, os.path.join(self.projects, "-w-x", self.SESS + ".jsonl"))
        st = scan("mount")
        self.assertEqual((st["changed"], st["rescanned"]), (0, 0))
        self.assertEqual(store.get_session(conn, self.SESS)["path"], stored)
        self.assertEqual(ka.refresh(stored), self.cfg_tx)            # the stored name opens the real file
        self.assertEqual(ka.file_mtime(stored), os.path.getmtime(self.cfg_tx))
        self.assertEqual({p for p, _m in compact_timing._transcripts(self.projects)}, {self.cfg_tx, self.old, self.other})
        self.assertEqual(compact_timing._transcripts(self.projects, self.SESS), [(self.cfg_tx, None)])
        offsets = {}
        for mode in ("bridge", "mount"):                             # the sampler counts nothing twice either
            txsource.drop_listing()
            state = {"offsets": {}}
            with mock.patch.dict(os.environ, {"AFCLAUDE_READERS": mode}), \
                    mock.patch.object(usage_sampler, "PROJECTS", self.projects):
                usage_sampler.scan(state, False)
            offsets[mode] = state["offsets"]
        self.assertEqual(len(offsets["mount"]), 3)
        self.assertEqual(offsets["mount"], offsets["bridge"])
        st = stalled.scan(conn, self.cfg_projects, own_list=os.path.join(self.tmp, "own.txt"))
        self.assertEqual(st["files"], 1)                             # a chosen dir: only that one


class ProofInsideAWrite(TwoDirs):
    """decision.add / decision.confirm look the owner's words up inside their own write transaction (BEGIN IMMEDIATE): the
    lookup must not want the write lock too (it waited 30 s for itself and nothing was recorded)."""
    SAID = "please keep the blue buttons everywhere"

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": self.SESS})
        env.start()
        self.addCleanup(env.stop)
        self.name_dir(self.cfg)
        self.say(self.SAID, "2026-12-25T10:00:00Z", "w")
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        p = store.get_project(self.conn, "AFClaude") or store.add_project(self.conn, "AFClaude", None, host.repo_dir())
        store.update_project(self.conn, p["id"], manager_session=self.SESS)
        self.conn.commit()

    def say(self, text, ts, how="a"):
        with open(self.cfg_tx, how) as fh:
            fh.write(json.dumps(prompt(text, ts)) + "\n")

    def do(self, name, **params):
        """One action as the task-manager's CLI. No other read-write connection may be opened meanwhile."""
        txsource.drop_listing()
        with mock.patch.object(store, "connect", side_effect=AssertionError("a second connection inside the write")):
            t = time.monotonic()
            out = actions.perform(self.conn, name, dict(params, session=self.SESS), actor="cli", via="cli",
                                  autonomous=True)
            return out, time.monotonic() - t

    def add_and_confirm(self):
        got, took = self.do("decision.add", project="none", title="Blue", topics=["ui"], author="owner", words=[self.SAID])
        self.assertEqual(got["evidence"], f"chat:{self.SESS}:u-2026-12-25T10:00:00Z")
        self.assertLess(took, 1)
        p = actions.perform(self.conn, "decision.add", {"project": "none", "title": "Green", "topics": ["ui"], "author": "task-manager",
                                                        "supersedes": [got["id"]]}, actor="cli", via="cli")
        self.assertEqual(p["state"], "proposed")
        self.say(f"Yes, {p['id']} is fine", "2999-01-01T00:00:00Z")
        got, took = self.do("decision.confirm", decision=p["id"])
        self.assertEqual((got["state"], got["evidence"]), ("active", f"chat:{self.SESS}:u-2999-01-01T00:00:00Z"))
        self.assertLess(took, 1)

    def test_the_hosts_own_command(self):
        with self.mount_mode():
            self.add_and_confirm()

    def test_over_the_bridge(self):
        self.add_and_confirm()
        self.assertEqual({c[1] for c in self.reads()}, {"afclaude"})

    def test_a_lookup_while_another_process_writes(self):
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("UPDATE driven_sessions SET config_dir='default' WHERE session_id=?", (self.SESS,))
        for mode in ("mount", "bridge"):
            txsource.drop_listing()
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {"AFCLAUDE_READERS": mode}):
                t = time.monotonic()
                self.assertEqual(txsource.row_config_dir(self.SESS), self.cfg)      # what is committed
                self.assertTrue(ka.transcript_path(self.SESS))
                self.assertLess(time.monotonic() - t, 1)
        self.conn.rollback()

    def test_the_rows_of_the_database_written_to_count(self):
        """Another database in the caller's environment can't name the folder the proof is read from."""
        import owner_words
        fake = os.path.join(self.tmp, "fake")
        os.makedirs(os.path.join(fake, "projects", "-w-x"))
        with open(os.path.join(fake, "projects", "-w-x", self.SESS + ".jsonl"), "w") as fh:
            fh.write(json.dumps(prompt("words the owner never wrote", "2026-12-25T11:00:00Z")) + "\n")
        db = os.path.join(self.tmp, "fake.db")
        with contextlib.closing(store.connect(db, create=True)) as c, store.transaction(c):
            store.upsert_driven_session(c, self.SESS, kind="review", tmux="afc-f", config_dir=fake)
        with self.mount_mode(), mock.patch.object(store, "DB_PATH", db):
            self.assertIn("fake", ka.transcript_path(self.SESS))
            self.assertEqual([m.text for m in owner_words.transcript_messages(self.conn, self.SESS)], [self.SAID])


if __name__ == "__main__":
    unittest.main()
