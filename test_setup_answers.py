#!/usr/bin/env python3
"""Tests for `afclaude setup --answers FILE --stop-before services --json` (setup_answers.py, setup_cli.run_answers, the action
install.setup_setting; phase 5d step X3b, docs/phase5e_plan.md "Brief X3b"; D-235, D-234, D-173, D-380, D-397, D-180, D-187, D-398,
D-174, D-401, D-379). Export bundles of test_export's fixture install are restored into a new data folder and working root through
test_restore_claude's stub restore kit and test_claudehome's config kit (a stub over temporary directories); the host checks are a
scripted list. No container, no real login, nothing signalled, no service started:

  the JSON contract (steps, restore_record with install_epoch, paused; stdout is the one document); a file with an unknown key, a
  missing required key or a wrong value refused; a missing optional key = as carried, refused when the bundle lacks it; a re-run
  continues after a failed step (the restore is not made twice); `--stop-before services` required and nothing started; every
  audit row after the restore is `install.*` (the driver's "used" check, tools/cutover_5e.db_facts, finds none); the password
  file read, never echoed or written, never deleted here (the driver does, D-397).

    .venv/bin/python -m unittest test_setup_answers
"""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import contextlib
import io
import json
import os
import sqlite3
import sys
import unittest
from collections.abc import Iterator
from typing import Any
from unittest import mock

import actions
import backup
import bundle_crypt
import hostcheck
import keepalive
import setup_answers
import setup_cli
import setup_steps
import setupstate
import store
import validate_restore
import workroot
from test_claudehome import ApplyStub, GUARD_BASH, GUARD_EDIT, owner_settings
from test_export import SID_A, put
from test_restore_claude import Restoring, StubRestoreKit
from test_setup_steps import outcomes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import cutover_5e  # noqa: E402

PASSWORD = "pw-never-in-any-output-0123456789"


