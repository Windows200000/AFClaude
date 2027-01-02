#!/usr/bin/env python3
"""Tests for the maintenance fence, the WAL archive in the bundle, restore to a moment and the rollback
(phase 5c step B5 of docs/phase5c_plan.md; D-175, D-173; temp DBs and directories only).

Without Litestream: the fence (writes fail with kind `fence` from `transaction`, `actions.perform`, a raw statement
and `migrate`; reads go on; the holder is let through; a connection opened before or during the fence is refused,
then works again), the long-lived processes (the test enumerates them: each exits on the fence), `hold_locks`,
the refused cases of a rollback and a bundle's manifest. With the real binary (AFCLAUDE_LITESTREAM or `litestream`
on the PATH; skipped with that reason when absent): a bundle with the archive and a restore to a moment from it,
a rollback on a live archive (the old archive kept, the new database on a new archive that restores exactly,
a second rollback to a moment of the old one), a writer in another process refused during the swap, and the
failure paths. No test signals a process but the Litestream child it started."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import fcntl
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
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import actions
import backup
import files
import failstop
import rollback
import runner
import schedule
import store
import wal_archive

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.environ.get(wal_archive.BIN_ENV) or shutil.which("litestream")
NEED_BIN = unittest.skipUnless(BIN and os.access(BIN, os.X_OK),
                               f"no Litestream binary: set {wal_archive.BIN_ENV} to one (the image has it)")
UTC = timezone.utc


def foreign_fence(db, **extra):
    """A fence another process holds (a token this process does not have)."""
    doc = dict({"reason": "rollback to 2026-01-01T00:00:00Z", "since": store.now_iso(), "token": "feedfeed",
                "pid": 1, "phase": "fenced"}, **extra)
    with open(store.fence_file(db), "w", encoding="utf-8") as fh:
        json.dump(doc, fh)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afclaude-rb-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "afclaude.db")
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.close)
        self.near_patch = mock.patch.object(rollback, "window_start_near", return_value=None)   # a test sets its own
        self.near = self.near_patch.start()
        self.addCleanup(self.near_patch.stop)

    def close(self):
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def add(self, title, conn=None):
        actions.perform(conn or self.conn, "task.add", {"title": title, "project": "P"}, actor="cli", via="cli")

    def titles(self, db):
        c = sqlite3.connect(db)
        try:
            return sorted(r[0] for r in c.execute("SELECT title FROM tasks"))
        finally:
            c.close()


class SentFiles(Base):
    """D-733: the real rollback; only the archive's restore to the moment is stood in for (a copy taken then)."""
    def send(self, data):
        incoming = files.Incoming(files.folder(self.conn), 0, None)
        incoming.write(data)
        done = incoming.finish()
        row = actions.perform(self.conn, "file.add", {"name": "n", "mime": done.mime, "size": done.size,
                                                      "sha256": done.sha256, "staged": done.staged},
                              actor="cli", via="cli")
        incoming.discard()
        return store.get_file(self.conn, row["id"])

    def test_files_removed_since_come_back_or_are_marked_gone(self):
        self.add("early")
        stored, lost = self.send(b"kept " * 100), self.send(b"lost " * 100)
        then = os.path.join(self.tmp, "then.db")
        backup.snapshot(self.db, then)
        store_dir = os.path.join(self.tmp, backup.BACKUP_SUBDIR, backup.STORE)
        os.makedirs(store_dir)
        shutil.copy(os.path.join(self.tmp, "files", files.blob_name(stored)), store_dir)
        actions.perform(self.conn, "file.remove", {"files": [stored["id"], lost["id"]], "reason": "done"},
                        actor="cli", via="cli")
        files.sweep(self.conn)
        self.conn.close()
        at = datetime.now(UTC)
        picked = rollback.Pick(os.path.join(self.tmp, "wal-archive"), at, at, at, False, False, None)
        with mock.patch.object(rollback, "pick", return_value=picked), \
                mock.patch.object(wal_archive, "restore_to", lambda _archive, to, _at: shutil.copy(then, to)):
            res = rollback.rollback(at, self.db, wait=1)
        self.assertEqual((res["files_brought_back"], res["files_gone"]),
                         ([f"#{stored['id']} 'n'"], [f"#{lost['id']} 'n'"]))
        with open(os.path.join(self.tmp, "files", files.blob_name(stored)), "rb") as f:
            self.assertEqual(f.read(), b"kept " * 100)
        conn = store.connect(self.db)
        try:
            self.assertIsNone(store.get_file(conn, stored["id"])["removed_at"])
            self.assertEqual(store.get_file(conn, lost["id"])["removed_reason"], rollback.GONE_REASON)
        finally:
            conn.close()
        self.assertNotIn("lost_files", backup.create(os.path.join(self.tmp, "after"), self.db))


