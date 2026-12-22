#!/usr/bin/env python3
"""Tests for the move fence, `create --move` and `unfence` on the old server (phase 5c B6 brief 2 of
docs/phase5c_b6_plan.md; D-375, D-379, D-234, D-235; temp DBs and directories only).

Without Litestream: the fence after a move (every write path refuses with kind `fence` and the move wording, reads go
on, it never goes stale, failstop only logs, `maintenance end` refuses it, `unfence` and its audit), the long-lived
processes (exit 77, the entrypoint idles), `store.py fence-status`, "no write lost" (a writer process against a
move), the choice (D-375/D-379), the failure states of each step, the refusals of step 0, the sources that write
the database without `store`. With the real binary (AFCLAUDE_LITESTREAM or `litestream` on the PATH; skipped with
that reason when absent): `catch_up` and a "take" move (frames written while Litestream was down are in the bundle's
archive; kept lineages inside the retention carried, an older one left behind; a Litestream that can't catch up
fails the move). No test signals a process but the Litestream child it started."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

import actions
import backup
import bundle_crypt
import export
import failstop
import move
import rollback
import runner
import store
import test_export as te
import test_rollback as tr
import wal_archive

HERE = os.path.dirname(os.path.abspath(__file__))
UTC = timezone.utc
NEED_BIN = tr.NEED_BIN
BIN = tr.BIN


class MoveBase(tr.Base):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.tmp, "out")
        self.fail = mock.patch.object(failstop, "fail", return_value={"alerted": True})
        self.fail_mock = self.fail.start()
        self.addCleanup(self.fail.stop)
        self.addCleanup(store._FENCE_HELD.clear)
        self.pwf = os.path.join(self.tmp, "move.pw")         # every move file is password-protected (D-381): the CLI tests' file
        bundle_crypt.write_password_file(self.pwf, testenv.MOVE_PW.decode())

    def mv(self, choice="leave", **kw):
        kw.setdefault("alive", lambda name: False)
        kw.setdefault("wait", 2)
        kw.setdefault("actor", "cli")
        kw.setdefault("password", testenv.MOVE_PW)
        return move.move(self.out, self.db, choice, **kw)

    def setting(self, key):
        conn = store.connect(self.db)
        try:
            return actions.get_setting(conn, key)
        finally:
            conn.close()

    def meta(self, key):
        c = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return r[0] if r else None
        finally:
            c.close()

    def audit(self, action):
        c = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return c.execute("SELECT actor, target_id, after FROM audit_log WHERE action=?", (action,)).fetchall()
        finally:
            c.close()

    def audit_rows(self, action):
        c = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return [tuple(r) for r in c.execute("SELECT * FROM audit_log WHERE action=?", (action,))]
        finally:
            c.close()

    def partials(self):
        return [n for n in os.listdir(self.out) if n.endswith(".partial") or n.startswith(".backup-")] \
            if os.path.isdir(self.out) else []


class Fence(MoveBase):
    def test_after_the_move_every_write_path_refuses_with_the_move_wording_and_reads_go_on(self):
        self.add("before")
        res = self.mv()
        f = store.fence_read(self.db)
        self.assertEqual((f["kind"], f["phase"]), ("move", "moved"))
        self.assertTrue(os.path.isfile(res["bundle"]))
        self.assertIsNotNone(store.fence_blocks(self.db))             # this process no longer holds it either
        writes = [lambda: self.add("after"),
                  lambda: store.transaction(self.conn).__enter__(),
                  lambda: self.conn.execute("INSERT INTO meta(key, value) VALUES ('x', 'y')"),
                  lambda: self.conn.executemany("UPDATE meta SET value=? WHERE key=?", [("a", "b")]),
                  lambda: store.migrate(self.db)]
        for w in writes:
            with self.assertRaises(store.FenceActive) as cm:
                w()
            self.assertEqual(cm.exception.kind, "fence")
            self.assertTrue(cm.exception.moved)
            self.assertIn("moved to another server", str(cm.exception))
            self.assertIn("read-only for good", str(cm.exception))
        self.assertEqual(self.titles(self.db), ["before"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)    # reads go on
        err = store.report_db_error(cm.exception, actor="cli", action="task.add")
        self.assertIn("moved to another server", err.escalation)
        h = store.handback(err)
        self.assertIn("moved to another server", h["next_step"])
        self.assertNotIn("maintenance status` shows no fence", h["next_step"])
        self.assertIn("moved to another server", store.handback_text(err))
        self.assertEqual(store.fence_stale(f, self.db), False)

    def test_other_processes_a_cli_and_the_hooks_meet_the_move_wording(self):
        self.mv()
        env = dict(os.environ, AFCLAUDE_DB=self.db)
        code = ("import sys, actions, store\n"
                "c = store.connect(sys.argv[1])\n"
                "try:\n"
                "    actions.perform(c, 'task.add', {'title': 'x', 'project': 'P'}, actor='cli', via='cli')\n"
                "except store.DBError as e:\n"
                "    print('KIND', e.kind, store.handback(e)['next_step'][:40])\n")
        out = subprocess.run([sys.executable, "-c", code, self.db], cwd=HERE, capture_output=True, text=True,
                             timeout=60, env=env)
        self.assertIn("KIND fence This install moved to another", out.stdout, out.stderr)
        r = subprocess.run([sys.executable, os.path.join(HERE, "tasks.py"), "add", "from a cli"], cwd=HERE,
                           capture_output=True, text=True, timeout=60, env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("moved to another server", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        for argv in (["decisions.py", "hook", "--part", "1", "--of", "3"],
                     ["keepalive.py", "--session-rules", "afclaude"]):      # the SessionStart hooks: no traceback
            h = subprocess.run([sys.executable, os.path.join(HERE, argv[0]), *argv[1:]], cwd=HERE, input="{}",
                               capture_output=True, text=True, timeout=60, env=env)
            self.assertNotIn("Traceback", h.stderr, argv)
        self.assertEqual(self.titles(self.db), [])

    def test_an_mcp_tool_hands_back_the_move_wording_with_no_alert(self):
        import mcp_server
        self.mv()
        err = store.FenceActive(store.fence_message(store.fence_read(self.db)), moved=True)
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}), mock.patch.object(store, "NOTIFY", mock.Mock()) as notify:
            tool_error = mcp_server.db_error(err, "afclaude_add_task", {"title": "x"})
        body = json.loads(str(tool_error))["error"]
        self.assertEqual(body["kind"], "fence")
        self.assertIn("moved to another server", body["message"])
        self.assertIn("read-only for good", body["next_step"])
        self.assertTrue(body["escalation"].startswith("none"))
        notify.assert_not_called()

    def test_the_fence_never_goes_stale_and_failstop_only_logs(self):
        self.mv()
        old = store.iso_ms(store._utcnow() - timedelta(days=1))
        f = store.fence_read(self.db)
        f["since"] = old
        with open(store.fence_file(self.db), "w", encoding="utf-8") as fh:
            json.dump(f, fh)
        notify = mock.Mock()
        with mock.patch.object(store, "NOTIFY", notify):
            f = store.fence_read(self.db)
            self.assertFalse(store.fence_stale(f, self.db))
            self.assertIsNone(store.fence_alert_if_stale(f, self.db))
            logs = []
            self.assertTrue(store.fence_startup_check("runner", self.db, log=logs.append))
            self.assertIn("exiting (77)", logs[0])
            self.assertEqual(len(logs), 1)                                   # no "older than 30 min" line
        notify.assert_not_called()
        self.assertFalse(os.path.exists(store.fallback_path(self.db)))
        self.fail.stop()                                                     # the real failstop
        try:
            alert = mock.Mock()
            logs = []
            with mock.patch.object(store, "DB_PATH", self.db), \
                    mock.patch.object(failstop, "_set_pause", return_value=None) as pause:
                out = failstop.fail("inbox_worker", "a job failed", "boom", log=logs.append, alert=alert)
        finally:
            self.fail.start()
        alert.assert_not_called()
        pause.assert_not_called()
        self.assertTrue(out["fenced"])
        self.assertIn("moved to another server", logs[-1])

    def test_a_rollback_fence_still_goes_stale_and_has_no_kind_move(self):
        tr.foreign_fence(self.db, since=store.iso_ms(store._utcnow() - timedelta(hours=2)))
        f = store.fence_read(self.db)
        self.assertEqual(store.fence_kind(f), "rollback")
        self.assertTrue(store.fence_stale(f, self.db))
        tr.foreign_fence(self.db, kind="move", since=store.iso_ms(store._utcnow() - timedelta(hours=2)))
        self.assertFalse(store.fence_stale(store.fence_read(self.db), self.db))
        with self.assertRaises(ValueError):
            store.fence_acquire(self.db, "x", kind="nonsense")

    def test_maintenance_end_refuses_a_move_fence_and_unfence_is_the_way_back(self):
        self.mv()
        with self.assertRaisesRegex(rollback.RollbackError, "unfence"):
            rollback.maintenance_end(self.db)
        with self.assertRaisesRegex(rollback.RollbackError, "unfence"):
            rollback.maintenance_end(self.db, force=True)
        with self.assertRaisesRegex(move.MoveError, "--new-server-not-running"):
            move.unfence(self.db)
        self.assertIsNotNone(store.fence_read(self.db))
        bundle = self.meta("moved_bundle")
        self.assertTrue(bundle.startswith("afclaude-move-"))
        res = move.unfence(self.db, confirmed=True, actor="cli")
        self.assertEqual(res["ended"]["kind"], "move")
        self.assertIsNone(store.fence_read(self.db))
        self.add("works again")
        self.assertEqual(self.titles(self.db), ["works again"])
        self.assertIsNone(self.meta("moved_at"))                              # the moved_* meta is cleared ...
        row = self.audit("install.unfenced")                                  # ... and the audit row keeps the bundle
        self.assertEqual(len(row), 1)
        self.assertIn(bundle, str(self.audit_rows("install.unfenced")))
        self.assertEqual(len(self.audit("install.moved")), 1)
        self.assertTrue(self.setting("automation_paused"))                    # automation stays paused
        conn = store.connect(self.db)                                         # and the runner state is settled (D-380)
        try:
            self.assertTrue(actions.runner_state_get(conn)["clean_exit"])
        finally:
            conn.close()
        with self.assertRaisesRegex(move.MoveError, "no fence"):
            move.unfence(self.db, confirmed=True)

    def roles_on(self):
        p = mock.patch.object(actions, "roles_mode", return_value="on")      # the matrix decides alone (D-346)
        p.start()
        self.addCleanup(p.stop)

    def test_unfence_is_for_a_human_owner_and_refused_before_the_fence_ends_d383(self):
        self.mv()
        self.roles_on()
        for actor in ("agent:s-worker", "runner:rollback", "task-manager:s-tm"):
            with self.assertRaises(actions.RoleRefusal, msg=actor):
                move.unfence(self.db, confirmed=True, actor=actor)
            f = store.fence_read(self.db)
            self.assertEqual((f["kind"], f["phase"]), ("move", "moved"), actor)    # the fence is unchanged
            self.assertIsNotNone(self.meta("moved_at"), actor)
        self.assertEqual(self.audit("install.unfenced"), [])
        self.assertEqual(move.unfence(self.db, confirmed=True, actor="cli")["ended"]["kind"], "move")   # the host owner

    def test_unfence_in_shadow_applies_the_old_owner_only_rule_before_the_fence_ends(self):
        self.mv()
        self.assertEqual(actions.roles_mode(store.connect(self.db)), "shadow")      # the fallback, not D-346's `on`
        with mock.patch.object(actions, "is_autonomous", return_value=True):         # what perform's old rule asks
            with self.assertRaisesRegex(actions.Forbidden, "autonomous"):
                move.unfence(self.db, confirmed=True, actor="agent:s-worker")
        f = store.fence_read(self.db)
        self.assertEqual((f["kind"], f["phase"]), ("move", "moved"))                # refused before anything changed
        self.assertIsNotNone(self.meta("moved_at"))
        self.assertEqual(self.audit("install.unfenced"), [])

    def test_unfence_with_moved_at_set_and_no_fence_only_writes_the_record(self):
        bundle = self.mv()["bundle"]
        store.fence_release(self.db, None)                    # the install.unfenced write failed after the release
        store._FENCE_HELD.clear()
        self.roles_on()
        with self.assertRaises(actions.RoleRefusal):          # the owner-only check comes first here too
            move.unfence(self.db, confirmed=True, actor="agent:s-worker")
        self.assertIsNotNone(self.meta("moved_at"))
        res = move.unfence(self.db, confirmed=True, actor="cli")
        self.assertIsNone(res["ended"])
        self.assertIn("only the moved record", res["note"])
        self.assertIsNone(self.meta("moved_at"))
        self.assertIn(bundle, str(self.audit_rows("install.unfenced")))
        with self.assertRaisesRegex(move.MoveError, "no fence to end"):   # nothing left to clear
            move.unfence(self.db, confirmed=True, actor="cli")

    def test_a_refused_actor_is_turned_away_in_step_0_before_the_fence_d383(self):
        self.roles_on()
        with self.assertRaises(actions.RoleRefusal):
            self.mv(actor="agent:s-worker")
        self.assertIsNone(store.fence_read(self.db))
        self.assertFalse(self.setting("automation_paused"))                        # nothing was paused or drained
        self.assertEqual(self.fail_mock.call_count, 0)
        self.assertEqual(self.partials(), [])
        self.assertEqual(os.listdir(self.out) if os.path.isdir(self.out) else [], [])
        self.assertEqual(self.mv()["fence"][-12:], ".maintenance")                  # the host owner moves

    def test_a_dry_run_and_the_second_move_refuse_while_moved_at_is_set_l2(self):
        self.mv()
        store.fence_release(self.db, None)                    # a failed unfence: the fence gone, moved_* still set
        store._FENCE_HELD.clear()
        for fn in (lambda: self.mv(), ):
            with self.assertRaisesRegex(move.MoveError, "already moved.*unfence"):
                fn()
        self.assertEqual(len([n for n in os.listdir(self.out) if n.endswith(".tar.gz.enc")]), 1)   # no second bundle
        self.assertIsNone(store.fence_read(self.db))

    def test_unfence_refuses_while_a_move_holds_the_locks_l3(self):
        self.mv()
        fds = rollback.hold_locks(rollback.data_dir(self.db), wait=0)            # what a running move holds
        try:
            with self.assertRaisesRegex(move.MoveError, "still running"):
                move.unfence(self.db, confirmed=True, actor="cli")
        finally:
            for fd in fds:
                os.close(fd)
        self.assertEqual(store.fence_read(self.db)["kind"], "move")
        self.assertIsNotNone(self.meta("moved_at"))
        move.unfence(self.db, confirmed=True, actor="cli")

    def test_the_cli_prints_one_error_line_for_a_wal_archive_error_l1(self):
        err = io.StringIO()
        with mock.patch.object(move, "move", side_effect=wal_archive.WalArchiveError("litestream is missing")), \
                mock.patch("sys.stderr", err):
            code = move.main(["create", "--move", "--out", self.out, "--db", self.db, "--undo-history", "leave", "--password-file", self.pwf])
        self.assertEqual(code, 1)
        self.assertEqual(err.getvalue().strip(), "error: litestream is missing")

    def test_web_and_mcp_health_report_the_move_fence_l5(self):
        import mcp_service
        import web
        self.mv()
        for name, call in (("web", lambda: web.health_cli(os.path.join(self.tmp, "no.sock"))),
                           ("mcp", lambda: mcp_service.health_cli(1))):
            with mock.patch.object(store, "DB_PATH", self.db), mock.patch.object(sys, "stdout", io.StringIO()) as out:
                self.assertEqual(call(), 1, name)
            self.assertIn("unhealthy: this install moved to another server", out.getvalue(), name)

    def test_unfence_refuses_a_rollback_fence(self):
        tr.foreign_fence(self.db)
        with self.assertRaisesRegex(move.MoveError, "maintenance end"):
            move.unfence(self.db, confirmed=True)

    def test_install_moved_is_recorded_once_with_the_session_facts(self):
        res = self.mv(no_session_check=True)
        self.assertEqual(res["session_check"], "skipped")
        row = self.audit("install.moved")
        self.assertEqual(len(row), 1)
        self.assertIn("skipped", row[0][2])
        self.assertEqual(self.meta("moved_undo_history"), "leave")
        self.assertEqual(self.meta("moved_bundle_sha256"), res["sha256"])
        c = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                c.execute("INSERT INTO meta(key, value) VALUES ('q', 'r')")
        finally:
            c.close()


class WriteLockWindow(MoveBase):
    """M1: a writer that passed the fence check before the fence went up, and waits for the write lock while the move's
    probe waits too, must not commit once it gets the lock."""

    def holder(self):
        c = sqlite3.connect(self.db, timeout=30, isolation_level=None)
        c.execute("BEGIN IMMEDIATE")                         # an earlier writer (a keepalive tick, a CLI) holds the lock
        return c

    def fence_from_another_process(self):
        store.fence_acquire(self.db, "moving to another server", kind="move")
        store._FENCE_HELD.clear()                            # this process is not the holder (the move is another one)

    def waiter(self, work):
        out = {}
        passed = threading.Event()
        self.ready, self.go = threading.Event(), threading.Event()

        def run():
            c = store.connect(self.db)
            c.execute("PRAGMA busy_timeout=20000")
            self.ready.set()
            self.go.wait(10)
            try:
                out["ok"] = work(c, passed)
            except BaseException as e:      # noqa: BLE001 - handed to the test
                out["err"] = e
            finally:
                c.close()
        t = threading.Thread(target=run)
        t.start()
        return t, out, passed

    def test_a_raw_write_that_waits_for_the_lock_is_refused_at_its_commit(self):
        def work(c, passed):
            passed.set()
            c.execute("INSERT INTO meta(key, value) VALUES ('late', '1')")     # the fence check passes, the lock is busy
            c.commit()
        t, out, passed = self.waiter(work)
        self.assertTrue(self.ready.wait(10))
        a = self.holder()
        self.go.set()
        self.assertTrue(passed.wait(10))
        time.sleep(0.5)                                      # the writer is waiting on the lock
        self.fence_from_another_process()
        a.execute("ROLLBACK")
        a.close()
        t.join(30)
        self.assertIsInstance(out.get("err"), store.FenceActive, out)
        self.assertIsNone(self.meta("late"))

    def test_a_transaction_that_waits_for_the_lock_is_refused_under_it(self):
        real = store.check_writable

        def slow(conn, tables=()):
            real(conn, tables)
            if threading.current_thread() is not threading.main_thread() and not seen:
                seen.append(1)
                passed.set()
        seen: list[int] = []
        passed = threading.Event()

        def work(c, _p):
            with store.transaction(c):
                c.execute("INSERT INTO meta(key, value) VALUES ('late', '1')")
        with mock.patch.object(store, "check_writable", slow):
            t, out, _ = self.waiter(work)
            self.assertTrue(self.ready.wait(10))
            a = self.holder()
            self.go.set()
            self.assertTrue(passed.wait(10))                 # it passed its first check and now waits in BEGIN IMMEDIATE
            time.sleep(0.5)
            self.fence_from_another_process()
            a.execute("ROLLBACK")
            a.close()
            t.join(30)
        self.assertIsInstance(out.get("err"), store.FenceActive, out)
        self.assertIsNone(self.meta("late"))


class LongLived(MoveBase):
    def test_the_services_exit_77_at_start_and_while_running(self):
        tr.foreign_fence(self.db, kind="move", phase="moved")
        with mock.patch.object(store, "DB_PATH", self.db):
            import mcp_service
            import web
            with mock.patch.object(runner, "log"), mock.patch.object(web.inbox_api, "log"):
                self.assertEqual(runner.serve(), store.EXIT_MOVED)
                self.assertEqual(web.serve(os.path.join(self.tmp, "x.sock")), store.EXIT_MOVED)
            with mock.patch("builtins.print"):
                self.assertEqual(mcp_service.serve("127.0.0.1", 1), store.EXIT_MOVED)
        self.assertEqual(store.EXIT_MOVED, 77)
        os.remove(store.fence_file(self.db))
        seen, done = [], []
        t = store.start_fence_watch("test", self.db, poll=0.05, exit_fn=done.append, log=seen.append)
        time.sleep(0.2)
        self.assertEqual(done, [])
        tr.foreign_fence(self.db, kind="move", phase="moved")
        t.join(5)
        self.assertEqual(done, [77])
        self.assertIn("moved to another server", seen[0])

    def test_a_rollback_fence_keeps_exit_76(self):
        tr.foreign_fence(self.db)
        with mock.patch.object(store, "DB_PATH", self.db), mock.patch.object(runner, "log"):
            self.assertEqual(runner.serve(), store.EXIT_FENCED)
        self.assertEqual(store.fence_exit_code(store.fence_read(self.db)), 76)

    def test_a_fenced_write_ends_the_runner_with_77_and_no_alert(self):
        tr.foreign_fence(self.db, kind="move", phase="moved")
        lock = os.open(os.path.join(self.tmp, "runner.lock"), os.O_RDWR | os.O_CREAT)
        with mock.patch.object(store, "DB_PATH", self.db), \
                mock.patch.object(store, "fence_startup_check", return_value=False), \
                mock.patch.object(runner, "acquire_lock", return_value=lock), \
                mock.patch.object(runner.Runner, "boot", side_effect=store.FenceActive("fenced", moved=True)), \
                mock.patch.object(runner.failstop, "fail") as fail, mock.patch.object(runner, "log"), \
                mock.patch.object(store, "start_fence_watch"), mock.patch.object(runner, "Watchdog"):
            self.assertEqual(runner.serve(), store.EXIT_MOVED)
        fail.assert_not_called()

    def test_fence_status_exit_codes(self):
        def status():
            out = io.StringIO()
            with mock.patch.object(sys, "stdout", out):
                return store.main(["fence-status", "--db", self.db]), out.getvalue()
        self.assertEqual(status(), (0, "no fence\n"))
        tr.foreign_fence(self.db)
        self.assertEqual(status()[0], 76)
        os.remove(store.fence_file(self.db))
        tr.foreign_fence(self.db, kind="move", phase="moved")
        rc, text = status()
        self.assertEqual(rc, 77)
        self.assertIn("moved to another server", text)
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(store.main(["migrate", "--db", self.db]), 77)
        for mod, fn in (("runner", "_health_cli"),):
            with mock.patch.object(store, "DB_PATH", self.db), mock.patch.object(sys, "stdout", io.StringIO()) as out:
                self.assertEqual(getattr(runner, fn)(), 1)
            self.assertIn("unhealthy: this install moved to another server", out.getvalue())

    def test_the_entrypoint_idles_on_77_and_the_order_keeps_the_76_branch(self):
        with open(os.path.join(HERE, "docker", "entrypoint.sh"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertLess(text.index('check-mount "$SVC"'), text.index("fence-status"))
        self.assertLess(text.index("fence-status"), text.index("ensure-key mcp"))
        self.assertLess(text.index("fence-status"), text.index('python3 "$D/store.py" migrate'))
        self.assertIn('"$rc" -eq 77', text)
        self.assertIn("exit 76", text)                                            # B5's branch is still there
        app = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(app, "data"))
        for name in os.listdir(HERE):
            if name.endswith(".py") and name != "service.py":
                os.symlink(os.path.join(HERE, name), os.path.join(app, name))
        with open(os.path.join(app, "service.py"), "w") as fh:                    # check-mount: always fine
            fh.write("import sys\nsys.exit(0)\n")
        env = dict(os.environ, AFCLAUDE_APP=app, AFCLAUDE_DB=self.db, AFCLAUDE_LAYOUT="services")
        for svc in ("runner", "web", "mcp"):
            tr.foreign_fence(self.db, kind="move", phase="moved")
            p = subprocess.Popen(["sh", os.path.join(HERE, "docker", "entrypoint.sh"), svc], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                time.sleep(2.5)
                self.assertIsNone(p.poll(), f"{svc}: the entrypoint left instead of idling")
            finally:
                p.terminate()
                _out, err = p.communicate(timeout=20)
            self.assertIn("moved to another server", err, svc)
            self.assertIn("idling, unhealthy", err, svc)
        os.remove(store.fence_file(self.db))
        tr.foreign_fence(self.db)                                                 # a rollback fence: the old branch
        r = subprocess.run(["sh", os.path.join(HERE, "docker", "entrypoint.sh"), "runner"], env=dict(
            env, AFCLAUDE_SCHEDULER="runner", KEEPALIVE_STATE_DIR=self.tmp), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 76, r.stderr)


class Writers(unittest.TestCase):
    """Every source that opens the database with sqlite3.connect either only reads (mode=ro or query_only) or is
    store/backup/rollback itself (fenced through store, or the move's and the restore's own code)."""
    OWN = {"store.py", "backup.py", "rollback.py", "wal_archive.py"}

    def test_no_forgotten_writer_outside_store(self):
        bad = []
        for sub in ("", "dashboard", "docker", "hooks", "tools"):
            for name in sorted(os.listdir(os.path.join(HERE, sub))):
                if not name.endswith(".py") or name.startswith("test_"):
                    continue
                rel = os.path.join(sub, name) if sub else name
                if rel in self.OWN:
                    continue
                with open(os.path.join(HERE, rel), encoding="utf-8") as fh:
                    lines = fh.read().splitlines()
                for i, line in enumerate(lines):
                    if "sqlite3.connect(" in line and not line.lstrip().startswith("#"):
                        window = "\n".join(lines[i:i + 8])
                        if "mode=ro" not in line and "query_only" not in window:
                            bad.append(f"{rel}:{i + 1}")
        self.assertEqual(bad, [], "a sqlite3.connect that may write and is not fenced: use store.connect, or "
                                  "mode=ro / PRAGMA query_only=ON")


class NoWriteLost(MoveBase):
    WRITER = ("import sys, time, actions, store\n"
              "c = store.connect(sys.argv[1])\n"
              "n = 0\n"
              "end = time.time() + 40\n"
              "while time.time() < end:\n"
              "    n += 1\n"
              "    try:\n"
              "        actions.perform(c, 'task.add', {'title': 'w-%05d' % n, 'project': 'P'}, actor='cli', via='cli')\n"
              "    except store.FenceActive as e:\n"
              "        print('FENCED', n, e.moved, flush=True)\n"
              "        break\n"
              "    print('OK', n, flush=True)\n")

    def test_every_row_the_writer_saw_committed_is_in_the_bundle_and_every_later_write_is_refused(self):
        p = subprocess.Popen([sys.executable, "-c", self.WRITER, self.db], cwd=HERE, stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ, AFCLAUDE_DB=self.db))
        try:
            first = p.stdout.readline()
            self.assertTrue(first.startswith("OK"), first)
            res = self.mv()
            rest, _ = p.communicate(timeout=60)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        lines = (first + rest).splitlines()
        committed = [int(x.split()[1]) for x in lines if x.startswith("OK")]
        fenced = [x for x in lines if x.startswith("FENCED")]
        self.assertEqual(len(fenced), 1, lines[-3:])
        self.assertTrue(fenced[0].endswith("True"))                              # the move wording's kind
        self.assertEqual(int(fenced[0].split()[1]), committed[-1] + 1)           # the very next write failed
        with backup._open_tar(res["bundle"], testenv.MOVE_PW) as tar:
            member = tar.extractfile(backup.DB_MEMBER)
            copy = os.path.join(self.tmp, "from-bundle.db")
            with open(copy, "wb") as fh:
                shutil.copyfileobj(member, fh)
        in_bundle = {t for t in self.titles(copy) if t.startswith("w-")}
        self.assertEqual(in_bundle, {"w-%05d" % n for n in committed})            # every committed row, and no other
        self.assertEqual(self.titles(copy), self.titles(self.db))                 # the old DB holds nothing the bundle lacks
        c = sqlite3.connect(self.db)
        try:
            c2 = sqlite3.connect(copy)
            try:
                live, snap = backup.row_counts(c), backup.row_counts(c2)
            finally:
                c2.close()
        finally:
            c.close()
        differ = {t for t in live if live[t] != snap.get(t)}
        self.assertTrue(differ <= {"meta", "audit_log"}, differ)                  # only install.moved came after it
        self.assertEqual(live["audit_log"] - snap["audit_log"], 1)


class Choice(MoveBase):
    def facts(self, present=True):
        return {"archive": {"present": present, "bytes": 5 * 1024 * 1024, "files": 12, "oldest_restorable": "2026-12-01T00:00:00Z",
                            "newest": "2026-12-08T00:00:00Z", "kept": []}}

    def test_the_terminal_question_defaults_to_take_and_shows_the_facts(self):
        shown = []
        self.assertEqual(move.ask_undo_history(self.facts(), ask=lambda q: "", out=shown.append), "take")
        text = "\n".join(shown)
        for fact in ("5 MB", "2026-12-01T00:00:00Z", "10 MB more free space", "take", "leave"):
            self.assertIn(fact, text)
        self.assertEqual(move.ask_undo_history(self.facts(), ask=lambda q: "Leave", out=shown.append), "leave")
        answers = iter(["huh", "take"])
        self.assertEqual(move.ask_undo_history(self.facts(), ask=lambda q: next(answers), out=shown.append), "take")
        with self.assertRaisesRegex(move.MoveError, "--undo-history take"):
            move.ask_undo_history(self.facts(), ask=lambda q: "x", out=shown.append)
        def eof(q):
            raise EOFError
        with self.assertRaisesRegex(move.MoveError, "--undo-history take"):
            move.ask_undo_history(self.facts(), ask=eof, out=shown.append)
        self.assertEqual(move.ask_undo_history(self.facts(False), ask=eof, out=shown.append), "leave")   # nothing to take

    def test_without_a_terminal_and_without_the_flag_the_move_is_refused_naming_both_values(self):
        err = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("")), mock.patch.object(sys, "stderr", err):
            rc = move.main(["create", "--move", "--out", self.out, "--db", self.db, "--password-file", self.pwf])
        self.assertEqual(rc, 1)
        self.assertIn("take", err.getvalue())
        self.assertIn("leave", err.getvalue())
        self.assertIsNone(store.fence_read(self.db))
        self.assertFalse(self.setting("automation_paused"))                    # nothing changed
        with self.assertRaisesRegex(move.MoveError, "take"):
            self.mv(None)

    def test_leave_carries_no_archive_and_deletes_nothing(self):
        archive = os.path.join(self.tmp, wal_archive.ARCHIVE_SUBDIR)
        os.makedirs(archive)
        with open(os.path.join(archive, "keep-me"), "w") as fh:
            fh.write("x")
        res = self.mv("leave")
        self.assertIsNone(res["manifest"]["wal_archive"])
        self.assertEqual(res["manifest"]["kind"], "move")
        with backup._open_tar(res["bundle"], testenv.MOVE_PW) as tar:
            self.assertFalse([n for n in tar.getnames() if n.startswith("wal-archive")])
        self.assertTrue(os.path.isfile(os.path.join(archive, "keep-me")))      # still there on the old server
        self.assertEqual(self.meta("moved_undo_history"), "leave")
        self.assertIsNone(res["catch_up"])

    def test_the_choice_must_be_one_of_the_two(self):
        with self.assertRaisesRegex(move.MoveError, "take or leave"):
            self.mv("keep")

    def test_take_without_an_archive_is_refused_before_anything_changes(self):
        with self.assertRaisesRegex(move.MoveError, "no WAL archive"):
            self.mv("take")
        self.assertIsNone(store.fence_read(self.db))
        self.assertFalse(self.setting("automation_paused"))

    def test_the_main_leave_prints_the_result_and_the_dry_run_changes_nothing(self):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stdin", io.StringIO("")):
            rc = move.main(["create", "--move", "--out", self.out, "--db", self.db, "--dry-run"])
        self.assertEqual(rc, 0)
        doc = json.loads(out.getvalue())
        self.assertTrue(doc["dry_run"])
        for key in ("archive", "expected_bytes", "free_bytes", "runner_running", "session_runs", "live_sessions",
                    "next_window_start", "steps", "note"):
            self.assertIn(key, doc)
        self.assertIn("own data only", doc["note"])
        self.assertIsNone(store.fence_read(self.db))
        self.assertFalse(os.path.exists(self.out))
        self.assertFalse(self.setting("automation_paused"))
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stdin", io.StringIO("")):
            rc = move.main(["create", "--move", "--out", self.out, "--db", self.db, "--undo-history", "leave",
                            "--no-session-check", "--password-file", self.pwf])
        self.assertEqual(rc, 0)
        res = json.loads(out.getvalue())
        self.assertTrue(os.path.isfile(res["bundle"]))
        self.assertIn("own data only", res["note"])
        self.assertTrue(any("docker compose down" in s for s in res["next_steps"]))


class DryRun(MoveBase):
    """The dry run changes nothing, not even the journal mode: a restored copy is in journal mode DELETE and the normal
    open (store.connect) switches it to WAL (the owner's rollback rehearsal found the same in `rollback --dry-run`)."""
    def state(self):
        d = os.path.dirname(self.db)
        with open(self.db, "rb") as fh:
            return sorted(os.listdir(d)), hashlib.sha256(fh.read()).hexdigest()

    def delete_mode(self):
        self.add("row")
        self.conn.close()
        c = sqlite3.connect(self.db)
        try:
            self.assertEqual(c.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        finally:
            c.close()

    def test_the_plan_leaves_the_database_file_byte_for_byte_with_either_choice_or_none(self):
        self.delete_mode()
        before = self.state()
        for choice in ("leave", "take", None):
            if choice == "take":                                   # no archive here: refused, still nothing written
                with self.assertRaisesRegex(move.MoveError, "no WAL archive"):
                    move.plan(self.out, self.db, choice, alive=lambda n: False)
            else:
                res = move.plan(self.out, self.db, choice, alive=lambda n: False)
                self.assertTrue(res["dry_run"])
                self.assertEqual(res["session_runs"], [])
            self.assertEqual(self.state(), before, choice)
        self.assertFalse(os.path.exists(self.out))

    def test_the_normal_open_does_change_the_file_the_premise_of_the_test_above(self):
        self.delete_mode()
        before = self.state()
        rollback._live_facts(self.db)
        self.assertNotEqual(self.state(), before)

    def test_the_real_move_still_opens_the_database_normally(self):
        res = self.mv("leave")                                      # (the read-only open is the dry run's way only)
        self.assertEqual(res["undo_history"], "leave")


class Refusals(MoveBase):
    def assert_unchanged(self):
        self.assertFalse(self.setting("automation_paused"))
        self.assertEqual(self.partials(), [])

    def test_a_service_container_refuses(self):
        with mock.patch.object(rollback, "inside_service", return_value=True):
            with self.assertRaisesRegex(move.MoveError, "one-off container"):
                self.mv()
        self.assertIsNone(store.fence_read(self.db))
        self.assert_unchanged()

    def test_a_window_start_near_refuses_unless_forced_and_a_dry_run_reports_it(self):
        near = datetime.now(UTC) + timedelta(minutes=10)
        self.near.return_value = near
        with self.assertRaisesRegex(move.MoveError, "session-window start"):
            self.mv()
        self.assert_unchanged()
        self.assertEqual(move.plan(self.out, self.db, "leave")["window_start_near"], wal_archive._iso(near))
        self.assertIsNone(store.fence_read(self.db))
        res = self.mv(force=True)
        self.assertTrue(os.path.isfile(res["bundle"]))

    def test_the_guard_and_the_plan_both_follow_the_windows_saved_in_the_db_read_once(self):
        """F6: a window start 20 minutes ahead is saved in the --db (the code defaults have none then); move's guard,
        plan's window_start_near and its next_window_start all see it, and each entry point reads the settings once."""
        now = datetime(2026, 12, 19, 22, 10, tzinfo=UTC)
        start = now + timedelta(minutes=20)
        store.put_setting(self.conn, "window_tz", "UTC")
        store.put_setting(self.conn, "session_hours", 5)
        store.put_setting(self.conn, "window_days", {d: {"start": "22:30", "n": 1, "group": "weekly"} for d in actions.DAYS})
        self.conn.commit()
        self.near_patch.stop()                                   # the real guard
        self.addCleanup(self.near_patch.start)
        with mock.patch.object(rollback, "schedule_of", wraps=rollback.schedule_of) as so, \
                mock.patch.object(store, "_utcnow", return_value=now):
            res = move.plan(self.out, self.db, "leave", alive=lambda n: False)
            self.assertEqual(so.call_count, 1)
            self.assertEqual((res["next_window_start"], res["window_start_near"]), (wal_archive._iso(start),) * 2)
            so.reset_mock()
            with self.assertRaisesRegex(move.MoveError, "session-window start is at 2026-12-19T22:30:00Z"):
                self.mv()
            self.assertEqual(so.call_count, 1)
        self.assert_unchanged()
        with mock.patch.object(rollback, "schedule_of", wraps=rollback.schedule_of) as so:
            self.assertTrue(os.path.isfile(self.mv(force=True)["bundle"]))       # forced: the drain's re-check is skipped
            self.assertEqual(so.call_count, 1)

    def test_no_database_and_no_install_id(self):
        with self.assertRaisesRegex(move.MoveError, "no database"):
            move.move(self.out, os.path.join(self.tmp, "nope.db"), "leave", actor="cli")
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM meta WHERE key='install_id'")
        conn.commit()
        conn.close()
        with self.assertRaisesRegex(move.MoveError, "install_id"):
            self.mv()
        self.assert_unchanged()

    def test_no_room_for_the_bundle(self):
        usage = shutil.disk_usage(self.tmp)
        with mock.patch.object(shutil, "disk_usage", return_value=usage._replace(free=1000)):
            with self.assertRaises(backup.DiskSpaceError):
                self.mv()
        self.assertIsNone(store.fence_read(self.db))
        self.assert_unchanged()

    def test_already_moved_and_another_fence(self):
        self.mv()
        with self.assertRaisesRegex(move.MoveError, "already moved"):
            self.mv()
        os.remove(store.fence_file(self.db))
        tr.foreign_fence(self.db)
        with self.assertRaisesRegex(move.MoveError, "another maintenance"):
            self.mv()
        self.assertEqual(len(os.listdir(self.out)), 1)                         # only the first bundle

    def test_live_sessions_refuse_unless_confirmed_and_a_bridge_error_refuses_unless_skipped(self):
        sid = str(uuid.uuid4())
        conn = store.connect(self.db)
        try:
            actions.perform(conn, "driven.set", {"session_id": sid, "kind": "review", "tmux": "afc-review-1"},
                            actor="runner:import", via="runner")
        finally:
            conn.close()
        with self.assertRaisesRegex(move.MoveError, "afc-review-1.*--live-sessions-saved"):
            self.mv(alive=lambda name: True)
        self.assertIsNone(store.fence_read(self.db))                             # before the fence ...
        self.assertTrue(self.setting("automation_paused"))                       # ... the pause stays, with the reason
        self.assertIn("before the fence", self.setting("automation_paused_reason"))
        self.assertEqual(self.fail_mock.call_count, 1)
        self.assertEqual(self.partials(), [])

        def broken(name):
            raise RuntimeError("bridge down")
        with self.assertRaisesRegex(move.MoveError, "--no-session-check"):
            self.mv(alive=broken)
        self.assertIsNone(store.fence_read(self.db))
        res = self.mv(alive=lambda name: True, sessions_saved=True)
        self.assertEqual(res["sessions_confirmed"], ["afc-review-1"])
        self.assertIn("afc-review-1", self.audit("install.moved")[0][2])
        self.assertTrue(os.path.isfile(res["bundle"]))

    def test_no_session_check_never_asks_the_bridge(self):
        asked = mock.Mock(return_value=True)
        res = self.mv(alive=asked, no_session_check=True)
        asked.assert_not_called()
        self.assertEqual(res["session_check"], "skipped")

    def test_the_cryptography_error_is_one_clean_line(self):
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO meta(key, value) VALUES ('master_key_check', 'abc')")
        conn.commit()
        conn.close()
        real = __import__

        def no_crypto(name, *a, **k):
            if name == "masterkey":
                raise ModuleNotFoundError("No module named 'cryptography'", name="cryptography")
            return real(name, *a, **k)
        with mock.patch.dict(sys.modules, {"masterkey": None}), mock.patch("builtins.__import__", no_crypto):
            err = io.StringIO()
            with mock.patch.object(sys, "stderr", err):
                rc = move.main(["create", "--move", "--out", self.out, "--db", self.db, "--undo-history", "leave", "--password-file", self.pwf])
        self.assertEqual(rc, 1)
        self.assertEqual(err.getvalue().count("\n"), 1)
        self.assertRegex(err.getvalue(), r"^error: .*cryptography.*(container|venv)")
        self.assertNotIn("Traceback", err.getvalue())
        self.assertIsNone(store.fence_read(self.db))
        self.assert_unchanged()


class Failures(MoveBase):
    def test_a_failure_before_the_fence_pauses_lifts_the_drain_and_alerts(self):
        with mock.patch.object(rollback, "drain_runner", side_effect=rollback.RollbackError("still running")):
            with self.assertRaisesRegex(rollback.RollbackError, "still running"):
                self.mv()
        self.assertIsNone(store.fence_read(self.db))
        self.assertTrue(self.setting("automation_paused"))
        self.assertIn("a move to another server failed before the fence", self.setting("automation_paused_reason"))
        self.assertEqual(self.fail_mock.call_count, 1)
        self.assertEqual(self.fail_mock.call_args[0][0], "move")
        self.assertFalse(self.fail_mock.call_args[1]["pause"])
        self.assertEqual(self.partials(), [])

    def test_a_drain_that_ran_into_a_window_start_is_lifted(self):
        self.near.side_effect = [None, datetime.now(UTC) + timedelta(minutes=5)]
        with mock.patch.object(rollback, "drain_runner", return_value=True), \
                mock.patch.object(rollback, "undrain") as undrain:
            with self.assertRaisesRegex(move.MoveError, "drain's wait ran into it"):
                self.mv()
        undrain.assert_called_once()
        self.assertIsNone(store.fence_read(self.db))

    def test_a_failure_from_the_fence_to_the_bundle_ends_the_fence_and_leaves_no_partial(self):
        for where, patch in (("locks", mock.patch.object(rollback, "hold_locks", side_effect=rollback.RollbackError("did not stop"))),
                             ("bundle", mock.patch.object(backup, "create", side_effect=backup.BackupError("disk full")))):
            self.fail_mock.reset_mock()
            with patch:
                with self.assertRaises(backup.BackupError, msg=where):
                    self.mv()
            self.assertIsNone(store.fence_read(self.db), where)
            self.add(f"writes work again after {where}")                       # the live DB was never written by the move
            self.assertTrue(self.setting("automation_paused"), where)
            self.assertIn("fence was lifted", self.setting("automation_paused_reason"), where)
            self.assertEqual(self.fail_mock.call_count, 1, where)
            self.assertEqual(self.partials(), [], where)
        self.assertEqual(self.audit("install.moved"), [])
        self.assertIsNone(self.meta("moved_at"))

    def test_a_real_create_failure_leaves_no_partial_and_no_bundle(self):
        with mock.patch.object(backup, "verify", side_effect=backup.BackupError("verify failed")):
            with self.assertRaisesRegex(backup.BackupError, "verify failed"):
                self.mv()
        self.assertEqual(os.listdir(self.out), [])
        self.assertIsNone(store.fence_read(self.db))

    def test_a_failure_after_the_bundle_keeps_the_fence_and_names_the_bundle(self):
        real = actions.perform

        def boom(conn, name, *a, **k):
            if name == "install.moved":
                raise RuntimeError("record boom")
            return real(conn, name, *a, **k)
        with mock.patch.object(actions, "perform", boom):
            with self.assertRaisesRegex(RuntimeError, "record boom"):
                self.mv()
        f = store.fence_read(self.db)
        self.assertEqual((f["kind"], f["phase"]), ("move", "bundled"))
        bundles = [n for n in os.listdir(self.out) if n.endswith(".tar.gz.enc")]
        self.assertEqual(len(bundles), 1)
        self.assertEqual(self.fail_mock.call_count, 1)
        self.assertIn(bundles[0], self.fail_mock.call_args[0][2])
        self.assertIn("STAYS", self.fail_mock.call_args[0][2])
        with self.assertRaises(store.FenceActive):                               # nobody writes, this process included
            self.add("x")
        res = move.unfence(self.db, confirmed=True, actor="cli")                 # delete the bundle and unfence
        self.assertEqual(res["ended"]["phase"], "bundled")

    def test_an_interrupt_after_the_rename_keeps_the_fence_and_names_the_bundle_m2(self):
        real = backup._sha256
        calls = []

        def boom(path):
            calls.append(path)
            if path.endswith(backup.SUFFIX):             # the hash of the renamed bundle (the old order)
                raise KeyboardInterrupt
            return real(path)
        with mock.patch.object(backup, "_sha256", boom):
            try:
                self.mv()
            except KeyboardInterrupt:
                pass
        bundles = [n for n in os.listdir(self.out) if n.endswith(".tar.gz.enc")]
        self.assertFalse([c for c in calls if c.endswith(backup.SUFFIX)])         # hashed before the rename
        self.assertEqual(len(bundles), 1)                                          # the move finished
        self.assertEqual(store.fence_read(self.db)["kind"], "move")

    def test_an_error_after_the_rename_keeps_the_fence_whatever_create_says_m2(self):
        real = backup.create

        def late(*a, **k):
            made = real(*a, **k)
            raise KeyboardInterrupt                      # create's result never reaches the move
        with mock.patch.object(backup, "create", late):
            with self.assertRaises(KeyboardInterrupt):
                self.mv()
        bundles = [n for n in os.listdir(self.out) if n.endswith(".tar.gz.enc")]
        self.assertEqual(len(bundles), 1)
        self.assertIsNotNone(store.fence_read(self.db))                            # the bundle exists: the fence STAYS
        self.assertIn("STAYS", self.fail_mock.call_args[0][2])
        self.assertIn(bundles[0], self.fail_mock.call_args[0][2])
        self.assertNotIn("nothing was changed", self.fail_mock.call_args[0][2])

    def test_a_killed_move_after_create_started_leaves_the_partial_out_of_the_way_l5(self):
        real = backup.verify

        def die(path, *a):
            real(path, *a)
            raise KeyboardInterrupt                      # between the archive/tar write and the rename
        with mock.patch.object(backup, "verify", die):
            with self.assertRaises(KeyboardInterrupt):
                self.mv()
        self.assertEqual(os.listdir(self.out), [])                                  # no partial, no bundle
        self.assertIsNone(store.fence_read(self.db))
        self.assertIn("fence was lifted", self.setting("automation_paused_reason"))

    def test_a_killed_move_leaves_the_phase_maintenance_status_shows(self):
        def die(*a, **k):
            raise KeyboardInterrupt
        with mock.patch.object(backup, "create", die):
            with self.assertRaises(KeyboardInterrupt):
                self.mv()
        self.assertIsNone(store.fence_read(self.db))                              # a clean interrupt ends the fence
        # a kill -9 leaves the fence as the last phase wrote it: the status shows it, unfence ends it
        token = store.fence_acquire(self.db, "moving to another server", kind="move")
        store.fence_phase(self.db, token, "archived")
        store.fence_handoff(self.db)
        st = rollback.maintenance_status(self.db)
        self.assertEqual((st["fence"]["kind"], st["fence"]["phase"]), ("move", "archived"))
        self.assertIn("being moved", store.fence_message(st["fence"]))
        self.assertEqual(move.unfence(self.db, confirmed=True, actor="cli")["ended"]["phase"], "archived")

    def test_the_drain_stays_with_the_runner_after_a_good_move_and_the_locks_are_released(self):
        res = self.mv()
        fds = rollback.hold_locks(rollback.data_dir(self.db), wait=0)         # free again: the move let go of them
        for fd in fds:
            os.close(fd)
        self.assertTrue(res["fence"].endswith(".maintenance"))


@NEED_BIN
class LitestreamBase(MoveBase):
    """The real binary. The test is the 'runner': Litestream runs as its child until the move is about to start."""
    def setUp(self):
        super().setUp()
        self.child = None
        self.archive = os.path.join(self.tmp, wal_archive.ARCHIVE_SUBDIR)
        self.addCleanup(self.stop)
        self.env = dict(os.environ, AFCLAUDE_DB=self.db, **{wal_archive.BIN_ENV: BIN})
        self.out_dir = os.path.join(self.tmp, "move-out")

    def start(self):
        self.child = subprocess.Popen([sys.executable, os.path.join(HERE, "wal_archive.py"), "wal-run"], env=self.env,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.wait_for(lambda: any(f["level"] == wal_archive.SNAPSHOT_LEVEL for f in wal_archive.ltx_files(self.archive)),
                      "the first snapshot")

    def stop(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()                              # our own child: a final sync, then exit
            try:
                self.child.wait(30)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.child = None

    def wait_for(self, cond, what, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if cond():
                    return
            except (OSError, wal_archive.WalArchiveError):
                pass
            time.sleep(0.3)
        self.fail(f"timed out waiting for {what}")

    def synced(self):
        def done():
            written = datetime.fromtimestamp(os.path.getmtime(self.db + "-wal"), UTC)
            return max(f["created"] for f in wal_archive.ltx_files(self.archive)) + wal_archive.SYNC_SLACK >= written
        self.wait_for(done, "the archive to catch up")

    def history(self):
        self.start()
        self.add("early-1")
        self.add("early-2")
        self.synced()
        time.sleep(2.2)
        self.add("late-1")
        self.synced()

    def mv(self, choice="take", **kw):
        kw.setdefault("alive", lambda name: False)
        kw.setdefault("wait", 5)
        kw.setdefault("actor", "cli")
        kw.setdefault("password", testenv.MOVE_PW)
        return move.move(self.out_dir, self.db, choice, **kw)

    def restore(self, bundle, name="into"):
        return backup.restore(bundle, os.path.join(self.tmp, name), password=testenv.MOVE_PW)


class WithLitestream(LitestreamBase):
    def test_frames_written_while_litestream_was_down_are_in_the_bundles_archive(self):
        self.history()
        self.stop()                                                           # Litestream down ...
        self.add("while-down-1")
        self.add("while-down-2")                                              # ... and frames the archive lacks
        self.assertGreater(os.path.getsize(self.db + "-wal"), wal_archive.WAL_HEADER)
        res = self.mv("take")
        self.assertEqual(res["manifest"]["kind"], "move")
        self.assertGreater(res["manifest"]["wal_archive"]["files"], 2)
        self.assertEqual(res["undo_history"], "take")
        want = ["early-1", "early-2", "late-1", "while-down-1", "while-down-2"]
        out = self.restore(res["bundle"])
        self.assertEqual(self.titles(out["db"]), want)                          # the snapshot
        self.assertEqual(out["paused"], True)
        carried = [os.path.join(os.path.dirname(out["db"]), n) for n in os.listdir(os.path.dirname(out["db"]))
                   if n.startswith("wal-archive.moved-")]
        self.assertEqual(len(carried), 1)
        newest = os.path.join(self.tmp, "newest.db")
        wal_archive.restore_to(carried[0], newest)                              # the carried history ends at the moved state
        self.assertEqual(self.titles(newest), want)
        self.assertEqual(store.fence_read(self.db)["phase"], "moved")
        self.assertEqual(self.meta("moved_undo_history"), "take")

    def test_a_terminal_and_enter_takes_the_history_along(self):
        self.history()
        self.stop()
        out = io.StringIO()
        with mock.patch.object(sys, "stdin") as stdin, mock.patch.object(sys, "stdout", out), \
                mock.patch("builtins.input", return_value=""), mock.patch.object(sys, "stderr", io.StringIO()), \
                mock.patch.object(move, "move", wraps=move.move) as m:
            stdin.isatty.return_value = True
            rc = move.main(["create", "--move", "--out", self.out_dir, "--db", self.db, "--no-session-check", "--wait", "5",
                            "--password-file", self.pwf])
        self.assertEqual(rc, 0)
        self.assertEqual(m.call_args[0][2], "take")
        self.assertIsNotNone(json.loads(out.getvalue())["manifest"]["wal_archive"])

    def test_kept_lineages_inside_the_window_are_carried_and_an_older_one_is_left_behind(self):
        self.history()
        self.stop()
        inside, old = "wal-archive.before-20261201T101010Z", "wal-archive.moved-20200101T000000Z"
        shutil.copytree(self.archive, os.path.join(self.tmp, inside))
        shutil.copytree(self.archive, os.path.join(self.tmp, old))
        for dirpath, _d, files in os.walk(os.path.join(self.tmp, old)):         # every moment of it is years old
            for f in files:
                os.utime(os.path.join(dirpath, f), (1577836800, 1577836800))
        res = self.mv("take")
        self.assertEqual([k["name"] for k in res["manifest"]["wal_archive"]["kept"]], [inside])
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, old)))               # left behind, not deleted

    def test_a_litestream_that_cannot_start_fails_the_move_and_ends_the_fence(self):
        self.history()
        self.stop()
        real = wal_archive.prepare
        with mock.patch.object(wal_archive, "prepare", lambda *a: ("/bin/false",) + real(*a)[1:]):
            with self.assertRaisesRegex(wal_archive.WalArchiveError, "ended before"):
                self.mv("take", catch_up_timeout=5)
        self.assertIsNone(store.fence_read(self.db))
        self.assertTrue(self.titles(self.db))
        self.assertFalse(os.path.exists(self.out_dir))                       # the bundle step was never reached
        self.assertEqual(self.fail_mock.call_count, 1)
        conn = store.connect(self.db)
        try:
            self.assertTrue(actions.get_setting(conn, "automation_paused"))
        finally:
            conn.close()

    def test_a_litestream_that_never_catches_up_fails_within_the_bound(self):
        self.history()
        self.stop()
        self.add("unarchived")
        started = time.monotonic()
        with mock.patch.object(wal_archive, "_wal_lags", return_value=True):
            with self.assertRaisesRegex(wal_archive.WalArchiveError, "did not catch up"):
                self.mv("take", catch_up_timeout=3)
        self.assertLess(time.monotonic() - started, 60)
        self.assertIsNone(store.fence_read(self.db))
        self.assertEqual(self.fail_mock.call_count, 1)

    def test_an_archive_whose_newest_moment_differs_from_the_snapshot_fails_the_move(self):
        self.history()
        self.stop()
        with mock.patch.object(wal_archive, "catch_up", return_value={"newest": None, "waited_s": 0}):
            self.add("not-archived")                                            # the archive was not caught up
            with self.assertRaisesRegex(backup.BackupError, "did not catch up|hole"):
                self.mv("take")
        self.assertIsNone(store.fence_read(self.db))
        self.assertEqual([n for n in os.listdir(self.out_dir) if n.endswith(".partial")], [])

    def test_catch_up_on_its_own_and_the_lag_rule_shared_with_check(self):
        self.history()
        self.stop()
        self.add("down-1")
        directory = os.path.dirname(self.db)
        res = wal_archive.catch_up(self.db, directory, 60)
        self.assertIn("newest", res)
        newest = max(f["created"] for f in wal_archive.ltx_files(self.archive))
        self.assertFalse(wal_archive._wal_lags(self.db, newest))
        old = newest - timedelta(minutes=5)
        self.assertTrue(wal_archive.behind(self.db, old, datetime.now(UTC))[0])
        self.assertEqual(wal_archive.behind(self.db, newest, datetime.now(UTC)), (False, 0.0))
        out = os.path.join(self.tmp, "check.db")
        wal_archive.restore_to(self.archive, out)
        self.assertIn("down-1", self.titles(out))


@NEED_BIN
class AcrossMove(LitestreamBase):
    """docs/phase5c_b6_plan.md §5, §7.1 "Across the move" with the real binary: the old server (this class's own temp
    folder, Litestream as its runner) moves with take or leave; the new server is a second folder."""
    def old_history(self):
        self.start()
        self.add("early-1")
        self.add("early-2")
        self.synced()
        time.sleep(2.2)
        t = datetime.now(UTC).replace(microsecond=0)
        time.sleep(2.2)
        self.add("late-1")
        self.synced()
        self.stop()
        return t

    def ls_on(self, db):
        """Litestream as the new server's runner on `db` (WAL mode first, as store.connect leaves it)."""
        store.connect(db).close()
        child = subprocess.Popen([sys.executable, os.path.join(HERE, "wal_archive.py"), "wal-run"],
                                 env=dict(self.env, AFCLAUDE_DB=db), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        archive = os.path.join(os.path.dirname(db), wal_archive.ARCHIVE_SUBDIR)
        self.wait_for(lambda: any(f["level"] == wal_archive.SNAPSHOT_LEVEL for f in wal_archive.ltx_files(archive)),
                      "the new server's first snapshot")
        return child

    def tasks(self, db):
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return c.execute("SELECT id, title, project_id FROM tasks ORDER BY id").fetchall()
        finally:
            c.close()

    def rb(self, at, db, **kw):
        kw.setdefault("wait", 2)
        kw.setdefault("actor", "cli")
        return rollback.rollback(at, db, **kw)

    def test_take_a_moment_before_the_move_restores_exactly_the_old_servers_state_of_it(self):
        t = self.old_history()
        res = self.mv("take")
        # a restore that took a minute (the real one is instant: no gap to ask for): the real install.restored row of
        # backup.restore, stamped by a new-server clock a minute after the moved lineage's newest moment
        moved_newest = wal_archive.window(self.archive)[1]
        with mock.patch.object(store, "_utcnow", return_value=moved_newest + timedelta(seconds=60)):
            out = self.restore(res["bundle"], "new")
        new_db, new_dir = out["db"], os.path.dirname(out["db"])
        moved = os.path.basename(out["archive"])
        self.assertTrue(moved.startswith("wal-archive.moved-"))
        stamp = rollback._moved_time(out["archive"])
        # a crossing rollback without --across-move is refused; the dry run shows crosses_move and the move's time
        with self.assertRaisesRegex(rollback.RollbackError, "at or before the move to this server.*--across-move"):
            self.rb(t, new_db)
        self.assertEqual(self.titles(new_db), ["early-1", "early-2", "late-1"])
        self.assertIsNone(store.fence_read(new_db))
        dry = self.rb(t, new_db, dry_run=True)
        self.assertEqual((dry["crosses_move"], dry["moved_at"], dry["archive"]),
                         (True, wal_archive._iso(stamp), moved))
        self.assertGreater(stamp, t)
        self.assertEqual(dry["row_counts_live_vs_restored"]["tasks"], [3, 2])
        # a moment in the fenced gap (after the fence, before the new server wrote anything) is the moved state
        self.assertEqual(wal_archive.window(out["archive"])[1], moved_newest)
        gap = (moved_newest + timedelta(seconds=3)).replace(microsecond=0)
        restores = rollback._live_facts(new_db, read_only=True)["move_restores"]       # from the audit log, not mocked
        self.assertEqual([(r.bundle, r.at) for r in restores], [(stamp, moved_newest + timedelta(seconds=60))])
        with self.assertRaisesRegex(rollback.RollbackError, "falls between the move to this server .* and its restore here"):
            self.rb(gap, new_db)
        res_gap = self.rb(gap, new_db, dry_run=True)
        self.assertEqual((res_gap["crosses_move"], res_gap["requested_at"], res_gap["at"]),
                         (True, wal_archive._iso(gap), wal_archive._iso(moved_newest)))
        self.assertEqual(res_gap["row_counts_live_vs_restored"], {})
        after = (moved_newest + timedelta(seconds=120)).replace(microsecond=0)   # past the restore, no archive of this server: not the gap
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
            self.rb(after, new_db, dry_run=True)
        # --across-move: the old server's own restore of that moment, exactly
        done = self.rb(t, new_db, across_move=True)
        self.assertTrue(done["crosses_move"])
        want = os.path.join(self.tmp, "old-at-t.db")
        wal_archive.restore_to(self.archive, want, t)
        self.assertEqual(self.titles(new_db), ["early-1", "early-2"])
        self.assertEqual(self.tasks(new_db), self.tasks(want))
        self.assertTrue(os.path.isdir(out["archive"]))                  # the moved lineage stays: a later rollback may use it
        self.assertEqual(self.fail_mock.call_count, 0)

    def test_the_new_servers_own_archive_is_no_crossing_and_the_moved_one_still_is(self):
        t = self.old_history()
        res = self.mv("take")
        out = self.restore(res["bundle"], "new")
        new_db, new_dir = out["db"], os.path.dirname(out["db"])
        child = self.ls_on(new_db)
        self.addCleanup(lambda: child.poll() is None and (child.terminate(), child.wait(30)))
        own = os.path.join(new_dir, wal_archive.ARCHIVE_SUBDIR)
        mine = rollback.pick(new_dir, wal_archive.window(own)[1])
        self.assertEqual((mine.archive, mine.crosses_move, mine.moved), (own, False, None))
        old = rollback.pick(new_dir, t)
        self.assertEqual((old.archive, old.crosses_move), (out["archive"], True))
        self.assertLess(wal_archive.window(out["archive"])[1], wal_archive.window(own)[0])

    def test_leave_a_moment_before_the_restore_is_refused_naming_the_window(self):
        t = self.old_history()
        res = self.mv("leave")
        self.assertIsNone(res["manifest"]["wal_archive"])
        out = self.restore(res["bundle"], "fresh")
        new_db, new_dir = out["db"], os.path.dirname(out["db"])
        self.assertEqual(sorted(n for n in os.listdir(new_dir) if n.startswith("wal-archive")), [])
        child = self.ls_on(new_db)                                       # the new server's runner starts its own archive
        self.addCleanup(lambda: child.poll() is None and (child.terminate(), child.wait(30)))
        lo = wal_archive.window(os.path.join(new_dir, wal_archive.ARCHIVE_SUBDIR))[0]
        for across in (False, True):
            with self.assertRaisesRegex(rollback.RollbackError,
                                        rf"no WAL archive covers {t.strftime('%Y-%m-%dT%H:%M:%SZ')}: wal-archive: "
                                        rf"{lo.strftime('%Y-%m-%dT%H:%M:%SZ')} \.\."):
                self.rb(t, new_db, dry_run=True, across_move=across)
        self.assertEqual(self.titles(new_db), ["early-1", "early-2", "late-1"])

    def test_the_take_dry_run_with_an_archive_and_a_kept_lineage_changes_nothing(self):
        self.old_history()
        shutil.copytree(self.archive, os.path.join(self.tmp, "wal-archive.before-20261201T101010Z"))
        self.conn.close()
        c = sqlite3.connect(self.db)
        try:
            self.assertEqual(c.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        finally:
            c.close()

        def state():
            files = sorted((os.path.relpath(os.path.join(r, f), self.tmp), os.path.getsize(os.path.join(r, f)))
                           for r, _d, fs in os.walk(self.tmp) for f in fs)
            with open(self.db, "rb") as fh:
                return files, hashlib.sha256(fh.read()).hexdigest()
        before = state()
        res = move.plan(self.out_dir, self.db, "take", alive=lambda n: False)
        self.assertEqual(res["archive"]["kept"], ["wal-archive.before-20261201T101010Z"])
        self.assertGreater(res["archive"]["files"], 2)
        self.assertEqual(state(), before)

    def test_the_old_server_keeps_its_archive_when_it_left_the_history_behind(self):
        self.old_history()
        before = sorted(os.listdir(self.archive))
        self.mv("leave")
        self.assertEqual(sorted(os.listdir(self.archive)), before)
        self.assertEqual(rollback.pick(self.tmp, wal_archive.window(self.archive)[1]).crosses_move, False)    # its own history


REHEARSE = "AFCLAUDE_REHEARSE_BUNDLE"
REHEARSE_CLAUDE = "AFCLAUDE_REHEARSE_CLAUDE"      # E2: the move also carries the Claude part (fixture config dirs) and its password


@unittest.skipUnless(os.environ.get(REHEARSE), f"opt-in: {REHEARSE} names a bundle made from a copy of the live data "
                     "(backup.py create --with-wal-archive; see docs/phase5c_b6_plan.md §7.3)")
@NEED_BIN
class Rehearsal(LitestreamBase):
    """The move rehearsal (docs/phase5c_b6_plan.md §7.3), driven in-process on scratch folders (set TMPDIR to a big
    volume), once per choice: AFCLAUDE_REHEARSE_CHOICE=take|leave. The bundle is restored as the "old server" A, which
    runs Litestream with scripted writes, moves (no_session_check: A's driven_sessions name real tmux sessions of the
    host), is checked fenced, unfenced, and restored again as the "new server" B. The live data folder and containers
    are never touched; notify.push is a recorder (a copy must never push); failstop.fail is the base class's mock.
    The measurements go to AFCLAUDE_REHEARSE_REPORT (JSON) and stderr. With AFCLAUDE_REHEARSE_CLAUDE=1 (5e E2) the move also
    carries the Claude part: fixture config dirs in the export's shared layout (the stub kit over temp dirs, a project of its
    own) are read after the fence, the file is password-protected (a private password file as the same-host move makes it,
    D-397, deleted when the move is done), verified and restored with the password (and refused with a wrong or no one), and
    the staged Claude part is checked."""
    WRITES = int(os.environ.get("AFCLAUDE_REHEARSE_WRITES", "12"))
    EVERY_S = float(os.environ.get("AFCLAUDE_REHEARSE_EVERY_S", "10"))

    def timed(self, what, fn, *a, **kw):
        t0 = time.monotonic()
        out = fn(*a, **kw)
        self.m[what + "_s"] = round(time.monotonic() - t0, 1)
        return out

    def digests(self, db):
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return {t: table_digest(c, t) for t in backup._tables(c)}
        finally:
            c.close()

    def test_rehearsal(self):
        import notify
        choice = os.environ.get("AFCLAUDE_REHEARSE_CHOICE", "take")
        self.assertIn(choice, move.CHOICES)
        pushes: list[str] = []
        p = mock.patch.object(notify, "push", side_effect=lambda text: pushes.append(text))
        p.start()
        self.addCleanup(p.stop)
        claude = bool(os.environ.get(REHEARSE_CLAUDE))
        self.m = {"choice": choice, "with_claude": claude}
        bundle = os.environ[REHEARSE]
        self.m["source_bundle_bytes"] = os.path.getsize(bundle)
        # 1. the source, restored as the old server A (kept lineage restored-*: the live archive)
        self.conn.close()
        a_dir = os.path.join(self.tmp, "A")
        a = self.timed("restore_source", backup.restore, bundle, a_dir)
        self.db, self.archive = a["db"], os.path.join(a_dir, wal_archive.ARCHIVE_SUBDIR)
        self.env["AFCLAUDE_DB"] = self.db
        self.out_dir = os.path.join(self.tmp, "move-out")
        self.m["live_archive_bytes"] = wal_archive._dir_size(a["archive"])[0]
        if choice == "take":      # the old server's archive is the live-size one (its runner never stopped Litestream)
            os.rename(a["archive"], self.archive)
        self.pwfile = os.path.join(self.tmp, "same-host.pw")      # every move file is password-protected (D-381); the same-host
        bundle_crypt.write_password_file(self.pwfile, bundle_crypt.new_password())     # move picks its own and deletes it (D-397)
        self.password = bundle_crypt.read_password_file(self.pwfile)
        mv_kw: dict = {"password": self.password}
        if claude:         # E2: fixture config dirs (the export's shared layout) under the scratch copy, the same-host password file (D-397)
            lay = LayoutAdapter(self.tmp, self.db)
            lay.build_shared()
            kit = lay.shared_kit()
            look = move._look_at_claude(move.ClaudeOpts(kit=kit), self.db, True)
            mv_kw = {"claude": move.ClaudeOpts(kit=kit, accept=look["digest"]), "password": self.password,
                     "destination": os.path.join(self.tmp, "B")}
            self.m["claude_files"] = len(look["summary"]["extras"])
        self.conn = store.connect(self.db)
        self.addCleanup(self.conn.close)
        proj = self.conn.execute("SELECT name FROM projects LIMIT 1").fetchone()[0]
        # 2. Litestream on A for a few minutes with scripted writes
        def add(i):
            actions.perform(self.conn, "task.add", {"title": f"rehearsal-{i}", "project": proj}, actor="cli", via="cli")
        self.timed("litestream_start", self.start)
        moment = None
        for i in range(self.WRITES):
            add(i)
            if i == self.WRITES // 2:
                self.synced()
                time.sleep(2.2)
                moment = datetime.now(UTC).replace(microsecond=0)
                time.sleep(2.2)
            time.sleep(self.EVERY_S)
        self.synced()
        self.stop()
        add(99)                          # a frame the archive lacks: the catch-up has work to do
        self.m["tasks_in_a_before_move"] = self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        self.conn.close()
        # 3. the move
        res = self.timed("move", self.mv, choice, no_session_check=True, **mv_kw)
        self.m["move_bundle_bytes"] = res["size"]
        if claude:
            self.assertTrue(res["bundle"].endswith(".tar.gz.enc"))
            self.assertEqual((res["manifest"]["format_version"], res["manifest"]["claude"]["mode"]), (3, "shared"))
            self.assertIn("this host", store.fence_message(store.fence_read(self.db)))
        self.m["catch_up_s"] = (res["catch_up"] or {}).get("waited_s")
        self.assertEqual(res["manifest"]["kind"], "move")
        self.assertEqual(res["manifest"]["wal_archive"] is None, choice == "leave")
        # 4. A: writes refused with the move wording, reads fine, fence-status 77; unfence restores the writes
        conn = store.connect(self.db)
        try:
            with self.assertRaises(store.FenceActive) as cm:
                add_row = actions.perform(conn, "task.add", {"title": "refused", "project": proj}, actor="cli", via="cli")
            self.assertEqual(cm.exception.kind, "fence")
            self.assertIn("moved", str(cm.exception).lower())
            self.assertGreater(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)
        finally:
            conn.close()
        rc = subprocess.run([sys.executable, os.path.join(HERE, "store.py"), "fence-status"], capture_output=True,
                            env=dict(os.environ, AFCLAUDE_DB=self.db)).returncode
        self.assertEqual(rc, store.EXIT_MOVED)
        a_digests = self.digests(self.db)
        # 5. the new server B
        pw = self.password
        with self.assertRaisesRegex(backup.BackupError, "wrong password"):
            backup.verify(res["bundle"], b"not the password at all")
        with self.assertRaisesRegex(backup.BackupError, "password-protected"):
            backup.verify(res["bundle"])
        v = self.timed("verify", backup.verify, res["bundle"], pw)
        self.assertEqual(v["row_counts"], res["manifest"]["row_counts"])
        b_dir = os.path.join(self.tmp, "B")
        staged = os.path.join(self.tmp, "B-claude")
        b = self.timed("restore_move", backup.restore, res["bundle"], b_dir, password=pw, claude_into=staged if claude else None)
        if claude:
            self.assertTrue(os.path.isfile(os.path.join(staged, "config", ".credentials.json")))
            self.assertTrue(os.path.isfile(os.path.join(staged, "root", "CLAUDE.md")))
            self.m["claude_staged_files"] = sum(len(fs) for _d, _n, fs in os.walk(staged))
        os.remove(self.pwfile)            # the same-host move is done: the password file goes (D-397)
        self.assertTrue(b["paused"])
        self.assertTrue(os.path.isfile(os.path.join(b_dir, "master.key")))
        conn = store.connect(b["db"])
        try:
            self.assertEqual(backup.row_counts(conn), res["manifest"]["row_counts"])
            self.assertIn("moved from another server", actions.get_setting(conn, "automation_paused_reason"))
            self.assertTrue(actions.get_setting(conn, "automation_paused"))
            masterkey_ok = store.get_meta(conn, "master_key_check") is not None
        finally:
            conn.close()
        self.assertTrue(masterkey_ok)
        b_digests = self.digests(b["db"])
        self.m["tables_differing_a_vs_b"] = sorted(t for t in set(a_digests) | set(b_digests) if a_digests.get(t) != b_digests.get(t))
        self.assertLessEqual(set(self.m["tables_differing_a_vs_b"]), ALLOWED_DIFF, self.m["tables_differing_a_vs_b"])
        moved = [n for n in os.listdir(b_dir) if n.startswith("wal-archive.")]
        if choice == "take":
            self.assertTrue(any(n.startswith("wal-archive.moved-") for n in moved), moved)
            self.m["b_archive_bytes"] = sum(wal_archive._dir_size(os.path.join(b_dir, n))[0] for n in moved)
            want = os.path.join(self.tmp, "a-at-moment.db")
            wal_archive.restore_to(self.archive, want, moment)
            with self.assertRaises(rollback.RollbackError):
                self.rb(moment, b["db"])
            dry = self.rb(moment, b["db"], dry_run=True)
            self.assertTrue(dry["crosses_move"])
            self.m["rollback_dry_run"] = {k: dry[k] for k in ("archive", "moved_at", "crosses_move")}
            done = self.timed("rollback_across_move", self.rb, moment, b["db"], across_move=True)
            got, ref = self.digests(b["db"]), self.digests(want)
            for t in ("tasks", "task_events", "projects"):
                self.assertEqual(got[t], ref[t], t)
            self.m["rollback_equals_a_restore_of_the_moment"] = True
            self.assertTrue(done["crosses_move"])
        else:
            self.assertEqual(moved, [])
            self.m["b_archive_bytes"] = 0
            child = self.ls_on_b(b["db"])
            self.addCleanup(lambda: child.poll() is None and (child.terminate(), child.wait(30)))
            with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
                self.rb(moment, b["db"], dry_run=True, across_move=True)
            self.m["leave_refuses_a_moment_before_the_restore"] = True
        # 6. A: unfence gives its writes back
        res_unf = move.unfence(self.db, confirmed=True, actor="cli")
        self.assertEqual(res_unf["ended"]["kind"], "move")
        conn = store.connect(self.db)
        try:
            actions.perform(conn, "task.add", {"title": "after unfence", "project": proj}, actor="cli", via="cli")
        finally:
            conn.close()
        self.assertEqual(pushes, [])
        self.m["pushes"] = len(pushes)
        report = json.dumps(self.m, indent=2, sort_keys=True)
        print("\nREHEARSAL " + report, file=sys.stderr)
        if os.environ.get("AFCLAUDE_REHEARSE_REPORT"):
            with open(os.environ["AFCLAUDE_REHEARSE_REPORT"], "w", encoding="utf-8") as fh:
                fh.write(report + "\n")

    def rb(self, at, db, **kw):
        kw.setdefault("wait", 5)
        kw.setdefault("actor", "cli")
        return rollback.rollback(at, db, **kw)

    def ls_on_b(self, db):
        store.connect(db).close()
        child = subprocess.Popen([sys.executable, os.path.join(HERE, "wal_archive.py"), "wal-run"],
                                 env=dict(self.env, AFCLAUDE_DB=db), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        archive = os.path.join(os.path.dirname(db), wal_archive.ARCHIVE_SUBDIR)
        self.wait_for(lambda: any(f["level"] == wal_archive.SNAPSHOT_LEVEL for f in wal_archive.ltx_files(archive)), "B's first snapshot", 120)
        return child


class LayoutAdapter(te.SharedLayout):
    """The export test's shared-mode fixture layout (config dir, root, driven sessions) built under the rehearsal's scratch copy;
    its own project name, so the live copy's AFClaude project is left alone."""
    project_name = "E2Fixture"

    def __init__(self, tmp, db):
        self.tmp, self.db = tmp, db
        self.root = os.path.join(tmp, "workroot")
        os.makedirs(self.root)
        self.setting("working_root", self.root)

    def sql(self, fn):
        conn = store.connect(self.db)
        try:
            r = fn(conn)
            conn.commit()
            return r
        finally:
            conn.close()

    def setting(self, key, value):
        self.sql(lambda c: actions.perform(c, "setting.set", {"key": key, "value": value}, actor="cli", via="cli"))


def table_digest(c, name):
    h = hashlib.sha256()
    try:
        cur = c.execute(f'SELECT * FROM "{name}" ORDER BY rowid')
    except sqlite3.OperationalError:                     # WITHOUT ROWID: the primary key orders it
        pk = [r[1] for r in sorted((r for r in c.execute(f'PRAGMA table_info("{name}")') if r[5]), key=lambda r: r[5])]
        cur = c.execute(f'SELECT * FROM "{name}" ORDER BY ' + ", ".join(f'"{x}"' for x in pk))
    for row in cur:
        h.update(repr(tuple(row)).encode("utf-8", "surrogatepass"))
    return h.hexdigest()


# the tables a move / restore writes itself (install.moved on A after the bundle, install.restored + the runner state on B)
ALLOWED_DIFF = {"meta", "audit_log", "settings", "runner_state", "runner_jobs"}


if __name__ == "__main__":
    unittest.main()