class Answering(Restoring):
    """The old install (test_export's fixture, separate mode, plan `team`) and its bundle; a new data folder and root."""

    plan: Any = "team"

    def setUp(self) -> None:
        super().setUp()
        self.separate_dir()
        if self.plan:
            self.setting("claude_plan", self.plan)
        self.owner = os.path.join(self.tmp, "owner-root")
        put(f"{self.owner}/.claude/settings.json", json.dumps(owner_settings()).replace("{base}", self.owner))
        put(f"{self.owner}/.claude/hooks/guard-destructive-bash.sh", GUARD_BASH)
        put(f"{self.owner}/.claude/hooks/guard-sensitive-edit.sh", GUARD_EDIT)
        self.rkit = StubRestoreKit(self.new_root, other_roots=[self.owner])
        self.ckit = ApplyStub(self.ncdir, self.new_root, self.owner)
        self.check_result = outcomes()
        self.said: list[str] = []
        self.pwfile = os.path.join(self.tmp, "password")
        bundle_crypt.write_password_file(self.pwfile, PASSWORD)
        self.bundle = self.make(password=PASSWORD.encode())["path"]
        self.answers_path = os.path.join(self.tmp, "answers.json")
        self.env = {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_DATA": self.new_data}

    @contextlib.contextmanager
    def container(self) -> Iterator[None]:
        """os.environ as the one-off container has it: the data folder, the in-container mark, no test database override."""
        with mock.patch.dict(os.environ, self.env):
            os.environ.pop("AFCLAUDE_DB", None)
            yield

    def cli(self, path: str) -> int:
        """setup_cli.run_answers (what `afclaude setup --answers PATH --stop-before services --json` runs) with the stubs."""
        return setup_cli.run_answers(path, True, kit=self.ckit, restore_kit=self.rkit, checks=lambda c, names: self.check_result)

    def doc(self, **over: Any) -> dict[str, Any]:
        d: dict[str, Any] = {"version": 1, "data_dir": self.new_data, "working_root": self.new_root, "claude_config_mode": "separate",
                             "restore": {"bundle": self.bundle, "password_file": self.pwfile, "undo_history": "leave"},
                             "credentials": "carry"}
        d.update(over)
        return d

    def write(self, doc: dict[str, Any]) -> str:
        with open(self.answers_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        return self.answers_path

    def go(self, doc: dict[str, Any] | None = None, **kw: Any) -> setup_answers.Result:
        path = self.write(self.doc() if doc is None else doc)
        kw.setdefault("rkit", self.rkit)
        return setup_answers.run(path, say=self.said.append, environ=self.env, kit=self.ckit, restore_kit=kw["rkit"],
                                 checks=lambda c, names: self.check_result)

    def audit_after_restore(self) -> list[tuple[str, str]]:
        def q(c: sqlite3.Connection) -> list[tuple[str, str]]:
            since = store.get_meta(c, "restored_at")
            return [(r[0], r[1]) for r in c.execute("SELECT action, actor FROM audit_log WHERE ts >= ? ORDER BY id", (since,))]
        return self.nsql(q)  # type: ignore[no-any-return]

    def settings_written(self) -> list[str]:
        """The keys install.setup_setting wrote (the audit row's target)."""
        return [str(r[0]) for r in self.nsql(lambda c: c.execute(
            "SELECT target_id FROM audit_log WHERE action = 'install.setup_setting' ORDER BY id").fetchall())]

    def statuses(self, res: setup_answers.Result) -> dict[str, str]:
        return dict(res.steps)


class Contract(Answering):
    def test_every_step_is_done_and_the_json_has_the_contract_keys(self) -> None:
        res = self.go()
        self.assertIsNone(res.error)
        self.assertEqual(self.statuses(res), {n: "done" for n in setup_answers.STEPS})
        doc = res.doc()
        self.assertEqual(set(doc), {"steps", "restore_record", "paused", "error"})
        self.assertEqual([s["name"] for s in doc["steps"]], list(setup_answers.STEPS))
        rec = doc["restore_record"]
        self.assertEqual(rec["install_epoch"], 1)
        self.assertIs(type(rec["install_epoch"]), int)
        self.assertEqual({"install_id", "install_epoch", "restored_from", "paused", "reason", "setup_kept",
                          "new_root", "new_config_dir", "recorded_at"}, set(rec))
        mapped = self.nsql(actions.restore_record)                      # the driver hands `rec` to `validate --restore-record`
        for key in ("new_root", "new_config_dir", "recorded_at"):
            self.assertEqual(rec[key], mapped[key])
        self.assertEqual(rec["restored_from"]["kind"], "export")
        self.assertIs(doc["paused"], True)
        self.assertTrue(res.ok)
        json.dumps(doc)                                               # one plain JSON document

    def test_the_restore_record_is_the_same_on_a_rerun(self) -> None:
        first = self.go().restore_record
        second = self.go().restore_record
        self.assertEqual(first, second)
        self.assertEqual(len(self.rkit.calls), 1)                      # the Claude part was written once

    def test_the_steps_are_recorded_in_the_new_database_and_the_install_is_left_paused_and_unfinished(self) -> None:
        self.go()
        rec = self.nsql(actions.setup_state)
        self.assertEqual(list(rec["steps"]), ["data_dir", "install_mode", "host_checks", "working_root", "config_mode", "claude_plan",
                                              "provision"])
        self.assertEqual(rec["mode"], "restore")
        self.assertIsNone(rec["finished_at"])                          # login, trust, machine, time_zone, finish are the owner's
        self.assertEqual(setupstate.next_step(rec), "login")
        self.assertIs(self.nsql(lambda c: actions.get_setting(c, "automation_paused")), True)
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "working_root")), self.new_root)
        self.assertIsNotNone(self.nsql(actions.claude_config_record))   # X2's apply ran

    def test_the_cli_prints_one_json_document_on_stdout_and_the_progress_on_stderr(self) -> None:
        path = self.write(self.doc())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                self.container():
            rc = self.cli(path)
        self.assertEqual(rc, 0, err.getvalue())
        doc = json.loads(out.getvalue())
        self.assertEqual([s["status"] for s in doc["steps"]], ["done"] * len(setup_answers.STEPS))
        self.assertIn("== provision", err.getvalue())
        self.assertNotIn("==", out.getvalue())

    def test_a_failed_run_exits_1_with_the_json_and_the_reason(self) -> None:
        path = self.write(self.doc(claude_config_mode="shared"))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), self.container():
            rc = self.cli(path)
        self.assertEqual(rc, 1)
        doc = json.loads(out.getvalue())
        self.assertEqual({s["status"] for s in doc["steps"]}, {"failed", "pending"})
        self.assertIn("claude_config_mode", doc["error"])
        self.assertIn("error:", err.getvalue())
        self.assertFalse(os.path.exists(self.new_db()))