class Fence(Base):
    def test_writes_fail_with_kind_fence_everywhere_and_reads_go_on(self):
        self.add("before")
        foreign_fence(self.db)
        with self.assertRaises(store.FenceActive) as cm:
            self.add("during")
        self.assertEqual(cm.exception.kind, "fence")
        with self.assertRaises(store.FenceActive):
            with store.transaction(self.conn):
                pass
        with self.assertRaises(store.FenceActive):             # a raw statement outside a transaction
            self.conn.execute("INSERT INTO meta(key, value) VALUES ('x', 'y')")
        with self.assertRaises(store.FenceActive):
            self.conn.executemany("UPDATE meta SET value=? WHERE key=?", [("a", "b")])
        with self.assertRaises(store.FenceActive):
            store.migrate(self.db)
        self.assertEqual(self.titles(self.db), ["before"])    # nothing got in
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)   # reads go on
        err = cm.exception                                     # the hand-back: no alert, a calm next step
        store.report_db_error(err, actor="cli", action="task.add")
        self.assertIn("none", err.escalation)
        self.assertIn("maintenance", store.handback(err)["next_step"])

    def test_a_connection_opened_during_the_fence_reads_then_works_after_it(self):
        self.add("before")
        foreign_fence(self.db)
        late = store.connect(self.db)
        self.addCleanup(late.close)
        self.assertEqual(late.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
        with self.assertRaises(store.FenceActive):
            self.add("x", late)
        os.remove(store.fence_file(self.db))
        self.add("after", late)                                # the same connection, the fence is gone
        self.assertEqual(self.titles(self.db), ["after", "before"])
        self.add("after2")                                     # and the one opened before it

    def test_the_holder_is_let_through_and_nobody_else(self):
        token = store.fence_acquire(self.db, "test")
        self.assertEqual(store.fence_read(self.db)["phase"], "fenced")
        self.add("held")                                       # this process holds it
        with self.assertRaises(store.FenceActive):
            store.fence_acquire(self.db, "second")             # one holder
        with self.assertRaises(store.FenceActive):
            store.fence_release(self.db, "someone-elses")
        store.fence_phase(self.db, token, "swapping")
        self.assertEqual(store.fence_read(self.db)["phase"], "swapping")
        store.fence_release(self.db, token)
        self.assertIsNone(store.fence_read(self.db))
        with self.assertRaises(store.NotFound):
            store.fence_release(self.db)

    def test_another_process_is_refused_with_kind_fence(self):
        store.fence_acquire(self.db, "test")
        code = ("import sys, actions, store\n"
                "c = store.connect(sys.argv[1])\n"
                "try:\n"
                "    actions.perform(c, 'task.add', {'title': 'x', 'project': 'P'}, actor='cli', via='cli')\n"
                "except store.DBError as e:\n"
                "    print('KIND', e.kind)\n")
        out = subprocess.run([sys.executable, "-c", code, self.db], cwd=HERE, capture_output=True, text=True,
                             timeout=60, env=dict(os.environ, AFCLAUDE_DB=self.db))
        self.assertIn("KIND fence", out.stdout, out.stderr)
        self.assertEqual(self.titles(self.db), [])

    def test_an_unreadable_fence_file_still_fences(self):
        with open(store.fence_file(self.db), "w") as fh:
            fh.write("not json")
        with self.assertRaises(store.FenceActive):
            self.add("x")


class LongLived(Base):
    """The long-lived processes: every one that serves or loops for ever exits on the fence (and is held off at
    its start while it stands). The enumeration reads the source, so a new long-lived process fails here until it
    is listed with its guard or its reason."""
    GUARDED = {"runner.py": "runner", "web.py": "web", "mcp_service.py": "mcp"}
    # the host's stdio MCP server: one process per Claude session, connecting per call (`db()`), so it never holds
    # a stale connection; the fence reaches it as the calm error of a failed write; Claude Code owns its restart
    EXEMPT = {"mcp_server.py"}
    PATTERN = re.compile(r"uvicorn\.(run|Server)\(|asyncio\.run\(|serve_forever\(|\bmcp\.run\(|\.run_stdio|http\.server\.")

    def read(self, name):
        with open(os.path.join(HERE, name), encoding="utf-8") as fh:
            return fh.read()

    def sources(self):
        for sub in ("", "dashboard", "docker", "hooks"):
            for name in sorted(os.listdir(os.path.join(HERE, sub))):
                if name.endswith(".py") and not name.startswith("test_"):
                    rel = os.path.join(sub, name) if sub else name
                    yield rel, self.read(rel)

    def test_the_enumeration_is_complete(self):
        found = {name for name, text in self.sources() if self.PATTERN.search(text.replace("# ", "#"))}
        found -= {"rollback.py", "store.py", "runner_jobs.py"}      # mention the patterns in comments or strings only
        listed = set(self.GUARDED) | self.EXEMPT
        self.assertEqual(found - listed, set(), "a long-lived process that does not exit on the fence")
        for name in self.GUARDED:
            text = self.read(name)
            self.assertIn("store.fence_startup_check(", text, name)
            self.assertIn("store.start_fence_watch(", text, name)
        self.assertIn("except store.FenceActive", self.read("runner.py"))
        mcp = self.read("mcp_server.py")
        self.assertRegex(mcp, r"def db\(\)[^\n]*\n\s+return store\.connect\(")

    def test_each_refuses_to_start_while_the_fence_stands(self):
        foreign_fence(self.db)
        with mock.patch.object(store, "DB_PATH", self.db):
            import mcp_service
            import web
            with mock.patch.object(runner, "log"), mock.patch.object(web.inbox_api, "log"):
                self.assertEqual(runner.serve(), store.EXIT_FENCED)
                self.assertEqual(web.serve(os.path.join(self.tmp, "x.sock")), store.EXIT_FENCED)
            with mock.patch("builtins.print"):
                self.assertEqual(mcp_service.serve("127.0.0.1", 1), store.EXIT_FENCED)

    def test_a_running_process_exits_when_the_fence_goes_up(self):
        seen = []
        done = []
        t = store.start_fence_watch("test", self.db, poll=0.05, exit_fn=lambda c: done.append(c), log=seen.append)
        time.sleep(0.2)
        self.assertEqual(done, [])
        foreign_fence(self.db)
        t.join(5)
        self.assertEqual(done, [store.EXIT_FENCED])
        self.assertIn("maintenance", seen[0])

    def test_the_runner_ends_on_a_fenced_write_without_an_alert_or_a_pause(self):
        lock = os.open(os.path.join(self.tmp, "runner.lock"), os.O_RDWR | os.O_CREAT)
        self.addCleanup(lambda: None)
        with mock.patch.object(store, "DB_PATH", self.db), \
                mock.patch.object(runner, "acquire_lock", return_value=lock), \
                mock.patch.object(runner.Runner, "boot", side_effect=store.FenceActive("fenced")), \
                mock.patch.object(runner.failstop, "fail") as fail, mock.patch.object(runner, "log"), \
                mock.patch.object(store, "start_fence_watch"), \
                mock.patch.object(runner, "Watchdog"):      # a real one would end this whole test process after 300 s
            self.assertEqual(runner.serve(), store.EXIT_FENCED)
        fail.assert_not_called()


class Locks(Base):
    def test_a_lock_that_stays_held_stops_the_rollback_and_nothing_is_kept(self):
        import fcntl
        held = os.open(os.path.join(self.tmp, rollback.WEB_LOCK), os.O_RDWR | os.O_CREAT)
        fcntl.flock(held, fcntl.LOCK_EX)
        self.addCleanup(os.close, held)
        t = [0.0]
        with self.assertRaisesRegex(rollback.RollbackError, "still held"):
            rollback.hold_locks(self.tmp, wait=3, poll=1, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        fcntl.flock(held, fcntl.LOCK_UN)
        fds = rollback.hold_locks(self.tmp, wait=1)             # the runner's lock was released again
        self.assertEqual(len(fds), 2)
        for fd in fds:
            os.close(fd)


class Refusals(Base):
    def test_a_moment_needs_a_time_zone(self):
        self.assertEqual(rollback.parse_at("2026-12-05T10:00:00Z"), datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
        self.assertEqual(rollback.parse_at("2026-12-05T11:00:00+01:00"), datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
        for bad in ("2026-12-05T10:00:00", "yesterday", ""):
            with self.assertRaises(rollback.RollbackError):
                rollback.parse_at(bad)

    def test_not_beside_the_runner_and_not_without_an_archive(self):
        at = datetime(2026, 12, 5, tzinfo=UTC)
        with mock.patch.object(rollback, "inside_service", return_value=True):
            with self.assertRaisesRegex(rollback.RollbackError, "one-off container"):
                rollback.rollback(at, self.db)
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
            rollback.rollback(at, self.db)
        self.assertIsNone(store.fence_read(self.db))
        self.assertEqual(os.listdir(self.tmp).count("afclaude.db"), 1)

    def cmdline(self, argv, pid=77, in_container=True):
        with mock.patch.object(store, "in_container", return_value=in_container), mock.patch("os.getpid", return_value=pid), \
                mock.patch("builtins.open", mock.mock_open(read_data="\0".join(argv).encode() + b"\0")):
            return rollback.inside_service()

    def test_inside_service_reads_the_main_process_of_every_service_container(self):
        entry = "/usr/local/bin/afclaude-entrypoint"
        self.assertTrue(self.cmdline(["/usr/bin/tini", "--", entry]))                     # single layout: no argument
        self.assertTrue(self.cmdline(["/usr/bin/tini", "--", entry, "runner"]))           # services layout
        self.assertTrue(self.cmdline(["/usr/bin/tini", "--", entry, "web"]))
        self.assertTrue(self.cmdline(["/usr/bin/tini", "--", entry, "mcp"]))
        self.assertFalse(self.cmdline(["python3", "backup.py", "rollback", "--at", "x"]))   # a one-off container
        self.assertFalse(self.cmdline(["/usr/bin/tini", "--", entry], pid=1))               # PID 1 itself
        self.assertFalse(self.cmdline(["/usr/bin/tini", "--", entry], in_container=False))

    def test_a_window_start_near_refuses_unless_forced_and_a_dry_run_reports_it(self):
        at = datetime(2026, 12, 5, tzinfo=UTC)
        self.near.return_value = datetime(2026, 12, 5, 22, 0, tzinfo=UTC)
        with self.assertRaisesRegex(rollback.RollbackError, "session-window start is at 2026-12-05T22:00:00Z"):
            rollback.rollback(at, self.db)
        self.assertIsNone(store.fence_read(self.db))
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):      # past the guard
            rollback.rollback(at, self.db, force=True)
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):      # a dry run only reports it
            rollback.rollback(at, self.db, dry_run=True)

    def test_the_guard_uses_the_windows_saved_in_the_db_not_the_code_defaults(self):
        import hashlib
        store.put_setting(self.conn, "window_tz", "Asia/Tokyo")
        store.put_setting(self.conn, "session_hours", 4)
        store.put_setting(self.conn, "window_days", {d: {"start": "07:30", "n": 1, "group": "weekly"} for d in actions.DAYS})
        self.conn.commit()
        cfg = rollback.schedule_of(self.db)
        self.assertEqual((cfg.tz, cfg.session_hours, cfg.days["mon"]["start"]), ("Asia/Tokyo", 4.0, "07:30"))
        self.assertNotEqual(cfg.tz, schedule.Config.every_day().tz)
        # a saved value that fails its check is the code default (as the runner reads it), not an error
        store.put_setting(self.conn, "session_hours", 99)
        self.conn.commit()
        self.assertEqual(rollback.schedule_of(self.db).session_hours, float(actions.SESSION_HOURS))
        store.put_setting(self.conn, "session_hours", 4)
        self.conn.commit()
        self.close()
        def digest():
            with open(self.db, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        before = digest()
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
            rollback.rollback(datetime(2026, 12, 5, tzinfo=UTC), self.db, dry_run=True)
        self.assertEqual(self.near.call_args.kwargs["cfg"].tz, "Asia/Tokyo")      # the guard got the saved windows
        self.assertEqual(digest(), before)                                         # and the dry run wrote nothing

    def test_window_start_near_uses_the_deploy_guard(self):
        cfg = schedule.Config.every_day()
        start = next(iter(schedule.session_slots(datetime(2026, 12, 5, tzinfo=UTC), datetime(2026, 12, 7, tzinfo=UTC), cfg)))[0]
        self.near_patch.stop()
        self.addCleanup(self.near_patch.start)
        self.assertEqual(rollback.window_start_near(start - timedelta(minutes=29), cfg), start)
        self.assertEqual(rollback.window_start_near(start + timedelta(minutes=29), cfg), start)
        self.assertIsNone(rollback.window_start_near(start + timedelta(minutes=31), cfg))
        sys.path.insert(0, os.path.join(HERE, "tools"))
        try:
            import deploy
        finally:
            sys.path.pop(0)
        self.assertEqual(rollback.START_GUARD, deploy.START_GUARD)

    def test_maintenance_end_by_hand(self):
        with self.assertRaisesRegex(rollback.RollbackError, "no maintenance fence"):
            rollback.maintenance_end(self.db)
        foreign_fence(self.db, phase="swapping")
        with self.assertRaisesRegex(rollback.RollbackError, "swapping"):
            rollback.maintenance_end(self.db)
        self.assertEqual(rollback.maintenance_status(self.db)["fence"]["phase"], "swapping")
        self.assertEqual(rollback.maintenance_end(self.db, force=True)["ended"]["token"], "feedfeed")
        self.assertIsNone(rollback.maintenance_status(self.db)["fence"])

    def test_restore_at_needs_an_archive_in_the_bundle(self):
        self.add("x")

        out = os.path.join(self.tmp, "bundles")
        made = backup.create(out, self.db)
        self.assertIsNone(made["manifest"]["wal_archive"])
        with self.assertRaisesRegex(backup.BackupError, "no WAL archive"):
            backup.restore(made["path"], os.path.join(self.tmp, "into"), at=datetime(2026, 1, 1, tzinfo=UTC))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "into", "afclaude.db")))

    def test_manifest_archive_rules(self):
        self.add("x")
        made = backup.create(os.path.join(self.tmp, "bundles"), self.db)
        m = made["manifest"]
        wal = {"files": 1, "bytes": 3, "oldest_restorable": "a", "newest": "b", "kept": []}
        h = {"sha256": "0" * 64, "size": 3, "mtime": 1}
        backup._check_manifest(dict(m, files=dict(m["files"], **{"wal-archive/ltx/0/1.ltx": h}), wal_archive=wal))
        for bad in (dict(m, wal_archive=wal),                                                   # no members for it
                    dict(m, files=dict(m["files"], **{"wal-archive/ltx/0/1.ltx": h})),          # members, no entry
                    dict(m, files=dict(m["files"], **{"wal-archive/../x": h}), wal_archive=wal),
                    dict(m, files=dict(m["files"], **{"elsewhere/x": h}), wal_archive=wal),
                    dict(m, files=dict(m["files"], **{"wal-archive/.hidden": h}), wal_archive=wal)):
            with self.assertRaises(backup.BackupError):
                backup._check_manifest(bad)


