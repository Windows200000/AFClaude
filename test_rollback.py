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
from datetime import datetime, timezone
from unittest import mock

import actions
import backup
import rollback
import runner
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
        with mock.patch.object(rollback, "beside_runner", return_value=True):
            with self.assertRaisesRegex(rollback.RollbackError, "one-off container"):
                rollback.rollback(at, self.db)
        with self.assertRaisesRegex(rollback.RollbackError, "no WAL archive covers"):
            rollback.rollback(at, self.db)
        self.assertIsNone(store.fence_read(self.db))
        self.assertEqual(os.listdir(self.tmp).count("afclaude.db"), 1)

    def test_beside_runner_reads_the_main_process(self):
        with mock.patch.object(store, "in_container", return_value=True), mock.patch("os.getpid", return_value=77), \
                mock.patch("builtins.open", mock.mock_open(read_data=b"python3\0runner.py\0serve\0")):
            self.assertTrue(rollback.beside_runner())
        with mock.patch.object(store, "in_container", return_value=True), mock.patch("os.getpid", return_value=77), \
                mock.patch("builtins.open", mock.mock_open(read_data=b"python3\0backup.py\0rollback\0")):
            self.assertFalse(rollback.beside_runner())
        with mock.patch.object(store, "in_container", return_value=False):
            self.assertFalse(rollback.beside_runner())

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
        wal = {"files": 1, "bytes": 3, "oldest_restorable": "a", "newest": "b"}
        h = {"sha256": "0" * 64, "size": 3, "mtime": 1}
        backup._check_manifest(dict(m, files=dict(m["files"], **{"wal-archive/ltx/0/1.ltx": h}), wal_archive=wal))
        for bad in (dict(m, wal_archive=wal),                                                   # no members for it
                    dict(m, files=dict(m["files"], **{"wal-archive/ltx/0/1.ltx": h})),          # members, no entry
                    dict(m, files=dict(m["files"], **{"wal-archive/../x": h}), wal_archive=wal),
                    dict(m, files=dict(m["files"], **{"elsewhere/x": h}), wal_archive=wal),
                    dict(m, files=dict(m["files"], **{"wal-archive/.hidden": h}), wal_archive=wal)):
            with self.assertRaises(backup.BackupError):
                backup._check_manifest(bad)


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

    # ---- the rollback

    def rollback_to(self, t, **kw):
        self.stop()                                             # the runner's exit takes its Litestream with it
        self.conn.close()
        return rollback.rollback(t, self.db, wait=1, **kw)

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
        kept, _lo, _hi = rollback.pick_lineage(self.tmp, t)
        self.assertEqual(os.path.basename(kept), res["kept_archive"])
        self.assertEqual(rollback.pick_lineage(self.tmp, wal_archive.window(self.archive)[1])[0], self.archive)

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