class ValidationSession(Answering):
    """Validation part B's item 7 on the database the restore setup leaves (next step `login`): the real gate and the real
    host check; only the bridge and kit checks and the tmux turn itself are stubbed."""

    def setUp(self) -> None:
        super().setUp()
        def task_manager(c: sqlite3.Connection) -> None:        # part of the old install, so the restore carries and maps it
            pid = c.execute("SELECT id FROM projects ORDER BY id LIMIT 1").fetchone()[0]
            c.execute("UPDATE projects SET manager_session=? WHERE id=?", (SID_A, pid))
            store.upsert_driven_session(c, SID_A, kind="task-manager", started_at=store.now_iso(), cwd=self.root,
                                        config_dir=self.cdir, project_id=pid)
            c.commit()
        self.sql(task_manager)
        self.bundle = self.make(password=PASSWORD.encode())["path"]
        self.assertIsNone(self.go().error)
        self.turns: list[tuple[str, str | None]] = []
        self.ckit.status = (0, json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "team",
                                           "configDirectory": self.ncdir}))
        real = hostcheck.execute

        def execute(check: hostcheck.Check, ctx: hostcheck.Ctx) -> hostcheck.Outcome:
            if check.name in ("bridge", "kit"):
                ctx.kit = {"commands": ["claude-config"], "kit_version": "stub"}
                return hostcheck.Outcome(check.name, True, "ok", "stubbed", "", 0, None)
            return real(check, ctx)

        def turn(ctx: hostcheck.Ctx, sid: str, cwd: str, config_arg: str | None, **kw: Any) -> hostcheck.Result:
            self.turns.append((cwd, config_arg))
            return hostcheck.Result("ok", "a Haiku session started in tmux, replied and was killed")

        @contextlib.contextmanager
        def budget_kit(ctx: hostcheck.Ctx) -> Iterator[Any]:
            self.ckit.expired = False
            yield self.ckit

        for obj, target, fn in ((actions, "launch_plan", testenv.real_launch_plan), (hostcheck, "execute", execute),
                                (hostcheck, "haiku_turn", turn), (hostcheck, "_budget_kit", budget_kit)):
            patch = mock.patch.object(obj, target, fn)
            patch.start()
            self.addCleanup(patch.stop)

    def item_7(self) -> validate_restore.Item:
        def q(c: sqlite3.Connection) -> validate_restore.Item:
            record = actions.restore_record(c)
            assert record is not None
            return validate_restore.item_e2e(validate_restore.Run(c, mock.Mock(), validate_restore.Probes(), record))
        return self.nsql(q)  # type: ignore[no-any-return]

    def edit_record(self, fn: Any) -> None:
        def q(c: sqlite3.Connection) -> None:
            rec = json.loads(str(store.get_meta(c, setupstate.META_KEY)))
            fn(rec)
            store.set_meta(c, setupstate.META_KEY, json.dumps(rec))
            c.commit()
        self.nsql(q)

    def launch(self, **kw: Any) -> workroot.LaunchPlan:
        return self.nsql(lambda c: actions.launch_plan(c, None, None, **kw))  # type: ignore[no-any-return]

    def part_b(self) -> list[validate_restore.Item]:
        """Part B as `afclaude validate --part b` runs and records it: the real items, gate, record and host checks; stubbed are
        the transcript lookup and the host's folder check (item 8), on top of setUp's bridge, kit and tmux turn."""
        class Probes(validate_restore.Probes):
            def bridge_readers(self) -> bool:
                return True

            def transcript(self, session_id: str) -> str | None:
                return "/stub/transcript.jsonl"

        def q(c: sqlite3.Connection) -> list[validate_restore.Item]:
            items = validate_restore.run_part(c, "b", kit=mock.Mock(), probes=Probes())
            validate_restore.record_part(c, "b", items, actor="cli", alert=mock.Mock())
            return items
        with mock.patch.object(keepalive, "check_host_dir", lambda _cwd: None):
            return self.nsql(q)  # type: ignore[no-any-return]

    def test_all_of_part_b_passes_on_the_database_the_restore_setup_leaves(self) -> None:
        items = self.part_b()
        self.assertEqual([(i.item, i.ok) for i in items], [(6, True), (7, True), (8, True)], [i.detail for i in items])
        self.assertEqual(self.nsql(lambda c: actions.restore_validation(c))["parts"]["b"]["ok"], True)

    def test_item_9_waits_for_the_runner_and_its_launch_for_the_finished_setup(self) -> None:
        def item_9(c: sqlite3.Connection) -> validate_restore.Item:
            return validate_restore.run_part(c, "c", kit=mock.Mock())[0]
        item = self.nsql(item_9)
        self.assertEqual((item.ok, item.detail), (False, validate_restore.FIRST_CONTINUE_PENDING))
        row = self.nsql(lambda c: store.get_driven_session(c, SID_A))
        self.assertTrue(row["cwd"].startswith(self.new_root), row)

        self.assertTrue(self.item_7().ok)                   # item 7's pass opens nothing for anybody else
        with self.assertRaises(workroot.SetupUnfinished):
            self.runner_launch(SID_A, row["cwd"])          # the first continue of the task-manager

        def finish(rec: dict[str, Any]) -> None:            # the owner's part of the setup
            for step in setupstate.STEPS:
                if step not in rec["steps"]:
                    rec.update(setupstate.add_step(rec, step, {}, store.now_iso()))
        self.edit_record(finish)
        self.assertEqual(self.runner_launch(SID_A, row["cwd"]).config_dir, self.ncdir)

    def runner_launch(self, sid: str, cwd: str) -> workroot.LaunchPlan:
        """keepalive's launch of a session, on the moved install's database, with the runner's bridge readers."""
        with self.container(), mock.patch.object(store, "DB_PATH", self.new_db()), \
                mock.patch.object(keepalive.txsource, "bridge_on", lambda: True):
            return keepalive.launch_place(sid, cwd)  # type: ignore[no-any-return]

    def test_item_7_starts_its_session_before_the_owner_finishes_the_setup(self) -> None:
        item = self.item_7()
        self.assertTrue(item.ok, item.detail)
        place = self.launch(for_validation=True)
        self.assertEqual(self.turns, [(self.new_root, place.config_arg)])
        self.assertEqual((place.cwd, place.config_dir), (self.new_root, self.ncdir))

    def test_every_other_launch_stays_refused(self) -> None:
        with self.assertRaisesRegex(workroot.SetupUnfinished, "next step: login"):
            self.launch()
        with self.assertRaises(workroot.SetupUnfinished):
            self.runner_launch(SID_A, self.new_root)
        outs = self.nsql(lambda c: hostcheck.run_checks(c, ["e2e"]))              # `afclaude host check e2e` by hand
        e2e = next(o for o in outs if o.name == "e2e")
        self.assertEqual(e2e.status, "fail")
        self.assertIn("setup is not finished", e2e.detail)
        self.assertEqual(self.turns, [])

    def test_an_earlier_next_step_a_new_install_and_a_damaged_record_stay_refused(self) -> None:
        saved = self.nsql(lambda c: str(store.get_meta(c, setupstate.META_KEY)))

        def refused(fn: Any, text: str) -> None:
            self.edit_record(lambda rec: (rec.clear(), rec.update(json.loads(saved)), fn(rec)))
            item = self.item_7()
            self.assertFalse(item.ok, item.detail)
            self.assertIn(text, item.detail)

        refused(lambda rec: rec["steps"].pop("provision"), "next step: provision")
        refused(lambda rec: rec.update(mode="new"), "next step: login")
        refused(lambda rec: rec["steps"].pop("working_root"), "out of order")
        refused(lambda rec: rec.update(install_epoch=rec["install_epoch"] + 1), "next step: data_dir")
        self.assertEqual(self.turns, [])

    def test_the_other_launch_checks_stay_in_force(self) -> None:
        self.nsql(lambda c: (c.execute("UPDATE settings SET value=? WHERE key='claude_config_mode'", (json.dumps("nonsense"),)),
                             c.commit()))
        item = self.item_7()
        self.assertFalse(item.ok)
        self.assertIn("the saved setting claude_config_mode is invalid", item.detail)
        self.assertEqual(self.turns, [])

    def resume(self, name: str = "automation.set", **params: Any) -> bool:
        """A person's resume on the restored install; -> still paused."""
        params = params or {"paused": False}

        def q(c: sqlite3.Connection) -> bool:
            actions.perform(c, name, params, actor="cli", via="cli")
            return bool(actions.get_setting(c, "automation_paused"))
        return self.nsql(q)  # type: ignore[no-any-return]

    def paused(self) -> bool:
        return self.nsql(lambda c: bool(actions.get_setting(c, "automation_paused")))  # type: ignore[no-any-return]

    def test_the_pause_stays_until_the_owner_finished_the_setup(self) -> None:
        self.part_b()
        self.nsql(lambda c: actions.perform(c, "install.validation", {"part": "a", "ok": True, "items": [
            {"item": 1, "name": "host", "ok": True, "detail": "stubbed"}]}, actor="cli", via="cli"))
        self.assertIsNone(self.nsql(actions.validation_pending))
        self.assertIsNone(self.nsql(actions.setup_pending))           # the runner's own check says nothing
        self.assertTrue(self.paused())
        for step, words in (("login", "signing in to Claude"), ("trust", "accepting the sessions' permissions"),
                            ("machine", "registering this server as a machine"), ("time_zone", "the time zone"),
                            ("finish", "the last step, which closes the setup")):
            text = f"automation stays paused: the setup of this restored install is not finished \\(next: {words}\\)"
            for name, params in (("automation.set", {"paused": False}),
                                 ("automation.set", {"paused": False, "force": True}),          # not the validation's
                                 ("setting.set", {"key": "automation_paused", "value": False}),
                                 ("setting.reset", {"key": "automation_paused"})):
                with self.assertRaisesRegex(ValueError, text):
                    self.resume(name, **params)
            self.assertTrue(self.paused())
            self.assertTrue(self.resume(paused=True, reason="still looking"))       # pausing is never refused
            self.edit_record(lambda rec: rec.update(setupstate.add_step(rec, step, {}, store.now_iso())))
        self.assertFalse(self.resume())

    def test_a_damaged_setup_record_keeps_the_pause_and_the_legacy_root_is_not_held(self) -> None:
        saved = self.nsql(lambda c: str(store.get_meta(c, setupstate.META_KEY)))
        self.edit_record(lambda rec: rec["steps"].pop("working_root"))
        with self.assertRaisesRegex(ValueError, "automation stays paused: meta.setup_state records steps out of order"):
            self.resume(paused=False, force=True)
        self.assertTrue(self.paused())
        self.nsql(lambda c: (store.set_meta(c, setupstate.META_KEY, saved),
                             store.put_setting(c, "working_root_origin", workroot.ORIGIN_LEGACY, "cli"), c.commit()))
        self.assertFalse(self.resume(paused=False, force=True))       # force: the validation has not run