class Drain(Base):
    """Before the fence the runner is drained (D-257): no cut-off session run, bounded, nothing changed on a timeout."""
    def setUp(self):
        super().setUp()
        p = mock.patch.object(runner, "wake", return_value=True)       # no datagram to a runner that is not there
        p.start()
        self.addCleanup(p.stop)

    def hold_runner_lock(self):
        path = os.path.join(self.tmp, rollback.RUNNER_LOCK)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)

    def begin_run(self, job="window_start"):
        return actions.run_begin(self.conn, boot_id="a" * 32, job=job, key="k1", timeout_s=None, actor=f"runner:{job}",
                                 via="runner", rerun=False)

    def test_no_runner_nothing_to_drain(self):
        self.begin_run()                                        # a stale row of a dead runner: not waited for
        said = []
        self.assertFalse(rollback.drain_runner(self.db, self.tmp, timedelta(0), out=said.append))
        self.assertIsNone(actions.runner_drain(self.conn))
        self.assertIn("nothing to drain", said[0])

    def test_a_session_run_that_does_not_end_is_a_rollback_error_and_the_drain_is_lifted(self):
        self.hold_runner_lock()
        self.begin_run()
        said = []
        with self.assertRaisesRegex(rollback.RollbackError, "not cut off; nothing was changed"):
            rollback.drain_runner(self.db, self.tmp, timedelta(0), out=said.append)
        self.assertTrue(any("NOT drained" in m for m in said))
        self.assertIsNone(actions.runner_drain(self.conn))
        self.assertIsNone(store.fence_read(self.db))

    def test_drained_when_no_session_run_runs(self):
        self.hold_runner_lock()
        self.assertTrue(rollback.drain_runner(self.db, self.tmp, timedelta(0), out=lambda m: None))
        self.assertIsNotNone(actions.runner_drain(self.conn))       # new session runs are held

    def test_the_drain_comes_before_the_fence_and_a_failed_drain_takes_no_fence(self):
        seen = []

        def drain(db, directory, wait=None):
            seen.append(store.fence_read(db))
            raise rollback.RollbackError("session runs were still running")
        with mock.patch.object(rollback, "drain_runner", side_effect=drain), \
                mock.patch.object(rollback, "prepare", return_value={"at": "x"}), \
                mock.patch.object(rollback, "_maintenance") as maint:
            with self.assertRaisesRegex(rollback.RollbackError, "still running"):
                rollback.rollback(datetime(2026, 12, 5, tzinfo=UTC), self.db)
        self.assertEqual(seen, [None])
        maint.assert_not_called()

    def test_a_window_start_that_came_near_during_the_drain_stops_the_rollback_and_lifts_the_drain(self):
        self.hold_runner_lock()
        self.near.side_effect = [None, datetime(2026, 12, 5, 1, 0, tzinfo=UTC)]   # clear before, near after
        with mock.patch.object(rollback, "prepare", return_value={"at": "x"}), \
                mock.patch.object(rollback, "_maintenance") as maint:
            with self.assertRaisesRegex(rollback.RollbackError, "drain's wait ran into it"):
                rollback.rollback(datetime(2026, 12, 5, tzinfo=UTC), self.db)
        maint.assert_not_called()
        self.assertIsNone(actions.runner_drain(self.conn))
        self.assertIsNone(store.fence_read(self.db))

    def test_force_skips_the_second_check_too(self):
        self.hold_runner_lock()
        self.near.return_value = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)
        with mock.patch.object(rollback, "prepare", return_value={"at": "x"}), \
                mock.patch.object(rollback, "_maintenance", return_value={"ok": 1}) as maint:
            rollback.rollback(datetime(2026, 12, 5, tzinfo=UTC), self.db, force=True)
        maint.assert_called_once()

    def test_a_dry_run_reports_what_runs_and_drains_nothing(self):
        self.hold_runner_lock()
        self.begin_run()
        with mock.patch.object(rollback, "prepare", return_value={"at": "x"}):
            res = rollback.rollback(datetime(2026, 12, 5, tzinfo=UTC), self.db, dry_run=True)
        self.assertTrue(res["runner_running"])
        self.assertEqual(res["session_runs"], ["run 1 window_start k1"])
        self.assertIsNone(actions.runner_drain(self.conn))


    def test_a_dry_run_reads_the_database_without_writing_even_its_journal_mode(self):
        # a restored copy (backup.py restore) is in journal mode DELETE; store.connect switched it to WAL (header
        # bytes, -wal/-shm files): the rehearsal's "the dry run changed the copy's database" (no litestream needed here)
        self.conn.close()
        c = sqlite3.connect(self.db)
        try:
            self.assertEqual(c.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        finally:
            c.close()
        d = os.path.dirname(self.db)
        def state():
            with open(self.db, "rb") as fh:
                return sorted(os.listdir(d)), hashlib.sha256(fh.read()).hexdigest()
        before = state()
        seen = {}
        def fake_prepare(db, at, work, read_only=False, across_move=True):
            seen["read_only"] = read_only
            return dict(rollback._live_facts(db, read_only), at="x")
        with mock.patch.object(rollback, "prepare", fake_prepare):
            res = rollback.rollback(datetime(2026, 12, 5, tzinfo=UTC), self.db, dry_run=True)
        self.assertTrue(seen["read_only"])
        self.assertEqual(res["session_runs"], [])
        self.assertEqual(state(), before)
        rollback.session_runs(self.db)                               # the normal open does change the file (the premise)
        self.assertNotEqual(state(), before)


class PickAcrossMove(Base):
    """pick across a move (docs/phase5c_b6_plan.md §5): windows made up, the directories real, only
    `wal_archive.window` is replaced (no Litestream needed)."""
    def setUp(self):
        super().setUp()
        self.windows = {}
        p = mock.patch.object(wal_archive, "window", self.window)
        p.start()
        self.addCleanup(p.stop)

    def window(self, d):
        w = self.windows[os.path.basename(d)]
        if isinstance(w, Exception):
            raise w
        return w

    def lineage(self, name, lo, hi):
        os.makedirs(os.path.join(self.tmp, name))
        self.windows[name] = (lo, hi)

    def broken(self, name):
        os.makedirs(os.path.join(self.tmp, name))
        self.windows[name] = wal_archive.WalArchiveError("the WAL archive could not be read", "damaged")

    def at(self, day, hour=0, minute=0):
        return datetime(2026, 12, day, hour, minute, tzinfo=UTC)

    def server_moved(self):
        """old server: kept (before a rollback) 1.-3., moved 3.-10. (bundle 10. 12:00); the new server's own archive
        from 10. 12:30, rolled back on 12. (kept 10.-12., a new active one from then)."""
        self.lineage("wal-archive.before-20261203T000000Z", self.at(1), self.at(3))
        self.lineage("wal-archive.moved-20261210T120000Z", self.at(3), self.at(10, 11, 59))
        self.lineage("wal-archive.before-20261212T000000Z", self.at(10, 12, 30), self.at(12))
        self.lineage("wal-archive", self.at(12, 0, 1), self.at(14))

    def test_a_moment_in_the_moved_lineage_crosses_the_move_and_names_its_time(self):
        self.server_moved()
        p = rollback.pick(self.tmp, self.at(5))
        self.assertEqual((os.path.basename(p.archive), p.at, p.crosses_move, p.moved),
                         ("wal-archive.moved-20261210T120000Z", self.at(5), True, self.at(10, 12)))

    def test_a_kept_lineage_older_than_the_moved_one_crosses_too(self):
        self.server_moved()
        p = rollback.pick(self.tmp, self.at(2))
        self.assertEqual((os.path.basename(p.archive), p.crosses_move, p.moved),
                         ("wal-archive.before-20261203T000000Z", True, self.at(10, 12)))

    def test_the_new_servers_own_history_does_not_cross(self):
        self.server_moved()
        for d, name in ((self.at(13), "wal-archive"), (self.at(11), "wal-archive.before-20261212T000000Z")):
            p = rollback.pick(self.tmp, d)
            self.assertEqual((os.path.basename(p.archive), p.crosses_move, p.moved), (name, False, None))

    def test_the_fenced_gap_resolves_to_the_moved_lineages_newest_moment(self):
        self.server_moved()
        asked = self.at(10, 12, 10)                       # after the fence, before the new archive began: no write happened
        p = rollback.pick(self.tmp, asked)
        self.assertEqual((os.path.basename(p.archive), p.at, p.crosses_move), ("wal-archive.moved-20261210T120000Z",
                                                                              self.at(10, 11, 59), True))

    def test_the_gap_without_a_new_archive_ends_at_the_restore_never_at_now(self):
        self.lineage("wal-archive.moved-20261210T120000Z", self.at(3), self.at(10, 11, 59))
        restored = [rollback.MoveRestore(self.at(10, 12), self.at(10, 12, 5))]
        self.assertEqual(rollback.pick(self.tmp, self.at(10, 12, 1), restored).at, self.at(10, 11, 59))
        for r in (restored, []):                           # after the restore (or no restore known): not the gap
            with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
                rollback.pick(self.tmp, self.at(10, 17), r)

    def test_a_restore_of_an_older_bundle_does_not_bound_its_gap(self):
        self.lineage("wal-archive.moved-20261210T120000Z", self.at(3), self.at(10, 11, 59))
        old = rollback.MoveRestore(self.at(8, 11), self.at(8, 12))        # an older move's restore here, then this lineage's
        earlier = [old, rollback.MoveRestore(self.at(10, 12), self.at(10, 12, 5))]
        self.assertEqual(rollback.pick(self.tmp, self.at(10, 12, 1), earlier).at, self.at(10, 11, 59))
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
            rollback.pick(self.tmp, self.at(10, 12, 1), [old])     # only another bundle's restore: no bound

    def test_a_gap_moment_with_an_active_archive_that_cannot_be_read_is_refused(self):
        self.lineage("wal-archive.moved-20261210T120000Z", self.at(3), self.at(10, 11, 59))
        self.broken("wal-archive")
        with self.assertRaisesRegex(rollback.RollbackError, "its archive can't be read: wal-archive: .*damaged"):
            rollback.pick(self.tmp, self.at(13), self.at(10, 12, 5))
        self.assertEqual(rollback.pick(self.tmp, self.at(5)).crosses_move, True)    # the moved lineage itself is fine

    def test_a_gap_moment_counts_as_crossing_and_says_so(self):
        self.server_moved()
        p = rollback.pick(self.tmp, self.at(10, 12, 10))
        self.assertEqual((p.gap, p.crosses_move, p.moved), (True, True, self.at(10, 12)))
        self.assertFalse(rollback.pick(self.tmp, self.at(5)).gap)

    def test_after_two_moves_the_move_to_this_server_is_the_latest(self):
        self.lineage("wal-archive.moved-20261205T000000Z", self.at(1), self.at(4, 23, 59))
        self.lineage("wal-archive.moved-20261210T120000Z", self.at(5, 0, 5), self.at(10, 11, 59))
        self.assertEqual(rollback.pick(self.tmp, self.at(2)).moved, self.at(10, 12))
        self.assertEqual(rollback.pick(self.tmp, self.at(7)).moved, self.at(10, 12))

    def test_the_old_servers_lineages_cross_even_when_the_moved_one_cannot_be_read(self):
        self.lineage("wal-archive.before-20261203T000000Z", self.at(1), self.at(3))
        self.broken("wal-archive.moved-20261210T120000Z")
        self.lineage("wal-archive", self.at(10, 12, 30), self.at(14))
        p = rollback.pick(self.tmp, self.at(2))
        self.assertEqual((p.crosses_move, p.moved), (True, self.at(10, 12)))
        self.assertEqual(rollback.pick(self.tmp, self.at(13)).crosses_move, False)

    def restored(self, kind, at, bundle="2026-12-10T12:00:00.000Z"):
        """An install.restored row as backup.restore writes it: ts is this server's clock, restored_from.created_at
        the bundle's time (the name of the moved lineage)."""
        self.conn.execute("INSERT INTO audit_log(ts, actor, via, action, target_type, target_id, after) VALUES (?, 'cli', 'cli', "
                          "'install.restored', 'install', '', ?)",
                          (at, json.dumps({"restored_from": {"kind": kind, "created_at": bundle}})))
        self.conn.commit()

    def real_restore(self, kind, bundle, ts):
        """The real action on this database, this server's clock at `ts` (aware UTC)."""
        src = {"install_id": store.get_meta(self.conn, "install_id"), "install_epoch": 0, "app_version": None,
               "schema_version": store.SCHEMA_VERSION, "bundle_sha256": "0" * 64, "kind": kind, "created_at": bundle}
        with mock.patch.object(store, "_utcnow", return_value=ts):
            actions.perform(self.conn, "install.restored", {"source": src}, actor="cli", via="cli")

    def test_the_move_restores_come_from_the_audit_log_and_a_later_rollback_leaves_them(self):
        self.restored("move", "2026-12-10T12:05:00.000Z")
        self.restored("rollback", "2026-12-12T00:00:00.000Z")            # a later rollback here: not a move restore
        self.restored("move", "2026-12-13T08:00:00.000Z", bundle="2026-12-13T07:00:00.250Z")
        self.assertEqual(rollback._live_facts(self.db)["move_restores"],
                         [rollback.MoveRestore(self.at(10, 12), self.at(10, 12, 5)),
                          rollback.MoveRestore(self.at(13, 7).replace(microsecond=250000), self.at(13, 8))])

    def test_a_later_rollback_restore_does_not_unbound_the_moves_gap(self):
        """Through the real action: meta.restored_from/at is overwritten by the later rollback, the audit log is not."""
        for kind in ("move", "rollback"):
            self.real_restore(kind, "2026-12-10T12:00:00.000Z", self.at(10, 12, 5))
        self.assertEqual(json.loads(store.get_meta(self.conn, "restored_from"))["kind"], "rollback")
        restores = rollback._live_facts(self.db)["move_restores"]
        self.assertEqual(len(restores), 1)
        self.lineage("wal-archive.moved-20261210T120000000Z", self.at(3), self.at(10, 11, 59))
        self.assertTrue(rollback.pick(self.tmp, self.at(10, 12, 1), restores).gap)
        self.assertFalse(rollback.pick(self.tmp, self.at(10, 12, 1), restores).at == self.at(10, 12, 1))   # resolves to the newest
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):         # past the restore: not the gap
            rollback.pick(self.tmp, self.at(10, 12, 6), restores)

    def test_a_skewed_clock_on_the_new_server_still_ends_the_gap_at_the_real_restore(self):
        """F1: this server's clock is an hour behind the old one's, so its restore row is stamped before the bundle
        time: the row is matched by its bundle, not by comparing the two clocks."""
        self.real_restore("move", "2026-12-10T12:00:00.250Z", self.at(10, 11, 5))
        name = "wal-archive.moved-20261210T120000250Z"
        self.lineage(name, self.at(3), self.at(10, 10))
        restores = rollback._live_facts(self.db)["move_restores"]
        self.assertEqual(restores[0].at, self.at(10, 11, 5))
        self.assertEqual(restores[0].bundle, rollback._moved_time(os.path.join(self.tmp, name)))   # the same moment, to the ms
        gap = rollback.pick(self.tmp, self.at(10, 10, 30), restores)       # after the newest moment, before the restore
        self.assertEqual((gap.gap, gap.crosses_move, gap.at), (True, True, self.at(10, 10)))
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):       # past the restore: not the gap
            rollback.pick(self.tmp, self.at(10, 11, 30), restores)

    def test_a_restore_of_another_bundle_does_not_end_the_gap(self):
        self.real_restore("move", "2026-12-09T08:00:00.000Z", self.at(10, 12, 30))     # an earlier move's bundle
        self.lineage("wal-archive.moved-20261210T120000000Z", self.at(3), self.at(10, 11, 59))
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
            rollback.pick(self.tmp, self.at(10, 12, 1), rollback._live_facts(self.db)["move_restores"])

    def test_a_row_without_a_readable_bundle_time_is_an_error(self):
        self.restored("move", "2026-12-10T12:05:00.000Z", bundle="yesterday")
        with self.assertRaisesRegex(rollback.RollbackError, "install.restored row of the audit log can't be read"):
            rollback._live_facts(self.db)

    def test_an_unreadable_install_restored_row_is_an_error(self):
        self.conn.execute("INSERT INTO audit_log(ts, actor, via, action, target_type, target_id, after) VALUES "
                          "('2026-12-10T12:05:00.000Z', 'cli', 'cli', 'install.restored', 'install', '', 'not json')")
        self.conn.commit()
        with self.assertRaisesRegex(rollback.RollbackError, "install.restored row of the audit log can't be read"):
            rollback._live_facts(self.db)

    def test_a_gap_moment_is_refused_without_across_move_with_its_own_wording(self):
        self.server_moved()
        self.restored("move", "2026-12-10T12:05:00.000Z")
        self.windows.pop("wal-archive.before-20261212T000000Z")
        os.rmdir(os.path.join(self.tmp, "wal-archive.before-20261212T000000Z"))
        self.windows.pop("wal-archive")
        os.rmdir(os.path.join(self.tmp, "wal-archive"))
        with mock.patch.object(wal_archive, "restore_to", side_effect=wal_archive.WalArchiveError("stop here")) as rt:
            with self.assertRaisesRegex(rollback.RollbackError, "falls between the move to this server \\(2026-12-10T12:00:00Z\\) "
                                        "and its restore here.*state the move carried \\(2026-12-10T11:59:00Z\\).*--across-move"):
                rollback.rollback(self.at(10, 12, 2), self.db)
            rt.assert_not_called()                                   # refused before any restore
            with self.assertRaisesRegex(rollback.RollbackError, "stop here"):
                rollback.rollback(self.at(10, 12, 2), self.db, across_move=True)
            self.assertEqual(rt.call_args[0][2], self.at(10, 11, 59))       # the moved state, not the asked moment
            with self.assertRaisesRegex(rollback.RollbackError, "stop here"):
                rollback.rollback(self.at(10, 12, 2), self.db, dry_run=True)

    def test_no_moved_lineage_no_gap_rule_and_the_error_names_every_window(self):
        self.lineage("wal-archive", self.at(10, 12, 30), self.at(14))
        with self.assertRaisesRegex(rollback.RollbackError, r"wal-archive: 2026-12-10T12:30:00Z \.\. 2026-12-14T00:00:00Z"):
            rollback.pick(self.tmp, self.at(9))
        self.lineage("wal-archive.before-20261208T000000Z", self.at(1), self.at(8))
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):     # a hole between kept and active
            rollback.pick(self.tmp, self.at(9))

    def test_a_crossing_rollback_is_refused_without_across_move_and_the_dry_run_shows_it(self):
        self.server_moved()
        seen = {}

        def fake_restore(archive, out, at=None):
            seen["restored"] = (os.path.basename(archive), at)
            raise wal_archive.WalArchiveError("stop here", "the restore is not the point")
        with mock.patch.object(wal_archive, "restore_to", fake_restore):
            with self.assertRaisesRegex(rollback.RollbackError, "at or before the move to this server .*2026-12-10T12:00:00Z.*--across-move"):
                rollback.rollback(self.at(5), self.db)
            self.assertNotIn("restored", seen)                            # refused before any restore
            with self.assertRaisesRegex(rollback.RollbackError, "stop here"):      # --across-move and the dry run go on
                rollback.rollback(self.at(5), self.db, across_move=True)
            self.assertEqual(seen["restored"], ("wal-archive.moved-20261210T120000Z", self.at(5)))
            with self.assertRaisesRegex(rollback.RollbackError, "stop here"):
                rollback.rollback(self.at(5), self.db, dry_run=True)
        self.assertIsNone(store.fence_read(self.db))

    def test_only_an_archive_with_no_file_at_all_counts_as_empty(self):
        d = os.path.join(self.tmp, "wal-archive")
        os.makedirs(os.path.join(d, "ltx", "0"))
        self.assertTrue(rollback._restores_nothing(d))
        with open(os.path.join(d, "ltx", "0", "x.ltx"), "wb") as fh:
            fh.write(b"x")
        self.assertFalse(rollback._restores_nothing(d))             # a file, snapshot or not: kept

    def test_the_cli_takes_across_move(self):
        with mock.patch.object(rollback, "rollback", return_value={"ok": 1}) as rb, mock.patch("sys.stdout"):
            self.assertEqual(rollback.main(["rollback", "--at", "2026-12-05T00:00:00Z", "--across-move"]), 0)
            self.assertTrue(rb.call_args.kwargs["across_move"])
            rollback.main(["rollback", "--at", "2026-12-05T00:00:00Z"])
            self.assertFalse(rb.call_args.kwargs["across_move"])

    # ranges: what the Server page is told can be gone back to, from the same windows
    def test_ranges_gaps_between_the_windows_a_move_and_an_archive_that_stopped(self):
        self.server_moved()
        self.broken("wal-archive.restored-20261201T000000Z")
        got = rollback.ranges(self.tmp, self.at(14, 0, 5))
        self.assertEqual((got["oldest"], got["newest"], got["unreadable"]), (self.at(1), self.at(14), 1))
        self.assertEqual(got["gaps"], [(self.at(10, 11, 59), self.at(10, 12, 30)), (self.at(12), self.at(12, 0, 1))])
        self.assertEqual(rollback.ranges(self.tmp, self.at(15))["gaps"][-1], (self.at(14), None))

    def test_ranges_with_no_archive_at_all(self):
        self.assertEqual(rollback.ranges(self.tmp, self.at(1)),
                         {"oldest": None, "newest": None, "gaps": [], "unreadable": 0})



