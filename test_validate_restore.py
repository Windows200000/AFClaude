#!/usr/bin/env python3
"""Tests for the post-restore validation (validate_restore.py, actions install.validation / validation_pending, afclaude validate;
phase 5d step X6 of docs/phase5d_plan.md §5; D-165, D-173, D-234, D-235, D-338, D-380, D-400). A restored install is built on a temp
DB through the real action install.path_map; the host kit, the host checks, the dispatcher and the transcript readers are stubs
(Probes, a stub kit): nothing reaches a bridge and nothing is signalled."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import contextlib
import io
import json
import os
import tempfile
import unittest
from typing import Any
from unittest import mock

import actions
import afclaude
import export
import hostcheck
import keepalive as ka
import setupstate
import store
import validate_restore as vr
import workroot

OLD, NEW = "/old/ws", "/srv/newroot"
CDIR = workroot.afclaude_config_dir(NEW)
SID_TM = "11111111-0000-4000-8000-00000000000a"
FILES = {"config/projects/-srv-newroot-p1/a.jsonl": "a" * 64, "config/history.jsonl": "b" * 64, "root/p1/BACKLOG.md": "c" * 64}


class StubKit:
    def __init__(self, answer: Any = None, error: Exception | None = None, commands: bool = True) -> None:
        self.answer, self.error, self.calls = answer, error, []

    def check(self) -> None:
        pass

    def host_config(self) -> dict[str, Any]:
        return {"roots": [NEW], "config_dirs": {"afc": CDIR}}

    def listing(self, *a: Any, **k: Any) -> Any:
        raise AssertionError("not used")

    state: Any = None                  # what the config dir's .claude.json holds now (bytes, or an error to raise)

    def fetch(self, scope: Any, paths: Any, dest: str) -> Any:
        if isinstance(self.state, Exception):
            raise self.state
        if self.state is None or (scope.kind, list(paths)) != ("json", [export.CLAUDE_JSON]):
            raise AssertionError("not used")
        os.makedirs(dest)
        self.fetched_to = os.path.join(dest, "0")
        with open(self.fetched_to, "wb") as f:
            f.write(self.state)
        return {export.CLAUDE_JSON: export.Fetched(self.fetched_to, "d" * 64, len(self.state), 0)}

    def verify(self, config_id: str, root_index: int, files: Any) -> dict[str, Any]:
        self.calls.append((config_id, root_index, dict(files)))
        if self.error:
            raise self.error
        if self.answer is not None:
            return dict(self.answer)
        return {"config": config_id, "root": root_index, "checked": len(files), "ok": len(files), "missing": [], "missing_count": 0,
                "mismatch": [], "mismatch_count": 0, "bad": [], "bad_count": 0}

    def auth_status(self, config_id: str) -> tuple[int, str]:
        return 0, "{}"


def outcome(name: str, status: str = "ok", detail: str = "fine") -> hostcheck.Outcome:
    return hostcheck.Outcome(name, False, status, detail, "", 1, None)


class StubProbes(vr.Probes):
    def __init__(self) -> None:
        self.checks: dict[str, tuple[str, str]] = {}
        self.dispatch: Any = "would continue 0, would clean up 0, 0 skipped (usage not read: 0 would continue)"
        self.bridge = True
        self.transcripts: dict[str, str | None] = {SID_TM: "/mirror/p1/tm.jsonl"}
        self.launch: Any = f"{NEW}/p1"
        self.recorded: str | None = f"{NEW}/p1"
        self.turn: tuple[bool, str] = (True, "a Haiku session started in tmux, replied and was killed")
        self.turns: list[tuple[str, str, str]] = []

    def host_checks(self, conn: Any, names: list[str], *, for_validation: bool = False) -> list[hostcheck.Outcome]:
        return [outcome(n, *self.checks.get(n, ("ok", "fine"))) for n in names]

    def dispatcher_dry_run(self, conn: Any) -> str:
        if isinstance(self.dispatch, Exception):
            raise self.dispatch
        return str(self.dispatch)

    def bridge_readers(self) -> bool:
        return self.bridge

    def transcript(self, session_id: str) -> str | None:
        return self.transcripts.get(session_id)

    def launch_cwd(self, conn: Any, session_id: str, path: str) -> str:
        if isinstance(self.launch, Exception):
            raise self.launch
        return str(self.launch)

    def resume_turn(self, conn: Any, session_id: str, cwd: str, config_dir: str) -> tuple[bool, str]:
        self.turns.append((session_id, cwd, config_dir))
        return self.turn

    def recorded_cwd(self, path: str) -> str | None:
        return self.recorded


class Restored(unittest.TestCase):
    def setUp(self) -> None:
        testenv.fresh_db(self)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        self.probes, self.kit = StubProbes(), StubKit()
        p = store.add_project(self.conn, "p1", None, f"{OLD}/p1")
        store.update_project(self.conn, p["id"], manager_session=SID_TM)
        store.upsert_driven_session(self.conn, SID_TM, kind="task-manager", started_at=store.now_iso(), cwd=f"{OLD}/p1",
                                    config_dir="default", project_id=p["id"])
        self.conn.commit()
        actions.perform(self.conn, "install.path_map",
                        {"map": {"prefix": [[OLD, NEW]], "exact": []}, "old_root": OLD, "new_root": NEW, "new_config_dir": CDIR,
                         "claude": {"not_restored": {"files_per_name": {"hooks": 2, "agents": 1}}}, "same_host": False, "files": FILES}, actor="cli", via="cli")
        store.set_meta(self.conn, "install_id", "iid")
        store.set_meta(self.conn, "install_epoch", "3")
        store.set_meta(self.conn, "restored_at", store.now_iso())
        store.set_meta(self.conn, "restored_from", json.dumps({"install_id": "iid", "install_epoch": 2, "created_at": "2026-12-01",
                                                               "bundle_sha256": "f" * 64, "kind": "move", "app_version": "x",
                                                               "schema_version": 1}))
        self.conn.commit()

    def run_part(self, part: str, **kw: Any) -> list[vr.Item]:
        return vr.run_part(self.conn, part, kit=kw.pop("kit", self.kit), probes=kw.pop("probes", self.probes), **kw)

    def failed(self, items: list[vr.Item]) -> dict[int, str]:
        return {i.item: i.detail for i in items if not i.ok}


class PartA(Restored):
    def test_a_good_restore_passes_items_1_to_5(self) -> None:
        items = self.run_part("a")
        self.assertEqual([(i.item, i.name) for i in items], [(1, "bundle"), (2, "database"), (3, "claude_files"), (4, "host_checks"), (5, "dispatcher")])
        self.assertEqual(self.failed(items), {})
        self.assertIn("3 bundle member(s) were deliberately not restored", items[2].detail)
        self.assertEqual(self.kit.calls, [("afc", 0, FILES)])

    def test_a_missing_file_names_the_item_and_the_file(self) -> None:
        self.kit = StubKit({"config": "afc", "root": 0, "checked": 3, "ok": 2, "missing": ["config/history.jsonl"], "missing_count": 1,
                            "mismatch": [], "mismatch_count": 0, "bad": [], "bad_count": 0})
        d = self.failed(self.run_part("a"))
        self.assertEqual(list(d), [3])
        self.assertIn("1 missing (config/history.jsonl)", d[3])

    def test_a_wrong_checksum_names_the_item_and_the_file(self) -> None:
        self.kit = StubKit({"config": "afc", "root": 0, "checked": 3, "ok": 2, "missing": [], "missing_count": 0,
                            "mismatch": ["config/projects/-srv-newroot-p1/a.jsonl"], "mismatch_count": 1, "bad": [], "bad_count": 0})
        d = self.failed(self.run_part("a"))
        self.assertEqual(list(d), [3])
        self.assertIn("another checksum (config/projects/-srv-newroot-p1/a.jsonl)", d[3])

    def test_the_state_file_the_provisioning_merges_into_may_differ_but_not_be_missing(self) -> None:
        answer = {"config": "afc", "root": 0, "checked": 3, "ok": 2, "missing": [], "missing_count": 0,
                  "mismatch": [vr.MERGED_MEMBER], "mismatch_count": 1, "bad": [], "bad_count": 0}
        self.json_keys({"top": ["projects", "userID"], "projects": [f"{NEW}/p1"]})
        self.kit = StubKit(answer)
        self.kit.state = json.dumps({"userID": "u", "theme": "dark", "projects": {f"{NEW}/p1": {}, NEW: {}}}).encode()
        items = self.run_part("a")
        self.assertEqual(self.failed(items), {})
        self.assertIn("still holds the restored keys", items[2].detail)
        self.assertFalse(os.path.exists(self.kit.fetched_to))                       # it can hold the login: not kept
        self.kit = StubKit(dict(answer, ok=1, mismatch=[vr.MERGED_MEMBER, "config/history.jsonl"], mismatch_count=2))
        d = self.failed(self.run_part("a"))[3]
        self.assertIn("1 with another checksum (config/history.jsonl)", d)
        self.kit = StubKit(dict(answer, missing=[vr.MERGED_MEMBER], missing_count=1, mismatch=[], mismatch_count=0))
        self.assertIn("1 missing", self.failed(self.run_part("a"))[3])

    def json_keys(self, keys: Any) -> None:
        rec = dict(actions.restore_record(self.conn) or {})
        rec["claude"] = dict(rec.get("claude") or {}, claude_json_keys=keys)
        store.set_meta(self.conn, "restore_record", json.dumps(rec))
        self.conn.commit()

    def test_a_state_file_that_lost_what_the_restore_wrote_fails_item_3(self) -> None:
        answer = {"config": "afc", "root": 0, "checked": 3, "ok": 2, "missing": [], "missing_count": 0,
                  "mismatch": [vr.MERGED_MEMBER], "mismatch_count": 1, "bad": [], "bad_count": 0}

        def detail(state: Any) -> str:
            self.kit = StubKit(answer)
            self.kit.state = state
            return self.failed(self.run_part("a"))[3]
        self.assertIn("no key list", detail(b"{}"))                                 # a record without the keys is no pass
        self.json_keys({"top": ["projects", "userID"], "projects": [f"{NEW}/p1"]})
        self.assertIn("does not parse", detail(b"{half"))
        self.assertIn("not a JSON object", detail(b"[]"))
        lost = detail(json.dumps({"projects": {NEW: {}}}).encode())
        self.assertIn(f"no longer holds 2 restored key(s): userID, projects[{NEW}/p1]", lost)
        self.assertIn("could not be read", detail(export.ExportError("claude-export: no")))

    def test_a_kit_answer_that_does_not_add_up_fails(self) -> None:
        self.kit = StubKit({"config": "afc", "root": 0, "checked": 3, "ok": 3, "missing": ["x"], "missing_count": 1,
                            "mismatch": [], "mismatch_count": 0, "bad": [], "bad_count": 0})
        self.assertIn("does not add up", self.failed(self.run_part("a"))[3])

    def test_a_kit_without_the_command_is_a_failed_item_naming_the_reinstall(self) -> None:
        self.kit = StubKit(error=export.KitUnavailable("kit command not available"))
        self.assertIn("new host kit", self.failed(self.run_part("a"))[3])

    def test_a_kit_error_fails_the_item(self) -> None:
        self.kit = StubKit(error=export.ExportError("claude-verify did not answer within 1800 s"))
        self.assertIn("did not answer", self.failed(self.run_part("a"))[3])

    def test_no_recorded_files_fails_item_3(self) -> None:
        store.set_meta(self.conn, "restore_files", "{}")
        self.assertIn("empty", self.failed(self.run_part("a"))[3])

    def test_a_failing_host_check_fails_item_4_naming_it(self) -> None:
        self.probes.checks["tmux"] = ("fail", "tmux-check failed")
        d = self.failed(self.run_part("a"))
        self.assertEqual(list(d), [4])
        self.assertIn("tmux: fail", d[4])

    def test_a_skipped_host_check_fails_but_a_warning_passes(self) -> None:
        self.probes.checks["machine"] = ("warn", "no machine user yet")
        items = self.run_part("a")
        self.assertEqual(self.failed(items), {})
        self.assertIn("machine", items[3].detail)
        self.probes.checks["kit"] = ("skip", "not run")
        self.assertEqual(list(self.failed(self.run_part("a"))), [4])

    def test_part_a_runs_no_login_check(self) -> None:
        seen: list[list[str]] = []
        orig = self.probes.host_checks
        self.probes.host_checks = lambda conn, names: (seen.append(list(names)), orig(conn, names))[1]       # type: ignore[method-assign]
        self.run_part("a")
        self.assertEqual(seen, [list(vr.PART_A_CHECKS)])
        self.assertNotIn("logged_in", vr.PART_A_CHECKS)

    def test_a_crashing_dispatcher_dry_run_fails_item_5(self) -> None:
        self.probes.dispatch = RuntimeError("boom")
        self.assertIn("RuntimeError: boom", self.failed(self.run_part("a"))[5])

    def test_a_database_path_outside_the_new_root_fails_item_2(self) -> None:
        self.conn.execute("UPDATE projects SET path=?", (f"{OLD}/p1",))
        self.conn.commit()
        self.assertIn("projects outside the new root", self.failed(self.run_part("a"))[2])

    def test_a_session_row_on_the_old_config_dir_fails_item_2(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir='default'")
        self.conn.commit()
        self.assertIn("not on the new root and config dir", self.failed(self.run_part("a"))[2])

    def test_an_unmapped_value_fails_item_2(self) -> None:
        rec = actions.restore_record(self.conn)
        assert rec is not None
        rec.update(unmapped_count=1, unmapped=["setting x: /elsewhere"])
        store.set_meta(self.conn, "restore_record", json.dumps(rec))
        self.assertIn("setting x", self.failed(self.run_part("a"))[2])

    def test_a_database_that_was_not_restored_fails_item_1(self) -> None:
        self.conn.execute("DELETE FROM meta WHERE key='restored_from'")
        self.conn.commit()
        self.assertIn(1, self.failed(self.run_part("a")))

    def test_a_restore_record_file_of_another_restore_fails_item_1(self) -> None:
        rec = dict(actions.restore_record(self.conn) or {}, recorded_at="2020-01-01T00:00:00")
        self.assertIn("another restore's", self.failed(self.run_part("a", file_record=rec))[1])
        self.assertEqual(self.failed(self.run_part("a", file_record=actions.restore_record(self.conn))), {})

    def test_no_restore_record_is_an_error_not_a_pass(self) -> None:
        self.conn.execute("DELETE FROM meta WHERE key='restore_record'")
        self.conn.commit()
        with self.assertRaises(vr.ValidateError):
            self.run_part("a")


class PartB(Restored):
    def test_a_good_restore_passes_items_6_to_8(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        items = self.run_part("b")
        self.assertEqual([(i.item, i.name) for i in items], [(6, "login"), (7, "e2e_session"), (8, "resume_lookup")])
        self.assertEqual(self.failed(items), {})

    def test_a_logged_out_config_dir_fails_item_6(self) -> None:
        self.probes.checks["logged_in"] = ("fail", "AFClaude's own Claude folder is not logged in")
        d = self.failed(self.run_part("b"))
        self.assertIn(6, d)
        self.assertIn("not logged in", d[6])

    def test_a_warning_login_fails_item_6(self) -> None:
        self.probes.checks["logged_in"] = ("warn", "logged in with an API key")
        self.assertIn(6, self.failed(self.run_part("b")))

    def test_a_failing_e2e_fails_item_7(self) -> None:
        self.probes.checks["e2e"] = ("fail", "no reply within 120 s")
        self.assertIn("no reply", self.failed(self.run_part("b"))[7])

    def test_a_task_manager_row_on_another_config_dir_fails_item_8(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir='default'")
        self.conn.commit()
        self.assertIn("not the new config dir", self.failed(self.run_part("b"))[8])

    def test_a_transcript_not_found_fails_item_8(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        self.probes.transcripts = {}
        self.assertIn("no transcript with that id", self.failed(self.run_part("b"))[8])

    def test_a_launch_cwd_from_the_transcript_fails_item_8(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        self.probes.launch, self.probes.recorded = f"{OLD}/p1", f"{OLD}/p1"
        d = self.failed(self.run_part("b"))[8]
        self.assertIn("would launch it in /old/ws/p1, not in its row's mapped cwd /srv/newroot/p1", d)
        self.assertIn("must come from the row", d)

    def test_the_repo_fallback_is_a_failure_even_though_it_may_lie_under_the_root(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        self.probes.launch = f"{NEW}/afclaude-checkout"             # a repo under the new root: still not this task-manager's cwd
        self.assertIn("not in its row's mapped cwd", self.failed(self.run_part("b"))[8])

    def test_a_row_cwd_outside_the_new_root_or_empty_fails_item_8(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir=?, cwd=?", (CDIR, "/elsewhere/p1"))
        self.conn.commit()
        self.assertIn("is not under the new root", self.failed(self.run_part("b"))[8])
        self.conn.execute("UPDATE driven_sessions SET cwd=NULL")
        self.conn.commit()
        self.assertIn("row cwd is empty", self.failed(self.run_part("b"))[8])

    def test_a_launch_cwd_error_is_the_failure_detail_of_item_8(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        for exc in (ka.LaunchCwdGone("/srv/newroot/p1 is not an existing directory"),
                    ka.LaunchCwdError("/srv/newroot/p1 could not be checked on the host")):
            self.probes.launch = exc
            with self.subTest(exc=exc):
                self.assertIn(str(exc), self.failed(self.run_part("b"))[8])

    def test_the_real_launch_cwd_probe_takes_the_row_cwd_and_checks_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.conn.execute("UPDATE driven_sessions SET cwd=?", (d,))
            self.assertEqual(vr.Probes().launch_cwd(self.conn, SID_TM, "/no/transcript.jsonl"), d)
        with self.assertRaises(ka.LaunchCwdGone):                    # the directory is removed now
            vr.Probes().launch_cwd(self.conn, SID_TM, "/no/transcript.jsonl")

    def test_resume_turn_runs_per_task_manager_in_the_launch_cwd_and_fails_item_8(self) -> None:
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        self.assertEqual(self.failed(self.run_part("b", resume_turn=True)), {})
        self.assertEqual(self.probes.turns, [(SID_TM, f"{NEW}/p1", CDIR)])
        self.probes.turns.clear()
        self.run_part("b")
        self.assertEqual(self.probes.turns, [])                     # never without the flag
        self.probes.turn = (False, "no reply within 150 s")
        self.assertIn("the --resume turn failed: no reply within 150 s", self.failed(self.run_part("b", resume_turn=True))[8])

    def test_the_real_resume_turn_asks_for_no_tools_and_reports_a_too_big_context(self) -> None:
        seen: list[dict[str, Any]] = []

        def turn(ctx: Any, sid: str, cwd: str, cfg: Any, **kw: Any) -> hostcheck.Result:
            seen.append(dict(sid=sid, cwd=cwd, cfg=cfg, **kw))
            return hostcheck.Result("fail", "the session's context is too big for Haiku: Error: prompt is too long")
        with mock.patch.object(hostcheck, "haiku_turn", turn):
            ok, detail = vr.Probes().resume_turn(self.conn, SID_TM, f"{NEW}/p1", CDIR)
        self.assertEqual((ok, seen), (False, [{"sid": SID_TM, "cwd": f"{NEW}/p1", "cfg": CDIR, "new": False, "no_tools": True}]))
        self.assertIn("too big for Haiku", detail)
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        self.probes.turn = (ok, detail)
        self.assertIn("too big for Haiku", self.failed(self.run_part("b", resume_turn=True))[8])

    def test_resume_turn_belongs_to_part_b(self) -> None:
        with self.assertRaises(vr.ValidateError):
            self.run_part("a", resume_turn=True)

    def test_readers_not_in_bridge_mode_fail_item_8(self) -> None:
        self.probes.bridge = False
        self.assertIn("AFCLAUDE_READERS", self.failed(self.run_part("b"))[8])

    def test_no_task_manager_fails_item_8(self) -> None:
        self.conn.execute("UPDATE projects SET manager_session=NULL")
        self.conn.commit()
        self.assertIn("no project has a task-manager", self.failed(self.run_part("b"))[8])


class PartC(Restored):
    def test_part_c_is_pending_until_the_runner_records_it(self) -> None:
        items = self.run_part("c")
        self.assertEqual((items[0].item, items[0].ok), (9, False))
        self.assertIn("not recorded automatically", items[0].detail)

    def test_the_runners_record_is_read(self) -> None:
        actions.perform(self.conn, "install.validation", {"part": "c", "ok": True, "items": [
            {"item": 9, "name": "first_continue", "ok": True, "detail": "resumed, transcript grows in the new dir"}]},
            actor="runner:x", via="runner")
        items = self.run_part("c")
        self.assertEqual((items[0].ok, items[0].detail), (True, "resumed, transcript grows in the new dir"))


class Record(Restored):
    def setUp(self) -> None:
        super().setUp()                 # the owner finished the setup: what holds the resume here is the validation
        rec = setupstate.empty("iid", 3)
        for step in setupstate.STEPS:
            rec = setupstate.add_step(rec, step, {"mode": "restore"} if step == "install_mode" else {}, store.now_iso())
        store.set_meta(self.conn, setupstate.META_KEY, json.dumps(rec))
        self.conn.commit()

    def test_a_failed_item_pauses_with_the_item_named_and_stores_the_result(self) -> None:
        self.probes.checks["tmux"] = ("fail", "x")
        items = self.run_part("a")
        sent: list[Any] = []
        vr.record_part(self.conn, "a", items, alert=lambda *a, **k: sent.append(a))
        self.assertTrue(actions.get_setting(self.conn, "automation_paused"))
        self.assertIn("item 4 host_checks", actions.get_setting(self.conn, "automation_paused_reason"))
        self.assertEqual(len(sent), 1)
        val = actions.restore_validation(self.conn)
        assert val is not None
        self.assertFalse(val["parts"]["a"]["ok"])
        self.assertIn("part A failed", actions.validation_pending(self.conn) or "")
        self.assertIn("item 4 host_checks", actions.validation_pending(self.conn) or "")

    def test_the_pause_is_not_lifted_until_parts_a_and_b_passed(self) -> None:
        actions.perform(self.conn, "automation.set", {"paused": True, "reason": "restored"}, actor="cli", via="cli")
        with self.assertRaises(ValueError) as cm:
            actions.perform(self.conn, "automation.set", {"paused": False}, actor="cli", via="cli")
        self.assertIn("has not run", str(cm.exception))
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        vr.record_part(self.conn, "a", self.run_part("a"))
        with self.assertRaises(ValueError) as cm:
            actions.perform(self.conn, "automation.set", {"paused": False}, actor="cli", via="cli")
        self.assertIn("part B has not run", str(cm.exception))
        vr.record_part(self.conn, "b", self.run_part("b"))
        self.assertIsNone(actions.validation_pending(self.conn))
        actions.perform(self.conn, "automation.set", {"paused": False}, actor="cli", via="cli")
        self.assertFalse(actions.get_setting(self.conn, "automation_paused"))

    def test_a_plain_setting_write_does_not_lift_it_either(self) -> None:
        """`setting set automation_paused false` and `setting reset` are resumes too: the same refusal as `automation resume`, no force."""
        def tries() -> list[str]:
            out = []
            for action, params in (("setting.set", {"key": "automation_paused", "value": False}),
                                   ("setting.reset", {"key": "automation_paused"})):
                with self.assertRaises(ValueError, msg=action) as cm:
                    actions.perform(self.conn, action, params, actor="cli", via="cli")
                self.assertTrue(actions.get_setting(self.conn, "automation_paused"), action)
                out.append(str(cm.exception))
            return out
        actions.perform(self.conn, "automation.set", {"paused": True, "reason": "restored"}, actor="cli", via="cli")
        self.assertTrue(all("has not run" in t and "--force-unvalidated" in t for t in tries()))
        self.conn.execute("UPDATE driven_sessions SET config_dir=?", (CDIR,))
        self.conn.commit()
        vr.record_part(self.conn, "a", self.run_part("a"))
        self.assertTrue(all("part B has not run" in t for t in tries()))
        store.set_meta(self.conn, "restore_validation", "{not json")
        self.conn.commit()
        self.assertTrue(all("automation stays paused" in t for t in tries()))              # a damaged record is no pass (D-235)
        self.conn.execute("DELETE FROM meta WHERE key='restore_validation'")
        self.conn.commit()
        for part in ("a", "b"):
            vr.record_part(self.conn, part, self.run_part(part))
        actions.perform(self.conn, "setting.set", {"key": "automation_paused", "value": False}, actor="cli", via="cli")
        self.assertFalse(actions.get_setting(self.conn, "automation_paused"))

    def test_force_lifts_it_for_a_person_not_an_agent(self) -> None:
        actions.perform(self.conn, "automation.set", {"paused": True, "reason": "restored"}, actor="cli", via="cli")
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "automation.set", {"paused": False, "force": True}, actor="cli", via="cli", autonomous=True)
        actions.perform(self.conn, "automation.set", {"paused": False, "force": True}, actor="cli", via="cli")
        self.assertFalse(actions.get_setting(self.conn, "automation_paused"))

    def test_force_counts_for_the_principal_not_for_the_autonomy_flag(self) -> None:
        actions.perform(self.conn, "automation.set", {"paused": True, "reason": "restored"}, actor="cli", via="cli")
        for actor in ("agent:abc", "task-manager:abc", "runner:x"):
            with self.assertRaises(ValueError, msg=actor):
                actions.perform(self.conn, "automation.set", {"paused": False, "force": True}, actor=actor, via="cli")
        self.assertTrue(actions.get_setting(self.conn, "automation_paused"))

    def test_force_lifts_a_damaged_record_with_a_message_and_plain_resume_does_not(self) -> None:
        actions.perform(self.conn, "automation.set", {"paused": True, "reason": "restored"}, actor="cli", via="cli")
        store.set_meta(self.conn, "restore_validation", "{not json")
        self.conn.commit()
        with self.assertRaises(ValueError) as cm:
            actions.perform(self.conn, "automation.set", {"paused": False}, actor="cli", via="cli")
        self.assertIn("automation stays paused", str(cm.exception))
        self.assertIn("--force-unvalidated", str(cm.exception))
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "automation.set", {"paused": False, "force": True}, actor="agent:abc", via="cli")
        actions.perform(self.conn, "automation.set", {"paused": False, "force": True}, actor="cli", via="cli")
        self.assertFalse(actions.get_setting(self.conn, "automation_paused"))
        row = self.conn.execute("SELECT * FROM audit_log WHERE action='automation.set' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIn("forced_unvalidated", str(tuple(row)))

    def test_an_install_without_a_restore_record_resumes_as_before(self) -> None:
        self.conn.execute("DELETE FROM meta WHERE key='restore_record'")
        self.conn.commit()
        actions.perform(self.conn, "automation.set", {"paused": True, "reason": "x"}, actor="cli", via="cli")
        actions.perform(self.conn, "automation.set", {"paused": False}, actor="cli", via="cli")

    def test_a_validation_of_another_restore_does_not_count(self) -> None:
        vr.record_part(self.conn, "a", self.run_part("a"))
        rec = actions.restore_record(self.conn)
        assert rec is not None
        store.set_meta(self.conn, "restore_record", json.dumps(dict(rec, recorded_at="2099-01-01T00:00:00")))
        self.assertIn("has not run for this restore", actions.validation_pending(self.conn) or "")

    def test_install_validation_refuses_a_wrong_ok_and_a_bad_item(self) -> None:
        good = {"item": 9, "name": "first_continue", "ok": True, "detail": "d"}
        for params in ({"part": "z", "ok": True, "items": [good]}, {"part": "c", "ok": False, "items": [good]},
                       {"part": "c", "ok": True, "items": [dict(good, extra=1)]}, {"part": "c", "ok": True, "items": []}):
            with self.assertRaises(ValueError):
                actions.perform(self.conn, "install.validation", params, actor="cli", via="cli")

    def test_status_text_shows_the_result_and_what_keeps_the_pause(self) -> None:
        self.assertIn("part A: not run", vr.status_text(self.conn))
        self.probes.checks["tmux"] = ("fail", "x")
        vr.record_part(self.conn, "a", self.run_part("a"), alert=lambda *a, **k: None)
        txt = vr.status_text(self.conn)
        self.assertIn("part A: FAILED", txt)
        self.assertIn("FAIL item 4 host_checks", txt)
        self.assertIn("the pause stays", txt)


class Cli(Restored):
    def main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(vr, "BridgeVerifyKit", lambda: self.kit), mock.patch.object(vr, "Probes", lambda: self.probes), \
                mock.patch.object(vr.failstop, "fail"):
            try:
                rc = vr.main(list(argv))
            except SystemExit as e:
                rc = int(e.code or 0)
        return rc, out.getvalue(), err.getvalue()

    def test_the_json_contract_and_exit_codes(self) -> None:
        rc, out, _ = self.main("--part", "a", "--json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["part"], doc["ok"]), (0, "a", True))
        self.assertEqual([set(i) for i in doc["items"]], [{"item", "name", "ok", "detail"}] * 5)
        self.probes.checks["bridge"] = ("fail", "no ssh")
        rc, out, _ = self.main("--part", "a", "--json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["ok"], [i["item"] for i in doc["items"] if not i["ok"]]), (1, False, [4]))

    def test_part_c_exits_1_until_recorded_and_stores_nothing(self) -> None:
        rc, out, _ = self.main("--part", "c", "--json")
        self.assertEqual((rc, json.loads(out)["ok"]), (1, False))
        self.assertIsNone(actions.restore_validation(self.conn))

    def test_a_restore_record_file_is_accepted_whole_or_as_setups_stdout(self) -> None:
        rec = actions.restore_record(self.conn)
        for doc in (rec, {"steps": [], "restore_record": rec, "paused": True}):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                json.dump(doc, fh)
            self.addCleanup(os.unlink, fh.name)
            rc, out, _ = self.main("--part", "a", "--json", "--restore-record", fh.name)
            self.assertEqual((rc, json.loads(out)["ok"]), (0, True))

    def test_no_restore_record_exits_2(self) -> None:
        self.conn.execute("DELETE FROM meta WHERE key='restore_record'")
        self.conn.commit()
        rc, out, err = self.main("--part", "a", "--json")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("nothing to validate", err)

    def test_a_result_that_is_proposed_or_refused_exits_2(self) -> None:
        for exc in (actions.Proposed(1, None, "a proposal"), actions.Forbidden("not the owner")):
            with mock.patch.object(actions, "perform", side_effect=exc):
                rc, out, err = self.main("--part", "a", "--json")
            self.assertEqual((rc, out), (2, ""))
            self.assertIn("was not recorded", err)

    def test_the_actor_is_the_real_principal_not_a_hard_coded_cli(self) -> None:
        seen: list[str] = []
        real = actions.perform

        def spy(conn: Any, name: str, params: Any, **kw: Any) -> Any:
            seen.append(kw["actor"])
            return real(conn, name, params, **kw)
        with mock.patch.object(vr.identity, "cli_actor", lambda *a, **k: "user:7"), mock.patch.object(actions, "perform", spy):
            self.main("--part", "a", "--json")
        self.assertEqual(seen, ["user:7"])

    def test_resume_turn_is_part_b_only(self) -> None:
        rc, out, err = self.main("--part", "a", "--json", "--resume-turn")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("part b", err)
        self.assertIn("--resume-turn", self.main("--help")[1])

    def test_status(self) -> None:
        rc, out, _ = self.main("--status")
        self.assertEqual(rc, 0)
        self.assertIn("restore: into /srv/newroot", out)

    def test_it_is_a_real_route(self) -> None:
        self.assertEqual(afclaude.resolve(["validate", "--help"])[-2:], [os.path.join(afclaude.CODE_DIR, "validate_restore.py"), "--help"][-2:])
        self.assertEqual(afclaude.resolve(["status"])[-2:], [os.path.join(afclaude.CODE_DIR, "validate_restore.py"), "--status"])


if __name__ == "__main__":
    unittest.main()