class Refusals(Answering):
    def refused(self, doc: dict[str, Any], text: str) -> None:
        res = self.go(doc)
        self.assertIn(text, res.error or "<no error>")
        self.assertEqual(res.steps["restore"], "failed")
        self.assertFalse(res.ok)
        self.assertFalse(os.path.exists(self.new_db()))                # nothing was restored

    def test_an_unknown_key_is_refused(self) -> None:
        self.refused(self.doc(shared_dir="/x"), "keys this setup does not know: shared_dir")
        bad = self.doc()
        self.refused({**bad, "restore": {**bad["restore"], "extra": 1}}, "restore must be an object with exactly")

    def test_a_missing_required_key_is_refused_and_so_is_a_wrong_value(self) -> None:
        d = self.doc()
        del d["credentials"]
        self.refused(d, "lacks: credentials")
        self.refused(self.doc(version=2), "version 2")
        self.refused(self.doc(version=True), "version True")
        self.refused(self.doc(claude_config_mode="shared"), "claude_config_mode must be 'separate'")
        self.refused(self.doc(credentials="yes"), "credentials must be carry or none")
        bad = self.doc()
        self.refused({**bad, "restore": {**bad["restore"], "undo_history": "maybe"}}, "undo_history")
        self.refused(self.doc(data_dir="relative/dir"), "not an absolute path")
        self.refused(self.doc(claude_plan="unset"), "claude_plan")
        self.refused(self.doc(claude_plan=""), "claude_plan")
        self.refused(self.doc(claude_plan="gold"), "claude_plan")
        self.refused(self.doc(time_zone="Mars/Base"), "time_zone")
        self.refused(self.doc(time_zone=5), "time_zone must be a string")

    def test_a_file_that_is_not_json_or_not_an_object_or_not_there_is_refused(self) -> None:
        for text, why in (("{", "not JSON"), ("[]", "must be a JSON object")):
            with open(self.answers_path, "w", encoding="utf-8") as fh:
                fh.write(text)
            res = setup_answers.run(self.answers_path, say=self.said.append, environ=self.env, kit=self.ckit, restore_kit=self.rkit)
            self.assertIn(why, res.error or "")
        res = setup_answers.run(os.path.join(self.tmp, "nope.json"), say=self.said.append, environ=self.env)
        self.assertIn("can't be read", res.error or "")

    def test_the_data_folder_must_be_the_containers_and_the_run_must_be_in_the_container(self) -> None:
        self.refused(self.doc(data_dir=os.path.join(self.tmp, "other")), "this container's is")
        res = setup_answers.run(self.write(self.doc()), say=self.said.append, environ={"AFCLAUDE_DATA": self.new_data})
        self.assertIn("in the container", res.error or "")
        res = setup_answers.run(self.write(self.doc()), say=self.said.append, environ={**self.env, "AFCLAUDE_DB": "/x.db"})
        self.assertIn("AFCLAUDE_DB", res.error or "")

    def test_the_bundle_and_the_password_file_must_exist(self) -> None:
        bad = self.doc()
        self.refused({**bad, "restore": {**bad["restore"], "bundle": os.path.join(self.tmp, "no.tar")}}, "is not a file")
        self.refused({**bad, "restore": {**bad["restore"], "password_file": os.path.join(self.tmp, "no.pw")}}, "is not a file")

    def test_the_answers_and_the_bundle_must_agree_about_the_login_and_the_undo_history(self) -> None:
        self.refused(self.doc(credentials="none"), "carries the Claude login")
        self.assertFalse(os.path.lexists(self.ncdir))
        bad = self.doc()
        self.refused({**bad, "restore": {**bad["restore"], "undo_history": "take"}}, "holds no WAL archive")
        self.assertFalse(os.path.lexists(self.ncdir))
        plain = self.make(credentials=False, password=PASSWORD.encode())["path"]
        self.refused({**self.doc(), "restore": {**bad["restore"], "bundle": plain}}, "does not carry the Claude login")
        res = self.go({**self.doc(credentials="none"), "restore": {**bad["restore"], "bundle": plain}})
        self.assertIsNone(res.error)

    def test_only_the_rehearsal_flag_lets_the_restore_take_a_rehearsals_file(self) -> None:
        for accept in (False, True):
            with self.subTest(accept=accept), mock.patch.object(backup, "restore", side_effect=backup.BackupError("stop here")) as r:
                res = setup_answers.run(self.write(self.doc()), say=self.said.append, environ=self.env, kit=self.ckit,
                                        restore_kit=self.rkit, **({"accept_rehearsal": True} if accept else {}))
                self.assertEqual(res.steps["restore"], "failed")
                self.assertIs(r.call_args.kwargs["accept_rehearsal"], accept)
        argv = ["--answers", "a.json", "--stop-before", "services"]
        for extra, accept in ((list[str](), False), (["--accept-rehearsal"], True)):
            with self.subTest(argv=extra), mock.patch.object(setup_cli, "run_answers", return_value=0) as r:
                self.assertEqual(setup_cli.main([*argv, *extra]), 0)
                self.assertEqual(r.call_args.kwargs, {"accept_rehearsal": accept})
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            setup_cli.main(["--accept-rehearsal"])

    def test_a_wrong_password_restores_nothing(self) -> None:
        other = os.path.join(self.tmp, "other-pw")
        bundle_crypt.write_password_file(other, "another-password-0123456789")
        bad = self.doc()
        res = self.go({**bad, "restore": {**bad["restore"], "password_file": other}})
        self.assertEqual(res.steps["restore"], "failed")
        self.assertNotIn("another-password", res.error or "")
        self.assertFalse(os.path.exists(self.new_db()))
        self.assertFalse(os.path.lexists(self.ncdir))