class RePending(Base):
    def test_rows_handled_after_the_moment_are_pending_again_in_the_restored_database(self):
        self.conn.execute("INSERT INTO inbox_messages(created_at, created_by, session_id, text) VALUES "
                          "('2026-12-01T00:00:00.000Z', 'owner', 's', 'one'), ('2026-12-01T00:00:00.000Z', 'owner', 's', 'two')")
        self.conn.execute("INSERT INTO scheduled_jobs(id, run_at, cmd, payload, created_at, actor, via, updated_at) VALUES "
                          "('j1', '2026-12-01T01:00:00.000Z', 'x', '{}', 'c', 'cli', 'cli', 'u')")
        self.conn.commit()
        moment = os.path.join(self.tmp, "moment.db")
        backup.snapshot(self.db, moment)
        self.conn.execute("UPDATE inbox_messages SET status='delivered' WHERE text='one'")
        self.conn.execute("UPDATE scheduled_jobs SET status='started'")
        self.conn.commit()
        self.assertEqual(rollback.repending(self.db, moment), {"inbox_messages": 1, "scheduled_jobs": 1})
        self.assertEqual(rollback.repending(moment, moment), {"inbox_messages": 0, "scheduled_jobs": 0})

    def test_noted_messages_handled_since_count_too_delivered_and_answered_ones_do_not(self):
        for text in ("a", "b", "c", "d"):
            self.conn.execute("INSERT INTO inbox_messages(created_at, created_by, session_id, text, status) VALUES "
                              "('2026-12-01T00:00:00.000Z', 'owner', 's', ?, 'noted')", (text,))
        self.conn.execute("INSERT INTO inbox_messages(created_at, created_by, session_id, text, status) VALUES "
                          "('2026-12-01T00:00:00.000Z', 'owner', 's', 'e', 'delivered'), "
                          "('2026-12-01T00:00:00.000Z', 'owner', 's', 'f', 'error')")
        self.conn.commit()
        moment = os.path.join(self.tmp, "moment.db")
        backup.snapshot(self.db, moment)
        self.conn.execute("UPDATE inbox_messages SET status='included' WHERE text='a'")     # went along since
        self.conn.execute("UPDATE inbox_messages SET status='answered' WHERE text='b'")
        self.conn.execute("UPDATE inbox_messages SET status='pending' WHERE text='c'")      # still open live
        self.conn.execute("UPDATE inbox_messages SET status='included' WHERE text IN ('e', 'f')")
        self.conn.commit()
        # a, b handled since (c, d still open in the live one; delivered and error were not open at the moment)
        self.assertEqual(rollback.repending(self.db, moment)["inbox_messages"], 2)