class Optional(Answering):
    def test_a_plan_the_bundle_lacks_is_refused_and_the_rerun_with_the_answer_continues(self) -> None:
        self.sql(lambda c: c.execute("DELETE FROM settings WHERE key = 'claude_plan'"))
        self.bundle = self.make(password=PASSWORD.encode())["path"]
        res = self.go()
        self.assertEqual(res.steps["restore"], "done")
        self.assertEqual((res.steps["claude_plan"], res.steps["provision"]), ("failed", "pending"))
        self.assertIn("carries no Claude plan", res.error or "")
        self.assertIn("claude_plan", res.error or "")
        res = self.go(self.doc(claude_plan="max_5x"))
        self.assertIsNone(res.error)
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "claude_plan")), "max_5x")
        self.assertEqual(len(self.rkit.calls), 1)
        self.assertEqual(self.settings_written(), ["claude_config_mode", "claude_plan"])
        self.assertNotIn("setting.set", [a for a, _ in self.audit_after_restore()])

    def test_the_carried_plan_and_zone_are_taken_as_they_are_and_nothing_is_written_for_them(self) -> None:
        self.go()
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "claude_plan")), "team")
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "window_tz")), "Europe/Berlin")
        self.assertEqual(self.settings_written(), ["claude_config_mode"])      # the mode's own row; the plan and the zone are carried
        detail = self.nsql(actions.setup_state)["steps"]["claude_plan"]["detail"]
        self.assertEqual((detail["plan"], detail["time_zone"]), ("team", "Europe/Berlin"))

    def test_a_given_plan_and_zone_that_differ_are_written_as_install_actions(self) -> None:
        res = self.go(self.doc(claude_plan="pro", time_zone="Europe/London"))
        self.assertIsNone(res.error)
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "claude_plan")), "pro")
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "window_tz")), "Europe/London")
        self.assertEqual(self.settings_written(), ["claude_config_mode", "claude_plan", "window_tz"])
        self.assertNotIn("setting.set", [a for a, _ in self.audit_after_restore()])

    def test_the_action_takes_only_the_two_settings(self) -> None:
        conn = store.connect(self.db)
        try:
            for key in ("working_root", "automation_paused", "nope"):
                with self.assertRaises(ValueError):
                    actions.perform(conn, "install.setup_setting", {"key": key, "value": "x"}, actor="cli", via="cli")
            with self.assertRaises(ValueError):
                actions.perform(conn, "install.setup_setting", {"key": "claude_plan", "value": None}, actor="cli", via="cli")
            with self.assertRaises(ValueError):
                actions.perform(conn, "install.setup_setting", {"key": "claude_plan", "value": "gold"}, actor="cli", via="cli")
        finally:
            conn.close()


class Resuming(Answering):
    def test_a_failed_step_is_reported_the_later_ones_pending_and_the_rerun_continues_there(self) -> None:
        self.check_result = outcomes(bridge="fail")
        res = self.go()
        self.assertEqual(self.statuses(res), {"restore": "done", "host_checks": "failed", "working_root": "pending", "config_mode": "pending",
                                              "claude_plan": "pending", "provision": "pending", "pause": "pending"})
        self.assertIn("host checks did not pass", res.error or "")
        self.assertIsNotNone(res.restore_record)                       # the restore is done and its record is there
        self.assertIs(res.paused, True)
        self.check_result = outcomes()
        res = self.go()
        self.assertIsNone(res.error)
        self.assertEqual(set(res.steps.values()), {"done"})
        self.assertEqual(len(self.rkit.calls), 1)
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "automation_paused")), True)

    def test_a_provision_that_needs_the_owners_line_fails_without_asking(self) -> None:
        self.ckit.listed = False                                       # host.json does not list the config dir: the step would ask the owner
        res = self.go()
        self.assertEqual(res.steps["provision"], "failed")
        self.assertIn("never asks", res.error or "")
        self.assertEqual(res.steps["config_mode"], "done")
        self.ckit.listed = True
        res = self.go()
        self.assertIsNone(res.error)

    def test_a_restore_that_failed_leaves_the_folder_as_it_was_and_a_new_run_restores(self) -> None:
        bad = StubRestoreKit(self.new_root, listed=False)
        res = self.go(rkit=bad)
        self.assertEqual(self.statuses(res)["restore"], "failed")
        self.assertIn("host kit does not list", res.error or "")
        self.assertIsNone(res.restore_record)
        self.assertIsNone(res.paused)
        self.assert_nothing_restored()
        res = self.go()
        self.assertIsNone(res.error)

    def test_a_database_of_another_bundle_or_no_restore_is_refused(self) -> None:
        self.go()
        other = self.make(password=PASSWORD.encode())["path"]
        bad = self.doc()
        res = self.go({**bad, "restore": {**bad["restore"], "bundle": other}})
        self.assertIn("restore of another bundle", res.error or "")
        self.assertEqual(res.steps["restore"], "failed")
        os.remove(self.new_db())
        conn = store.connect(self.new_db(), create=True)
        conn.close()
        res = self.go()
        self.assertIn("not a restore", res.error or "")

    def test_a_rerun_after_the_restore_needs_no_password_file(self) -> None:
        self.check_result = outcomes(bridge="fail")
        self.go()
        os.remove(self.pwfile)                                          # the driver deletes it only when every step is done, but a re-run must not need it
        self.check_result = outcomes()
        res = self.go()
        self.assertTrue(res.ok, res.error)

    def test_a_failed_final_pause_is_its_own_step(self) -> None:
        self.sql(lambda c: actions.perform(c, "setting.set", {"key": "restore_starts_paused", "value": False}, actor="cli", via="cli"))
        self.bundle = self.make(password=PASSWORD.encode())["path"]
        real = actions.perform

        def perform(conn: sqlite3.Connection, name: str, *a: Any, **kw: Any) -> Any:
            if name == "automation.set":
                raise ValueError("no pause today")
            return real(conn, name, *a, **kw)
        with mock.patch.object(actions, "perform", perform):
            res = self.go()
        self.assertEqual((res.steps["restore"], res.steps["provision"], res.steps["pause"]), ("done", "done", "failed"))
        self.assertIn("no pause today", res.error or "")

    def test_a_finished_run_can_be_run_again_and_changes_nothing(self) -> None:
        self.go()
        before = self.nsql(lambda c: c.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0])
        res = self.go()
        self.assertTrue(res.ok)
        self.assertEqual(self.nsql(lambda c: c.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]), before)

    def test_an_install_that_is_not_paused_after_the_restore_is_paused_by_the_setup(self) -> None:
        self.sql(lambda c: actions.perform(c, "setting.set", {"key": "restore_starts_paused", "value": False}, actor="cli", via="cli"))
        self.bundle = self.make(password=PASSWORD.encode())["path"]
        res = self.go()
        self.assertTrue(res.ok)
        self.assertIs(res.paused, True)
        self.assertIs(res.restore_record["paused"], True)  # type: ignore[index]