class StaleFence(Base):
    """A fence older than the bound is alerted once; a fresh one is not (D-234, D-257)."""
    def setUp(self):
        super().setUp()
        self.notify = mock.Mock()
        p = mock.patch.object(store, "NOTIFY", self.notify)
        p.start()
        self.addCleanup(p.stop)

    def old(self, minutes):
        return store.iso_ms(store._utcnow() - timedelta(minutes=minutes))

    def test_a_fresh_fence_is_not_alerted(self):
        foreign_fence(self.db, since=self.old(5))
        self.assertTrue(store.fence_startup_check("runner", self.db, log=lambda m: None))
        self.notify.assert_not_called()

    def test_a_stale_fence_is_alerted_once_over_all_services_and_again_after_it_ended(self):
        foreign_fence(self.db, since=self.old(45))
        said = []
        for component in ("runner", "web", "mcp", "runner"):
            self.assertTrue(store.fence_startup_check(component, self.db, log=said.append))
        self.assertEqual(self.notify.call_count, 1)
        subject, body = self.notify.call_args[0]
        self.assertIn("maintenance for too long", subject)
        self.assertIn("backup.py maintenance status", body)
        self.assertEqual(len([m for m in said if "older than 30 min" in m]), 4)
        store.fence_release(self.db)                                 # ended by hand: the episode closes (a push says so)
        self.assertEqual(self.notify.call_count, 2)
        foreign_fence(self.db, since=self.old(45))
        store.fence_startup_check("runner", self.db, log=lambda m: None)
        self.assertEqual(self.notify.call_count, 3)

    def test_a_fence_file_removed_by_hand_closes_the_episode(self):
        foreign_fence(self.db, since=self.old(45))
        store.fence_startup_check("runner", self.db, log=lambda m: None)
        self.assertEqual(self.notify.call_count, 1)
        os.unlink(store.fence_file(self.db))                         # rm, not fence_release
        self.assertFalse(store.fence_startup_check("runner", self.db, log=lambda m: None))
        self.assertEqual(self.notify.call_count, 2)                   # the episode closed (a push says so)
        foreign_fence(self.db, since=self.old(45))                    # the next stale fence is alerted again
        store.fence_startup_check("runner", self.db, log=lambda m: None)
        self.assertEqual(self.notify.call_count, 3)
        os.unlink(store.fence_file(self.db))
        store.fence_startup_check("runner", self.db, log=lambda m: None)
        store.fence_startup_check("runner", self.db, log=lambda m: None)
        self.assertEqual(self.notify.call_count, 4)                   # closed once only

    def test_an_unreadable_fence_file_is_aged_by_its_mtime(self):
        path = store.fence_file(self.db)
        with open(path, "w") as fh:
            fh.write("{not json")
        store.fence_startup_check("runner", self.db, log=lambda m: None)
        self.notify.assert_not_called()
        old = time.time() - 3600
        os.utime(path, (old, old))
        store.fence_startup_check("runner", self.db, log=lambda m: None)
        self.assertEqual(self.notify.call_count, 1)

    def test_the_migrate_cli_on_a_fenced_database_exits_76_with_no_alert(self):
        foreign_fence(self.db, since=self.old(1))
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            self.assertEqual(store.main(["migrate", "--db", self.db]), store.EXIT_FENCED)
        self.assertEqual(store.EXIT_FENCED, 76)
        self.assertIn("maintenance", err.getvalue())
        self.notify.assert_not_called()
        self.assertFalse(os.path.exists(store.fallback_path(self.db)))
        foreign_fence(self.db, since=self.old(60))                    # a stale fence: the one alert, still 76
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(store.main(["migrate", "--db", self.db]), 76)
        self.assertEqual(self.notify.call_count, 1)

    def test_the_entrypoint_leaves_on_76_before_anything_else_runs(self):
        with open(os.path.join(HERE, "docker", "entrypoint.sh"), encoding="utf-8") as fh:
            text = fh.read()
        i = text.index('python3 "$D/store.py" migrate')
        j = text.index('elif [ "$rc" -eq 76 ]; then')
        k = text.index("exit 76", j)
        self.assertLess(i, j)
        for later in ("store.py\" import-prompts", "prompts.py\" migrate", "ensure-key runner", "runner.py\" serve"):
            self.assertLess(k, text.index(later, j), later)


class FailstopFence(Base):
    """A failure while another process's fence stands is only logged (the fence's own refusals would raise false alerts)."""
    def run_fail(self, **kw):
        alert = mock.Mock()
        logs = []
        with mock.patch.object(store, "DB_PATH", self.db), mock.patch.object(failstop, "_set_pause", return_value=None) as pause:
            out = failstop.fail("inbox_worker", "a job child failed", "boom", log=logs.append, alert=alert, **kw)
        return out, alert, pause, logs

    def test_a_fence_of_another_process_only_logs(self):
        foreign_fence(self.db)
        out, alert, pause, logs = self.run_fail()
        alert.assert_not_called()
        pause.assert_not_called()
        self.assertTrue(out["fenced"])
        self.assertFalse(out["alerted"])
        self.assertIn("maintenance", logs[-1])

    def test_a_stale_fence_alerts_again(self):
        foreign_fence(self.db, since=store.iso_ms(store._utcnow() - timedelta(hours=2)))
        out, alert, pause, _ = self.run_fail()
        alert.assert_called_once()
        self.assertTrue(out["alerted"])

    def test_the_holder_of_the_fence_alerts(self):
        store.fence_acquire(self.db, "rollback")
        out, alert, pause, _ = self.run_fail()
        alert.assert_called_once()
        self.assertNotIn("fenced", out)

    def test_no_fence_no_change(self):
        out, alert, pause, _ = self.run_fail()
        alert.assert_called_once()
        pause.assert_called_once()


class ReplacedFile(Base):
    """A connection that spans a swap must not write into the replaced file (measured: it commits and is lost)."""
    def swap(self):
        new = os.path.join(self.tmp, "new.db")
        backup.snapshot(self.db, new)
        for suffix in ("-wal", "-shm"):
            if os.path.lexists(self.db + suffix):
                os.remove(self.db + suffix)
        os.replace(new, self.db)

    def test_an_old_connection_is_refused_after_the_swap_and_a_new_one_works(self):
        self.add("before")
        old = store.connect(self.db)
        self.addCleanup(old.close)
        self.add("same file", old)                              # the file is the one it opened
        self.swap()                                             # the fence is long gone: only the inode tells
        with self.assertRaisesRegex(store.FenceActive, "replaced by a rollback"):
            self.add("lost?", old)
        with self.assertRaises(store.FenceActive):
            old.execute("INSERT INTO meta(key, value) VALUES ('x', 'y')")
        with self.assertRaises(store.FenceActive):
            with store.transaction(old):
                pass
        self.assertEqual(old.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)    # reads still work
        fresh = store.connect(self.db)
        self.addCleanup(fresh.close)
        self.add("after", fresh)
        self.assertEqual(self.titles(self.db), ["after", "before", "same file"])
        err = store.FenceActive("x")
        store.report_db_error(err, actor="cli", action="task.add")                      # calm: no alert
        self.assertEqual(err.kind, "fence")


class Restored(Base):
    """Step 5 on the new database."""
    def facts(self):
        return {"install_id": store.get_meta(self.conn, "install_id"), "live_epoch": 0, "at": "2026-12-01T00:00:00Z",
                "schema_version": store.SCHEMA_VERSION}

    def test_a_rollback_always_pauses_whatever_restore_starts_paused_says(self):
        actions.perform(self.conn, "setting.set", {"key": "restore_starts_paused", "value": False}, actor="cli", via="cli")
        self.assertFalse(actions.get_setting(self.conn, "restore_starts_paused"))
        res = rollback._restored(self.db, self.facts(), "cli")
        self.assertTrue(res["paused"])
        self.assertIn("rolled back to 2026-12-01T00:00:00Z", res["reason"])
        self.assertTrue(actions.get_setting(self.conn, "automation_paused"))

    def test_the_heartbeat_is_the_swap_time_so_the_first_boot_misses_no_window_start(self):
        cfg = schedule.Config.every_day()
        moment = datetime(2026, 12, 1, tzinfo=UTC)
        swap = moment + timedelta(days=2, hours=12)                 # window starts of two nights in between
        self.assertTrue(schedule.session_slots(moment, swap, cfg))
        actions.runner_job_set(self.conn, "runner", actor="runner", via="runner", heartbeat_at=runner._iso(moment))
        with mock.patch.object(store, "_utcnow", return_value=swap):
            rollback._restored(self.db, self.facts(), "cli")
        row = store.get_runner_job(self.conn, "runner")
        self.assertEqual(store.parse_iso(row["heartbeat_at"]), swap)
        fails = []
        now = swap + timedelta(seconds=5)
        r = runner.Runner(self.conn, owns=frozenset({"window_start"}), clock=lambda: now, log_fn=lambda m: None,
                          fail=lambda *a, **k: fails.append(a), schedule_cfg=cfg, supervise={},
                          sock=os.path.join(self.tmp, "r.sock"))
        r.boot()
        r.plan(now)
        self.assertEqual(fails, [])