class NoPrompt(unittest.TestCase):
    def test_a_question_the_file_does_not_answer_is_an_error_and_so_is_a_second_ask(self) -> None:
        ask = setup_answers.scripted_ask({setup_steps.PROMPT_CLAUDE_PLAN: "team"})
        self.assertEqual(ask(setup_steps.PROMPT_CLAUDE_PLAN), "team")
        with self.assertRaises(setup_steps.StepError):
            ask(setup_steps.PROMPT_CLAUDE_PLAN)                         # the first answer was refused: not repeated
        with self.assertRaises(setup_steps.StepError):
            ask("Press Enter when it is done: ")

    def test_stdin_is_never_read(self) -> None:
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            setup_answers.scripted_ask({})  # nothing to do: constructing it asks nothing

    def test_the_cli_takes_answers_only_with_stop_before_services_and_never_starts_anything(self) -> None:
        for argv in (["--answers", "/x.json"], ["--answers", "/x.json", "--stop-before", "other"], ["--json"],
                     ["--stop-before", "services"], ["--answers", "/x.json", "--stop-before", "services", "--env-file", "/e"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                setup_cli.main(argv)
            self.assertEqual(cm.exception.code, 2, argv)
        self.assertEqual(setup_cli.setup_answers_stop(), setup_answers.STOP_BEFORE)

    def test_the_help_names_the_flags_the_drivers_preflight_probes(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            setup_cli.main(["--help"])
        self.assertEqual(cm.exception.code, 0)
        for flag in ("--answers", "--stop-before", "--json"):
            self.assertIn(flag, out.getvalue())


class Audit(Answering):
    def test_everything_after_the_restore_is_an_install_action_and_the_drivers_used_check_finds_nothing(self) -> None:
        with mock.patch("subprocess.Popen", side_effect=AssertionError("a process was started")), \
                mock.patch("subprocess.run", side_effect=AssertionError("a process was run")):
            res = self.go()
        self.assertTrue(res.ok)
        rows = self.audit_after_restore()
        self.assertTrue(rows)
        # the restore's own settle of the runner state (D-380) is the one row that is not install.*: written as a runner, so that
        # the driver's check reads it as upkeep (UPKEEP_ACTIONS); every write setup itself makes after it is install.*
        stray = [(a, who) for a, who in rows if not a.startswith("install.")]
        self.assertEqual(stray, [("runner_state.save", "runner:restore")], "setup's own writes after the restore must be install.*")
        facts = cutover_5e.db_facts(self.new_db())
        self.assertEqual(facts["writes"], [])
        self.assertIs(facts["paused"], True)
        self.assertFalse(facts["resumed"])
        self.assertEqual(facts["install_epoch"], res.restore_record["install_epoch"])  # type: ignore[index]


class RunningRuns(Answering):
    def test_a_run_the_settle_ends_is_no_use_in_the_drivers_check(self) -> None:
        """A real-shaped run row (runner_runs, status running, as the runner's window start leaves it in a daily or move bundle)."""
        self.sql(lambda c: actions.run_begin(c, boot_id="a" * 32, job="window_start", key="k1", timeout_s=None,
                                             actor="runner:window_start", via="runner", rerun=False))
        self.bundle = self.make(password=PASSWORD.encode())["path"]
        res = self.go()
        self.assertTrue(res.ok)
        self.assertEqual(self.nsql(lambda c: [r[0] for r in c.execute("SELECT status FROM runner_runs")]), ["interrupted"])
        self.assertEqual(cutover_5e.db_facts(self.new_db())["writes"], [])     # ending a run writes no audit row; only the settle's state row


class PasswordFile(Answering):
    def test_the_password_goes_nowhere_and_the_file_is_left_for_the_driver_to_delete(self) -> None:
        mode_before = os.stat(self.pwfile).st_mode
        out, err = io.StringIO(), io.StringIO()
        path = self.write(self.doc())
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                self.container():
            self.assertEqual(self.cli(path), 0)
        self.assertTrue(os.path.isfile(self.pwfile))                   # D-397: the driver deletes it once every step is done
        self.assertEqual(os.stat(self.pwfile).st_mode, mode_before)
        needle = PASSWORD.encode()
        self.assertNotIn(PASSWORD, out.getvalue() + err.getvalue() + "\n".join(self.said))
        leaks = []
        for base in (self.new_data, self.new_root):
            for dirpath, _dirs, files in os.walk(base):
                for f in files:
                    with open(os.path.join(dirpath, f), "rb") as fh:
                        if needle in fh.read():
                            leaks.append(os.path.join(dirpath, f))
        self.assertEqual(leaks, [])
        self.assertEqual(self.nsql(lambda c: c.execute("SELECT COUNT(*) FROM audit_log WHERE before LIKE ? OR after LIKE ?",
                                                       (f"%{PASSWORD}%", f"%{PASSWORD}%")).fetchone()[0]), 0)
        self.assertNotIn(self.pwfile, json.dumps(self.nsql(actions.setup_state)))   # not even its path is kept

    def test_a_password_file_open_to_others_is_refused(self) -> None:
        os.chmod(self.pwfile, 0o644)
        res = self.go()
        self.assertEqual(res.steps["restore"], "failed")
        self.assertFalse(os.path.exists(self.new_db()))
        self.assertNotIn(PASSWORD, res.error or "")


if __name__ == "__main__":
    unittest.main()