@NEED_BIN
class WithArchive(Base):
    """The real binary: Litestream as the runner runs it, writers through store/actions."""
    def setUp(self):
        super().setUp()
        self.child = None
        self.archive = os.path.join(self.tmp, wal_archive.ARCHIVE_SUBDIR)
        self.addCleanup(self.stop)
        self.env = dict(os.environ, AFCLAUDE_DB=self.db, **{wal_archive.BIN_ENV: BIN})
        self.alerts = mock.patch.object(rollback.failstop, "fail")
        self.fail_mock = self.alerts.start()
        self.addCleanup(self.alerts.stop)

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

    def moment(self):
        time.sleep(2.2)
        t = datetime.now(UTC).replace(microsecond=0)
        time.sleep(2.2)
        return t

    def history(self):
        """early rows, a moment, late rows, all archived; Litestream running."""
        self.start()
        self.add("early-1")
        self.add("early-2")
        self.synced()
        t = self.moment()
        self.add("late-1")
        self.synced()
        return t

    def dump(self, path):
        c = sqlite3.connect(path)
        try:
            return "\n".join(c.iterdump())
        finally:
            c.close()

    # ---- the bundle with the archive

    def test_a_bundle_with_the_archive_restores_to_a_moment(self):
        t = self.history()
        made = backup.create(os.path.join(self.tmp, "bundles"), self.db, with_archive=True)
        wal = made["manifest"]["wal_archive"]
        self.assertGreater(wal["files"], 2)
        self.assertEqual(sum(1 for n in made["manifest"]["files"] if n.startswith("wal-archive/")), wal["files"])
        self.assertEqual(backup.verify(made["path"])["wal_archive"], wal)
        into = os.path.join(self.tmp, "into")
        res = backup.restore(made["path"], into, at=t)
        self.assertEqual(self.titles(res["db"]), ["early-1", "early-2"])           # the earlier state, not the bundle's
        self.assertEqual(res["at"], wal_archive._iso(t))
        self.assertTrue(res["paused"])
        self.assertTrue(os.path.isdir(res["archive"]))                             # kept for a later rollback --at
        self.assertEqual(os.listdir(into).count("afclaude.db"), 1)
        into2 = os.path.join(self.tmp, "into2")                                    # without --at: the bundle's own time
        self.assertEqual(self.titles(backup.restore(made["path"], into2)["db"]), ["early-1", "early-2", "late-1"])
        with self.assertRaisesRegex(backup.BackupError, "outside the WAL archive"):
            backup.restore(made["path"], os.path.join(self.tmp, "into3"), at=datetime(2020, 1, 1, tzinfo=UTC))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "into3", "afclaude.db")))

    def test_a_tampered_archive_member_is_refused(self):
        self.history()
        made = backup.create(os.path.join(self.tmp, "bundles"), self.db, with_archive=True)
        name = next(n for n in made["manifest"]["files"] if n.startswith("wal-archive/"))
        bad = os.path.join(self.tmp, "bad.tar.gz")
        with tarfile.open(made["path"]) as src, tarfile.open(bad, "w:gz") as dst:
            for mi in src.getmembers():
                data = src.extractfile(mi).read()
                if mi.name == name:
                    data = bytes([data[0] ^ 1]) + data[1:]
                dst.addfile(mi, io.BytesIO(data))
        with self.assertRaisesRegex(backup.BackupError, "does not match its manifest"):
            backup.verify(bad)

    # ---- B6: move bundles and kept lineages

    def keep_a_copy(self, name):
        """Stop Litestream (a final sync) and keep a copy of the archive under a kept lineage's name."""
        self.stop()
        shutil.copytree(self.archive, os.path.join(self.tmp, name))

    def out(self):
        return os.path.join(self.tmp, "bundles")

    def test_a_move_bundle_with_the_archive_restores_paused_and_to_a_moment(self):
        t = self.history()
        made = backup.create(self.out(), self.db, with_archive=True, kind="move", password=testenv.MOVE_PW)
        self.assertEqual(made["manifest"]["kind"], "move")
        self.assertEqual(made["manifest"]["wal_archive"]["kept"], [])
        stamp = made["manifest"]["created_at"].replace("-", "").replace(":", "").replace(".", "")
        into = os.path.join(self.tmp, "into")
        res = backup.restore(made["path"], into, password=testenv.MOVE_PW)
        self.assertEqual(self.titles(res["db"]), ["early-1", "early-2", "late-1"])
        self.assertTrue(res["paused"])
        self.assertEqual(res["archive"], os.path.join(into, "wal-archive.moved-" + stamp))
        self.assertEqual(res["kept"], [])
        self.assertEqual(sorted(n for n in os.listdir(into) if n.startswith("wal-archive")), ["wal-archive.moved-" + stamp])
        self.assertEqual(os.stat(res["archive"]).st_mode & 0o077, 0)                # private
        res2 = backup.restore(made["path"], os.path.join(self.tmp, "into2"), at=t, password=testenv.MOVE_PW)
        self.assertEqual(self.titles(res2["db"]), ["early-1", "early-2"])           # the moved history is undoable
        self.assertTrue(res2["paused"])

    def test_a_move_bundle_whose_archive_did_not_catch_up_is_refused_and_leaves_nothing(self):
        self.history()
        self.stop()
        self.add("after-the-last-sync")                       # in the database, not in the archive
        with self.assertRaisesRegex(backup.BackupError, "did not catch up"):
            backup.create(self.out(), self.db, with_archive=True, kind="move", password=testenv.MOVE_PW)
        self.assertEqual(os.listdir(self.out()) if os.path.isdir(self.out()) else [], [])
        backup.create(self.out(), self.db, with_archive=True)                          # a daily bundle takes it as it is

    def test_kept_lineages_inside_the_retention_are_carried_and_older_ones_left_behind(self):
        self.history()
        kept = "wal-archive.before-20261201T101010Z"
        self.keep_a_copy(kept)
        later = store._utcnow() + timedelta(days=30)                                   # db_wal_retention_days is 7
        with mock.patch.object(store, "_utcnow", return_value=later):
            old = backup.create(self.out(), self.db, with_archive=True)
        self.assertEqual(old["manifest"]["wal_archive"]["kept"], [])
        self.assertFalse(any(n.startswith(kept) for n in old["manifest"]["files"]))
        made = backup.create(self.out(), self.db, with_archive=True, kind="move", password=testenv.MOVE_PW)
        wal = made["manifest"]["wal_archive"]
        self.assertEqual([k["name"] for k in wal["kept"]], [kept])
        members = [n for n in made["manifest"]["files"] if n.startswith(kept + "/")]
        self.assertEqual(len(members), wal["kept"][0]["files"])
        self.assertEqual(wal["files"], sum(1 for n in made["manifest"]["files"] if n.startswith("wal-archive/")))
        self.assertEqual(backup.verify(made["path"], testenv.MOVE_PW)["wal_archive"], wal)
        stamp = made["manifest"]["created_at"].replace("-", "").replace(":", "").replace(".", "")
        into = os.path.join(self.tmp, "into")
        res = backup.restore(made["path"], into, password=testenv.MOVE_PW)
        self.assertEqual(res["kept"], [os.path.join(into, kept)])
        self.assertEqual(res["archive"], os.path.join(into, "wal-archive.moved-" + stamp))
        self.assertEqual(sorted(n for n in os.listdir(into) if n.startswith("wal-archive")),
                         sorted([kept, "wal-archive.moved-" + stamp]))
        before = wal_archive.window(os.path.join(into, kept))
        self.assertEqual(before, wal_archive.window(res["archive"]))                   # the same history, under its own name
        self.assertFalse(os.path.exists(os.path.join(into, "wal-archive.junk")))

    def test_a_directory_beside_the_archive_the_format_does_not_know_fails_the_bundle(self):
        self.history()
        self.stop()
        os.makedirs(os.path.join(self.tmp, "wal-archive.junk", "ltx"))
        with self.assertRaisesRegex(backup.BackupError, "not a kept lineage"):
            backup.create(self.out(), self.db, with_archive=True)
        self.assertEqual(os.listdir(self.out()) if os.path.isdir(self.out()) else [], [])

    def test_a_restore_never_overwrites_a_lineage_and_a_tampered_kept_member_is_refused(self):
        self.history()
        kept = "wal-archive.restored-20261201T101010Z"
        self.keep_a_copy(kept)
        made = backup.create(self.out(), self.db, with_archive=True)
        stamp = made["manifest"]["created_at"].replace("-", "").replace(":", "").replace(".", "")
        for name in (kept, "wal-archive.restored-" + stamp):                           # a kept one; the active one's new name
            into = os.path.join(self.tmp, "into-" + name)
            os.makedirs(os.path.join(into, name))
            with self.assertRaisesRegex(backup.BackupError, "never overwrites an undo history"):
                backup.restore(made["path"], into)
            self.assertEqual(os.listdir(into), [name])                                  # no database, no key, no work dir
        member = next(n for n in made["manifest"]["files"] if n.startswith(kept + "/"))
        bad = os.path.join(self.tmp, "bad-kept.tar.gz")
        with tarfile.open(made["path"]) as src, tarfile.open(bad, "w:gz") as dst:
            for mi in src.getmembers():
                data = src.extractfile(mi).read()
                if mi.name == member:
                    data = bytes([data[0] ^ 1]) + data[1:]
                dst.addfile(mi, io.BytesIO(data))
        with self.assertRaisesRegex(backup.BackupError, "does not match its manifest"):
            backup.verify(bad)
        into = os.path.join(self.tmp, "into-bad")
        with self.assertRaisesRegex(backup.BackupError, "does not match its manifest"):
            backup.restore(bad, into)
        self.assertEqual(os.listdir(into), [])

    # ---- the rollback

    def rollback_to(self, t, **kw):
        self.stop()                                             # the runner's exit takes its Litestream with it
        self.conn.close()
        return rollback.rollback(t, self.db, wait=1, **kw)

    def swap_with_active(self, fill):
        """A rollback to a moment of a kept copy while the active archive is `fill`'s: -> the result."""
        t = self.history()
        self.keep_a_copy("wal-archive.restored-20261201T101010Z")
        shutil.rmtree(self.archive)
        fill(self.archive)
        self.conn.close()
        return rollback.rollback(t, self.db, wait=1)

    def test_the_swap_removes_an_active_archive_with_no_file_at_all(self):
        res = self.swap_with_active(lambda d: os.makedirs(os.path.join(d, "ltx", "0")))
        self.assertIsNone(res["kept_archive"])
        self.assertEqual(sorted(n for n in os.listdir(self.tmp) if n.startswith("wal-archive")),
                         ["wal-archive.restored-20261201T101010Z"])

    def test_the_swap_keeps_an_active_archive_with_a_file_but_no_snapshot_as_before(self):
        def fill(d):
            os.makedirs(os.path.join(d, "ltx", "0"))
            with open(os.path.join(d, "ltx", "0", "junk.ltx"), "wb") as fh:
                fh.write(b"not a snapshot")
        res = self.swap_with_active(fill)
        self.assertTrue(res["kept_archive"].startswith("wal-archive.before-"))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, res["kept_archive"], "ltx", "0", "junk.ltx")))

    def test_a_dry_run_changes_nothing(self):
        t = self.history()
        self.stop()
        self.conn.close()
        def state():
            return sorted(n for n in os.listdir(self.tmp) if not n.endswith(("-wal", "-shm"))), self.dump(self.db)
        before = state()
        res = rollback.rollback(t, self.db, dry_run=True)
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["row_counts_live_vs_restored"]["tasks"], [3, 2])
        self.assertEqual(state(), before)
        self.assertIsNone(store.fence_read(self.db))

    def test_a_dry_run_on_a_database_in_the_rollback_journal_leaves_its_file_byte_for_byte(self):
        # a restored copy (backup.py restore) is in journal mode DELETE; opening it with store.connect switched it to
        # WAL (header bytes) and left -wal/-shm files: the rehearsal's "the dry run changed the copy's database"
        t = self.history()
        self.stop()
        self.conn.close()
        c = sqlite3.connect(self.db)
        try:
            self.assertEqual(c.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        finally:
            c.close()
        def state():
            with open(self.db, "rb") as fh:
                return sorted(os.listdir(self.tmp)), hashlib.sha256(fh.read()).hexdigest()
        before = state()
        res = rollback.rollback(t, self.db, dry_run=True)
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["row_counts_live_vs_restored"]["tasks"], [3, 2])
        self.assertEqual(state(), before)

    def test_rollback_to_a_moment_keeps_the_old_database_and_archive_and_starts_a_new_archive(self):
        t = self.history()
        epoch = actions.install_epoch(self.conn)
        res = self.rollback_to(t)
        self.assertEqual(self.titles(self.db), ["early-1", "early-2"])
        self.assertEqual(self.titles(res["before"]), ["early-1", "early-2", "late-1"])      # the state it left
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, res["kept_archive"])))
        self.assertFalse(os.path.exists(self.archive))
        self.assertIsNone(store.fence_read(self.db))
        self.assertEqual(os.path.exists(self.db + "-wal"), False)
        conn = store.connect(self.db)
        try:
            self.assertEqual(actions.install_epoch(conn), epoch + 1)
            self.assertTrue(actions.get_setting(conn, "automation_paused"))            # D-173
            self.assertIn("rolled back to", actions.get_setting(conn, "automation_paused_reason"))
            self.assertIn('"kind": "rollback"', store.get_meta(conn, "restored_from"))
        finally:
            conn.close()
        self.fail_mock.assert_not_called()
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith(".maintenance") or n.startswith(".rollback-")], [])
        # Litestream starts on the new database: a NEW archive that restores exactly (the old one would not)
        self.conn = store.connect(self.db)
        self.start()
        self.add("after-1")
        self.add("after-2")
        self.synced()
        self.stop()
        latest = os.path.join(self.tmp, "latest.db")
        wal_archive.restore_to(self.archive, latest)
        self.assertEqual(self.titles(latest), ["after-1", "after-2", "early-1", "early-2"])
        self.assertEqual(self.dump(latest), self.dump(self.db))
        # and a moment before the rollback is still reachable, from the kept archive
        self.assertEqual(os.path.basename(rollback.pick(self.tmp, t).archive), res["kept_archive"])
        self.assertEqual(rollback.pick(self.tmp, wal_archive.window(self.archive)[1]).archive, self.archive)

    def test_a_moment_outside_every_archive_changes_nothing(self):
        self.history()
        self.stop()
        self.conn.close()
        listing = sorted(os.listdir(self.tmp))
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
            rollback.rollback(datetime(2020, 1, 1, tzinfo=UTC), self.db)
        self.assertEqual(sorted(os.listdir(self.tmp)), listing)
        self.assertIsNone(store.fence_read(self.db))
        conn = store.connect(self.db)
        try:
            self.assertFalse(actions.get_setting(conn, "automation_paused"))
        finally:
            conn.close()

    def test_a_writer_in_another_process_is_refused_during_the_swap(self):
        t = self.history()
        probe = []
        code = ("import sys, actions, store\n"
                "c = store.connect(sys.argv[1])\n"
                "try:\n"
                "    actions.perform(c, 'task.add', {'title': 'intruder', 'project': 'P'}, actor='cli', via='cli')\n"
                "    print('WROTE')\n"
                "except store.DBError as e:\n"
                "    print('KIND', e.kind)\n")
        real = rollback.hold_locks

        def hold(directory, wait):
            out = subprocess.run([sys.executable, "-c", code, self.db], cwd=HERE, env=self.env, capture_output=True,
                                 text=True, timeout=60)
            probe.append(out.stdout.strip())
            return real(directory, wait)
        with mock.patch.object(rollback, "hold_locks", hold):
            res = self.rollback_to(t)
        self.assertEqual(probe, ["KIND fence"])
        self.assertNotIn("intruder", self.titles(self.db) + self.titles(res["before"]))

    def test_a_failure_before_the_swap_ends_the_fence_and_pauses(self):
        t = self.history()
        with mock.patch.object(rollback, "hold_locks", side_effect=rollback.RollbackError("a process did not stop")):
            with self.assertRaisesRegex(rollback.RollbackError, "did not stop"):
                self.rollback_to(t)
        self.assertIsNone(store.fence_read(self.db))
        self.assertEqual(self.titles(self.db), ["early-1", "early-2", "late-1"])      # the live database as it was
        conn = store.connect(self.db)
        try:
            self.assertIn("before the swap", actions.get_setting(conn, "automation_paused_reason"))
        finally:
            conn.close()
        self.assertEqual(self.fail_mock.call_count, 1)
        self.assertIn("failed", self.fail_mock.call_args[0][1])

    def test_a_pause_that_fails_before_the_swap_still_ends_the_fence(self):
        t = self.history()
        with mock.patch.object(rollback, "hold_locks", side_effect=rollback.RollbackError("a process did not stop")), \
                mock.patch.object(rollback, "_pause", side_effect=[None, RuntimeError("pause boom")]):
            with self.assertRaisesRegex(rollback.RollbackError, "did not stop"):
                self.rollback_to(t)
        self.assertIsNone(store.fence_read(self.db))                  # the fence ended although the pause failed
        self.assertEqual(self.titles(self.db), ["early-1", "early-2", "late-1"])
        self.assertEqual(self.fail_mock.call_count, 1)                # and the failure is alerted, with the pause's
        self.assertIn("pause boom", self.fail_mock.call_args[0][2])

    def test_a_failure_in_the_swap_keeps_the_fence(self):
        t = self.history()
        with mock.patch.object(rollback, "_restored", side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                self.rollback_to(t)
        fence = store.fence_read(self.db)
        self.assertEqual(fence["phase"], "swapping")                 # nothing may write to a half-swapped state
        self.assertEqual(self.fail_mock.call_count, 1)
        self.assertIn("STAYS", self.fail_mock.call_args[0][2])
        with self.assertRaises(rollback.RollbackError):
            rollback.maintenance_end(self.db)
        rollback.maintenance_end(self.db, force=True)
        self.assertTrue([n for n in os.listdir(self.tmp) if ".before-" in n and n.startswith("afclaude.db")])


if __name__ == "__main__":
    unittest.main()
