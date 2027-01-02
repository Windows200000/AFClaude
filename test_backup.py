#!/usr/bin/env python3
"""Offline tests for the DB backup bundle and its restore (backup.py, phase 5c step B1 of
docs/phase5c_plan.md; temp DBs only): the round trip, the restored install's identity and pause
(D-173), create never writing its source, and every refusal (no install_id, a database at the
target, a damaged or tampered bundle, a newer schema), with nothing partial left behind.
Step B3 (D-287): the scheduled, write-once backups: the protected floor under every backup_keep, the
two grants (record creates, prune deletes, each refusing the other and every other actor), the table's
own triggers, a failed run pausing automation and keeping every older bundle, a full disk."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import errno
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import actions
import backup
import failstop
import store


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afclaude-backup-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = os.path.join(self.tmp, "src", "afclaude.db")
        os.makedirs(os.path.dirname(self.src))
        self.out = os.path.join(self.tmp, "out")
        conn = store.connect(self.src, create=True)
        try:
            for i in range(30):
                actions.perform(conn, "task.add", {"title": f"t{i}", "project": "P"}, actor="cli", via="cli")
            actions.perform(conn, "setting.set", {"key": "stall_verify_minutes", "value": 20}, actor="cli", via="cli")
            conn.commit()
        finally:
            conn.close()

    def do(self, db, name, **params):
        conn = store.connect(db)
        try:
            return actions.perform(conn, name, params, actor="cli", via="cli")
        finally:
            conn.close()

    def counts(self, db):
        conn = sqlite3.connect(db)
        try:
            return backup.row_counts(conn)
        finally:
            conn.close()

    def meta(self, db, key):
        conn = sqlite3.connect(db)
        try:
            return store.get_meta(conn, key)
        finally:
            conn.close()

    def leftovers(self, d):
        return [n for n in os.listdir(d) if n.endswith(".partial") or n.startswith(".")] if os.path.isdir(d) else []

    def rebuild(self, bundle, mutate_manifest=None, db_bytes=None, extra=None, drop_db=False, name_db=None):
        """A copy of `bundle` with a changed manifest / database / member list. -> its path."""
        with tarfile.open(bundle, "r:gz") as tar:
            m = json.loads(tar.extractfile(backup.MANIFEST).read())
            db = tar.extractfile(backup.DB_MEMBER).read()
        if mutate_manifest:
            mutate_manifest(m)
        if db_bytes is not None:
            db = db_bytes(db)
        path = os.path.join(self.tmp, f"forged-{len(os.listdir(self.tmp))}.tar.gz")
        with tarfile.open(path, "w:gz") as tar:
            items = [(backup.MANIFEST, json.dumps(m).encode())]
            if not drop_db:
                items.append((name_db or backup.DB_MEMBER, db))
            items += extra or []
            for name, data in items:
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tar.addfile(ti, io.BytesIO(data))
        return path

    def refused(self, bundle, msg):
        into = os.path.join(self.tmp, f"into-{len(os.listdir(self.tmp))}")
        with self.assertRaisesRegex(backup.BackupError, msg):
            backup.restore(bundle, into)
        self.assertEqual(os.listdir(into), [])                  # no database, no work dir
        with self.assertRaisesRegex(backup.BackupError, msg):
            backup.verify(bundle)


class RoundTrip(Base):
    def test_create_verify_restore(self):
        before = sha(self.src)
        res = backup.create(self.out, self.src)
        self.assertEqual(sha(self.src), before)                     # create never writes its source
        path, m = res["path"], res["manifest"]
        self.assertTrue(os.path.basename(path).startswith(f"afclaude-backup-{m['install_id'][:8]}-"))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(self.leftovers(self.out), [])
        self.assertEqual(m["row_counts"], self.counts(self.src))
        self.assertEqual(m["row_counts"]["tasks"], 30)
        self.assertEqual((m["install_id"], m["install_epoch"], m["schema_version"], m["kind"]),
                         (self.meta(self.src, "install_id"), 0, store.SCHEMA_VERSION, "backup"))
        self.assertEqual(backup.verify(path), m)
        with tarfile.open(path, "r:gz") as tar:
            self.assertEqual(sorted(tar.getnames()), sorted(backup.MEMBERS))
            self.assertTrue(all(ti.uname == "" and ti.uid == 0 for ti in tar.getmembers()))

        into = os.path.join(self.tmp, "new-data")
        r = backup.restore(path, into)
        db = os.path.join(into, "afclaude.db")
        self.assertEqual(r["db"], db)
        self.assertEqual(sorted(os.listdir(into)), ["afclaude.db"])     # no WAL, no work dir left
        self.assertEqual((r["install_epoch"], r["paused"]), (1, True))
        self.assertIn("restored from a backup of " + m["created_at"], r["reason"])
        conn = store.connect(db)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 30)
            self.assertEqual(actions.get_setting(conn, "stall_verify_minutes"), 20)
            self.assertTrue(actions.get_setting(conn, "automation_paused"))
            self.assertEqual(store.get_meta(conn, "install_id"), m["install_id"])
            self.assertEqual(store.get_meta(conn, "install_epoch"), "1")
            src = json.loads(store.get_meta(conn, "restored_from"))
            self.assertEqual((src["created_at"], src["bundle_sha256"], src["install_epoch"]),
                             (m["created_at"], res["sha256"], 0))
            audit = [a for a in store.audit_log(conn, limit=10) if a["action"] == "install.restored"]
            self.assertEqual(audit[0]["after"]["install_epoch"], 1)
        finally:
            conn.close()
        restored = self.counts(db)                                   # the rows are the same except
        for t in ("settings", "audit_log", "meta", "runner_jobs", "runner_state"):   # what the restore itself wrote (the settled runner state too)
            restored.pop(t)
            m["row_counts"].pop(t)
        self.assertEqual(restored, m["row_counts"])

    def test_a_restored_install_bundles_again_with_its_new_epoch(self):
        into = os.path.join(self.tmp, "a")
        backup.restore(backup.create(self.out, self.src)["path"], into)
        m2 = backup.create(os.path.join(self.tmp, "out2"), os.path.join(into, "afclaude.db"))["manifest"]
        self.assertEqual(m2["install_epoch"], 1)
        r = backup.restore(backup.create(self.out, os.path.join(into, "afclaude.db"))["path"],
                           os.path.join(self.tmp, "b"))
        self.assertEqual(r["install_epoch"], 2)

    def test_restore_starts_paused_off(self):
        self.do(self.src, "setting.set", key="restore_starts_paused", value=False)
        r = backup.restore(backup.create(self.out, self.src)["path"], os.path.join(self.tmp, "n"))
        self.assertEqual((r["paused"], r["reason"]), (False, None))

    def test_a_pause_from_backup_time_is_kept_in_the_reason(self):
        self.do(self.src, "automation.set", paused=True, reason="sampler failed")
        r = backup.restore(backup.create(self.out, self.src)["path"], os.path.join(self.tmp, "n"))
        self.assertTrue(r["paused"])
        self.assertIn("paused at backup time: sampler failed", r["reason"])

    def test_an_older_schema_is_migrated_forward(self):
        path = backup.create(self.out, self.src)["path"]
        calls = []
        orig = store.migrate
        store.migrate = lambda p=None: calls.append(p) or orig(p)
        try:
            backup.restore(path, os.path.join(self.tmp, "n"))
        finally:
            store.migrate = orig
        self.assertEqual(len(calls), 1)

    def test_cli(self):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(backup.main(["create", "--out", self.out, "--db", self.src]), 0)
        path = json.loads(out.getvalue())["path"]
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(backup.main(["verify", path]), 0)
            self.assertEqual(backup.main(["restore", path, "--into", os.path.join(self.tmp, "n")]), 0)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(backup.main(["restore", path, "--into", os.path.join(self.tmp, "n")]), 1)
        self.assertIn("already holds a database", err.getvalue())


class LiveWritersGoOn(Base):
    """1.1.2027 04:40: the daily backup forced its copies (hundreds of MB) to the disk as a whole, and every commit on
    the live database waited behind them: no file it writes may go out in more than WRITE_STEP at a time."""
    STEP = 64 * 1024

    def fill(self, rows, drop=0):
        conn = sqlite3.connect(self.src)
        try:
            conn.execute("CREATE TABLE ballast(id INTEGER PRIMARY KEY, v BLOB)")
            conn.executemany("INSERT INTO ballast(v) VALUES (?)", [(os.urandom(4000),) for _ in range(rows)])
            conn.execute("DELETE FROM ballast WHERE id <= ?", (drop,))
            conn.commit()
        finally:
            conn.close()

    def test_every_copy_is_written_in_steps(self):
        self.fill(600)
        calls = []
        real = backup._step
        with mock.patch.object(backup, "WRITE_STEP", self.STEP), \
                mock.patch.object(backup, "_step", lambda write: (calls.append(1), real(write))):
            backup.snapshot(self.src, os.path.join(self.tmp, "copy.db"))
            size = os.path.getsize(os.path.join(self.tmp, "copy.db"))
            self.assertEqual(len(calls), -(-size // self.STEP))
            calls.clear()
            bundle = backup.create(self.out, self.src)["path"]
            self.assertGreaterEqual(len(calls), 2 * size // (self.STEP + backup.CHUNK) + os.path.getsize(bundle) // (2 * self.STEP))

    def test_sqlite_does_not_force_the_copy_out_itself(self):
        said = []
        real = sqlite3.connect

        def connect(path, *a, **kw):
            conn = real(path, *a, **kw)
            if str(path).endswith("copy.db"):
                conn.set_trace_callback(said.append)
            return conn
        with mock.patch.object(backup.sqlite3, "connect", connect):
            backup.snapshot(self.src, os.path.join(self.tmp, "copy.db"))
        self.assertEqual(said[0], "PRAGMA synchronous=OFF")
        self.assertNotIn("VACUUM", said)                                # nothing free: not written twice more

    def test_a_copy_with_many_free_pages_is_vacuumed(self):
        self.fill(600, drop=500)
        dst = os.path.join(self.tmp, "copy.db")
        backup.snapshot(self.src, dst)
        self.assertLess(os.path.getsize(dst), os.path.getsize(self.src) / 2)
        conn = sqlite3.connect(dst)
        try:
            self.assertEqual(conn.execute("PRAGMA freelist_count").fetchone()[0], 0)
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ballast").fetchone()[0], 100)
        finally:
            conn.close()

    def test_a_rest_follows_each_step(self):
        slept = []
        with mock.patch.object(backup.time, "sleep", slept.append), \
                mock.patch.object(backup.time, "monotonic", iter([10.0, 10.5]).__next__):
            backup._step(lambda: None)
        self.assertEqual(slept, [0.5 * backup.WRITE_REST])


class Refusals(Base):
    def setUp(self):
        super().setUp()
        self.bundle = backup.create(self.out, self.src)["path"]

    def test_no_install_id(self):
        conn = sqlite3.connect(self.src)
        conn.execute("DELETE FROM meta WHERE key='install_id'")
        conn.commit()
        conn.close()
        with self.assertRaisesRegex(backup.BackupError, "backup.py stamp"):
            backup.create(os.path.join(self.tmp, "o2"), self.src)
        self.assertEqual(self.leftovers(os.path.join(self.tmp, "o2")), [])
        r = backup.stamp(self.src)
        self.assertEqual(self.meta(self.src, "install_id"), r["install_id"])
        with self.assertRaisesRegex(ValueError, "already has install_id"):
            backup.stamp(self.src)
        self.assertTrue(backup.create(os.path.join(self.tmp, "o2"), self.src)["path"])

    def test_missing_source(self):
        with self.assertRaisesRegex(backup.BackupError, "no database"):
            backup.create(self.out, os.path.join(self.tmp, "nope.db"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "nope.db")))

    def test_target_holds_a_database(self):
        into = os.path.join(self.tmp, "full")
        os.makedirs(into)
        for name in ("afclaude.db", "afclaude.db-wal"):
            p = os.path.join(into, name)
            open(p, "w").close()
            with self.assertRaisesRegex(backup.BackupError, "already holds a database"):
                backup.restore(self.bundle, into)
            self.assertEqual(os.path.getsize(p), 0)
            os.remove(p)

    def test_tampered_database(self):
        def flip(db):
            b = bytearray(db)
            b[len(b) // 2] ^= 0xFF
            return bytes(b)
        self.refused(self.rebuild(self.bundle, db_bytes=flip), "does not match its manifest")

    def test_consistently_forged_database_fails_the_row_counts(self):
        def drop_rows(db):
            d = tempfile.mkdtemp(dir=self.tmp)
            p = os.path.join(d, "x.db")
            with open(p, "wb") as fh:
                fh.write(db)
            c = sqlite3.connect(p)
            c.execute("DROP TRIGGER task_events_no_delete")
            c.execute("DELETE FROM task_events")
            c.commit()
            c.close()
            with open(p, "rb") as fh:
                return fh.read()
        forged = self.rebuild(self.bundle, db_bytes=drop_rows)
        with tarfile.open(forged, "r:gz") as tar:
            data = tar.extractfile(backup.DB_MEMBER).read()

        def fix(m):
            m["files"][backup.DB_MEMBER] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        self.refused(self.rebuild(forged, mutate_manifest=fix), "row counts differ")

    def test_member_list(self):
        self.refused(self.rebuild(self.bundle, extra=[("../evil", b"x")]), "exactly the files")
        self.refused(self.rebuild(self.bundle, drop_db=True), "exactly the files")
        self.refused(self.rebuild(self.bundle, drop_db=True, extra=[("db/../db/afclaude.db", b"x")]),
                     "exactly the files")

    def test_manifest(self):
        for mutate, msg in ((lambda m: m.update(format="zip"), "not an afclaude-backup"),
                            (lambda m: m.update(format_version=9), "format 1 or 2 or 3"),
                            (lambda m: m.pop("kind"), "exactly the keys"),
                            (lambda m: m.update(extra=1), "exactly the keys"),
                            (lambda m: m.update(kind="other"), "not supported"),
                            (lambda m: m.update(format_version=1, kind="move"), "not supported"),
                            (lambda m: m.update(install_epoch=-1), "non-negative"),
                            (lambda m: m.update(master_key="k"), "both present or both absent"),
                            (lambda m: m.update(install_id="other"), "do not match the manifest")):
            with self.subTest(msg=msg):
                self.refused(self.rebuild(self.bundle, mutate_manifest=mutate), msg)

    def test_not_a_bundle(self):
        p = os.path.join(self.tmp, "junk.tar.gz")
        with open(p, "wb") as fh:
            fh.write(b"not a tar")
        self.refused(p, "can't be read")
        with open(self.bundle, "rb") as fh:
            data = fh.read()
        with open(p, "wb") as fh:
            fh.write(data[: len(data) // 2])
        self.refused(p, "can't be read")

    def test_newer_schema(self):
        conn = sqlite3.connect(self.src)
        conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(store.SCHEMA_VERSION + 1),))
        conn.commit()
        conn.close()
        newer = backup.create(os.path.join(self.tmp, "o3"), self.src)["path"]    # reading is fine
        into = os.path.join(self.tmp, "n")
        with self.assertRaisesRegex(backup.BackupError, "newer than this code"):
            backup.restore(newer, into)
        self.assertEqual(os.listdir(into), [])

    def test_bundle_never_overwritten(self):
        orig = store.now_iso
        store.now_iso = lambda: "2026-10-22T03:12:00.000Z"
        try:
            backup.create(os.path.join(self.tmp, "o4"), self.src)
            with self.assertRaisesRegex(backup.BackupError, "already exists"):
                backup.create(os.path.join(self.tmp, "o4"), self.src)
        finally:
            store.now_iso = orig

    def test_a_failed_verify_leaves_no_partial(self):
        orig = backup.verify
        backup.verify = lambda b, *_: (_ for _ in ()).throw(backup.BackupError("boom"))
        try:
            with self.assertRaisesRegex(backup.BackupError, "boom"):
                backup.create(os.path.join(self.tmp, "o5"), self.src)
        finally:
            backup.verify = orig
        self.assertEqual(os.listdir(os.path.join(self.tmp, "o5")), [])


class Actions(Base):
    def test_restored_checks_its_source(self):
        good = {"install_id": self.meta(self.src, "install_id"), "install_epoch": 0, "created_at": "t",
                "app_version": None, "schema_version": 4, "bundle_sha256": "x", "kind": "backup"}
        for bad, msg in ((dict(good, extra=1), "exactly"), (dict(good, install_epoch="1"), "non-negative"),
                         (dict(good, install_id="other"), "is not the bundle's"), ("x", "exactly")):
            with self.subTest(msg=msg), self.assertRaisesRegex(ValueError, msg):
                self.do(self.src, "install.restored", source=bad)
        self.assertIsNone(self.meta(self.src, "install_epoch"))

    def test_autonomous_mcp_sessions_cannot_restore_or_stamp(self):
        conn = store.connect(self.src)
        try:
            for name, params in (("install.stamp", {}), ("install.restored", {"source": {}})):
                with self.assertRaises(actions.Forbidden):
                    actions.perform(conn, name, params, actor="mcp:x", via="mcp", autonomous=True)
        finally:
            conn.close()


class Scheduled(Base):
    """Phase 5c B3: the daily job's write-once bundles. The live database is a temp one (store.DB_PATH)."""
    OWNER = "owner"

    def setUp(self):
        super().setUp()
        p = mock.patch.object(store, "DB_PATH", self.src)
        p.start()
        self.addCleanup(p.stop)
        self.notes = []
        n = mock.patch.object(failstop, "_notify", lambda subject, body: self.notes.append(subject))
        n.start()
        self.addCleanup(n.stop)
        self.dir = backup.backup_dir()
        self.t0 = datetime(2026, 11, 18, 3, 40, tzinfo=timezone.utc)      # a Wednesday

    def conn(self):
        return store.connect(self.src)

    def rows(self):
        c = self.conn()
        try:
            return store.backup_rows(c)
        finally:
            c.close()

    def files(self):
        return sorted(n for n in os.listdir(self.dir) if n != backup.LOCK_NAME) if os.path.isdir(self.dir) else []

    def perform(self, name, actor, **params):
        c = self.conn()
        try:
            return actions.perform(c, name, params, actor=actor, via="runner")
        finally:
            c.close()

    def fake(self, tier, n):
        """A recorded bundle that is only a small file (the table and the prune don't read it). n: its
        number, i.e. its time."""
        os.makedirs(self.dir, exist_ok=True)
        name = f"afclaude-backup-0123abcd-20261022T{n:09d}Z.tar.gz"
        with open(os.path.join(self.dir, name), "wb") as fh:
            fh.write(b"x" * 10)
        m = {"install_id": "0123abcd" * 4, "install_epoch": 0, "schema_version": store.SCHEMA_VERSION,
             "created_at": "2026-10-22T03:12:00.123Z"}
        self.perform("backup.record", actions.BACKUP_RECORD_ACTOR, file=name, tier=tier, manifest=m,
                     sha256="a" * 64, size=10, directory=self.dir)
        return name

    def test_a_run_makes_a_verified_read_only_recorded_bundle(self):
        res = backup.run_scheduled(now=self.t0)
        self.assertEqual((res["tier"], res["deleted"]), ("weekly", []))     # the first run of a week is the weekly
        path = os.path.join(self.dir, res["file"])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o400)
        self.assertEqual(os.stat(self.dir).st_mode & 0o777, 0o700)
        self.assertEqual(set(self.files()), {res["file"]})   # no .partial, no work directory
        self.assertEqual(backup.verify(path)["install_id"], self.meta(self.src, "install_id"))
        (row,) = self.rows()
        self.assertEqual((row["file"], row["tier"], row["size"], row["sha256"], row["protected"]),
                         (res["file"], "weekly", os.path.getsize(path), sha(path), True))
        self.assertTrue(row["verified_at"])
        audit = [a for a in store.audit_log(self.conn(), target_type="backup")]
        self.assertEqual([(a["action"], a["actor"]) for a in audit], [("backup.record", "runner:backup")])

    def test_tier_is_the_first_run_since_the_weekly_day(self):
        def tier(day, hour=3):
            c = self.conn()
            try:
                return backup.tier_for(c, datetime(2026, 11, day, hour, 40, tzinfo=timezone.utc))
            finally:
                c.close()
        self.assertEqual(tier(18), "weekly")                                  # nothing recorded yet
        self.fake("weekly", 1)                                               # created_at 22.10.: an old one
        self.assertEqual(tier(18), "weekly")                                 # none since this week's Sunday
        # create() stamps the bundle with store.now_iso(), not run_scheduled's `now`: on the real clock the
        # recorded weekly would be newer than every date below and the test would depend on today's date
        with mock.patch.object(store, "now_iso", return_value="2026-11-18T03:40:00.000Z"):
            res = backup.run_scheduled(now=self.t0)                          # Wednesday 18.11.: the weekly
        self.assertEqual(res["tier"], "weekly")
        self.assertEqual((tier(18, 23), tier(21)), ("daily", "daily"))       # the rest of that week
        self.assertEqual(tier(22), "weekly")                                 # Sunday 22.11.: a new week
        testenv.set_setting("backup_weekly_day", "wed", db=self.src)
        self.assertEqual(tier(18, 23), "daily")                              # this Wednesday already has one
        self.assertEqual(tier(25), "weekly")

    def new_install(self):
        """A fresh live database and an empty backup directory for one subtest."""
        d = tempfile.mkdtemp(prefix="afclaude-backup-live-")
        self.addCleanup(shutil.rmtree, d, True)
        self.src = os.path.join(d, "afclaude.db")
        store.connect(self.src, create=True).close()
        p = mock.patch.object(store, "DB_PATH", self.src)
        p.start()
        self.addCleanup(p.stop)
        self.dir = backup.backup_dir()

    def test_the_floor_survives_every_backup_keep(self):
        """The latest daily-or-weekly and the 2 latest weekly bundles are never pruned, whatever backup_keep
        says, 0 included; the rest goes by count; rows and files agree afterwards."""
        tiers = ["weekly", "daily", "daily", "weekly", "daily", "manual", "weekly", "daily", "daily", "manual"]
        for keep in (0, 1, 2, 3, 5, 14, 100):
            with self.subTest(keep=keep):
                self.new_install()
                names = [self.fake(t, i + 1) for i, t in enumerate(tiers)]
                floor = {names[8], names[6], names[3]}          # the newest daily; the 2 newest weeklies
                res = backup.prune(keep=keep, actor=actions.BACKUP_PRUNE_ACTOR, via="runner")
                want = floor | set(names[max(0, len(names) - keep):] if keep else [])
                self.assertEqual({r["file"] for r in self.rows()}, want)
                self.assertEqual(set(self.files()), want)
                self.assertEqual(set(res["deleted"]), set(names) - want)
                self.assertEqual({r["file"] for r in self.rows() if r["protected"]}, floor)

    def test_the_grants_are_split_and_the_table_is_write_once(self):
        a = self.fake("daily", 1)
        b = self.fake("daily", 2)
        for actor in ("task-manager:abc", "agent:abc", "mcp:x", "runner:other", "runner", "user:7"):
            with self.subTest(actor=actor):
                for name, params in (("backup.prune", {"keep": 0}),
                                     ("backup.record", {"file": a, "tier": "daily", "manifest": {},
                                                        "sha256": "a" * 64, "size": 10, "directory": self.dir})):
                    with self.assertRaises(actions.Forbidden):
                        self.perform(name, actor, **params)
        with self.assertRaisesRegex(actions.Forbidden, "write-once"):        # the record actor can't prune
            self.perform("backup.prune", actions.BACKUP_RECORD_ACTOR, keep=0)
        with self.assertRaisesRegex(actions.Forbidden, "write-once"):        # nor can the prune actor record
            self.perform("backup.record", actions.BACKUP_PRUNE_ACTOR, file=a, tier="daily", manifest={},
                         sha256="a" * 64, size=10, directory=self.dir)
        self.assertEqual(set(self.files()), {a, b})
        # at the table: no connection updates a row, none deletes one outside the prune; the floor even with
        # the prune gate open
        c = self.conn()
        try:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "write-once"):
                c.execute("UPDATE backups SET tier='manual'")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "only through"):
                c.execute("DELETE FROM backups WHERE file=?", (a,))
            c.rollback()
            c.execute("UPDATE backups_prune_gate SET allowed=1")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "protected"):
                c.execute("DELETE FROM backups WHERE file=?", (b,))         # the latest daily
            c.rollback()
        finally:
            c.close()
        with self.assertRaises(actions.Conflict):                            # a name is never recorded twice
            self.perform("backup.record", actions.BACKUP_RECORD_ACTOR, file=b, tier="daily",
                         manifest={"install_id": "x", "install_epoch": 0, "schema_version": 1, "created_at": "t"},
                         sha256="a" * 64, size=10, directory=self.dir)

    def test_record_checks_what_it_records(self):
        ok = dict(file="afclaude-backup-0123abcd-20261022T031200123Z.tar.gz", tier="daily",
                  manifest={"install_id": "x", "install_epoch": 0, "schema_version": 1, "created_at": "t"},
                  sha256="a" * 64, size=10, directory=self.dir)
        os.makedirs(self.dir)
        for bad, msg in ((dict(ok, file="../x.tar.gz"), "bundle name"), (dict(ok, tier="hourly"), "tier"),
                         (dict(ok, manifest={}), "manifest"), (dict(ok, sha256="z"), "sha256"),
                         (dict(ok, size=0), "size"), (dict(ok), "is not a file")):
            with self.subTest(msg=msg), self.assertRaisesRegex(ValueError, msg):
                self.perform("backup.record", actions.BACKUP_RECORD_ACTOR, **bad)
        self.assertEqual(self.rows(), [])

    def test_a_scheduled_run_prunes_after_the_new_bundle_is_recorded(self):
        testenv.set_setting("backup_keep", 1, db=self.src)
        old = [self.fake("daily", i) for i in (1, 2, 3)]
        res = backup.run_scheduled(now=self.t0)
        self.assertEqual(set(res["deleted"]), set(old))                     # keep 1 = the new one; old ones go
        self.assertEqual({r["file"] for r in self.rows()}, {res["file"]})
        prunes = [a for a in store.audit_log(self.conn(), target_type="backup") if a["action"] == "backup.prune"]
        self.assertEqual([a["actor"] for a in prunes], ["runner:backup_prune"])

    def test_a_manual_run_is_tier_manual_recorded_as_the_caller_and_prunes_nothing(self):
        testenv.set_setting("backup_keep", 0, db=self.src)
        old = [self.fake("daily", 1), self.fake("daily", 2)]
        res = backup.run_scheduled(manual=True)
        self.assertEqual((res["tier"], res["deleted"]), ("manual", []))
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(set(self.files()) - {res["file"]}, set(old))

    def paused(self):
        c = self.conn()
        try:
            return actions.get_setting(c, "automation_paused"), actions.get_setting(c, "automation_paused_reason")
        finally:
            c.close()

    def problems(self):
        return backup.problems()

    def test_a_failed_verify_alerts_sets_the_banner_state_and_keeps_every_older_bundle(self):
        testenv.set_setting("backup_keep", 0, db=self.src)                  # retention would take all but the floor
        first = [self.fake("weekly", 1), self.fake("daily", 2), self.fake("daily", 3), self.fake("daily", 4)]
        before = (self.files(), [r["id"] for r in self.rows()])
        real = backup.verify
        for stage, patched in (("the partial", lambda b, *_: real(b) if not b.endswith(".partial") else self.boom()),
                               ("the finished file", lambda b, *_: self.boom() if b.endswith(".tar.gz") else real(b))):
            with self.subTest(stage=stage):
                with mock.patch.object(backup, "verify", patched):
                    with self.assertRaisesRegex(backup.BackupError, "boom"):
                        backup.daily_job()
                self.assertEqual((self.files(), [r["id"] for r in self.rows()]), before)   # nothing pruned, no new
                self.assertFalse(self.paused()[0])                      # D-350: a failed backup never pauses
        self.assertEqual(set(self.files()), set(first))
        self.assertEqual(len([n for n in self.notes if backup.FAIL_SUBJECT in n]), 2)           # one alert per failed run
        (p,) = self.problems()
        self.assertEqual((p["source"], p["kind"], p["cause"], p["failures"]), ("backup", "scheduled", "other", 2))
        self.assertIn("BackupError: boom", p["detail"])

    def boom(self):
        raise backup.BackupError("boom")

    def test_d350_a_failed_scheduled_backup_never_pauses_and_a_good_one_clears_the_banner(self):
        """D-350: alert + state, automation goes on; the state's `since` holds over repeated failures and the next
        successful run deletes it (nothing to dismiss); the failure that came first stays in the audit log."""
        with mock.patch.object(backup, "run_scheduled", side_effect=backup.DiskSpaceError("not enough free space")):
            for _ in range(2):
                with self.assertRaises(backup.DiskSpaceError):
                    backup.daily_job()
        self.assertFalse(self.paused()[0])
        (p,) = self.problems()
        self.assertEqual((p["cause"], p["failures"], p["subject"]), ("disk", 2, backup.FAIL_SUBJECT))
        self.assertIsNone(p["last_ok"])
        self.assertEqual(len([n for n in self.notes if backup.FAIL_SUBJECT in n]), 2)
        self.assertEqual(self.notes.count(backup.FAIL_SUBJECT), 2)           # the push is not prefixed "STOPPED"
        with mock.patch("sys.stdout", io.StringIO()):
            backup.daily_job()
        self.assertEqual(self.problems(), [])
        with mock.patch("sys.stdout", io.StringIO()):
            backup.daily_job()                                              # a good day with nothing to clear
        c = self.conn()
        try:
            n = {r[0]: r[1] for r in c.execute("SELECT action, COUNT(*) FROM audit_log WHERE action LIKE "
                                               "'backup.problem%' GROUP BY action")}
        finally:
            c.close()
        self.assertEqual(n, {"backup.problem_set": 2, "backup.problem_clear": 1})

    def test_d350_the_problem_knows_the_newest_good_bundle(self):
        with mock.patch("sys.stdout", io.StringIO()):
            res = backup.daily_job()
        good = self.rows()[0]["created_at"]
        with mock.patch.object(backup, "run_scheduled", side_effect=backup.BackupError("boom")):
            with self.assertRaises(backup.BackupError):
                backup.daily_job()
        (p,) = self.problems()
        self.assertEqual(p["last_ok"], good)
        self.assertIn("backup", res)

    def test_d350_a_full_disk_error_of_any_kind_is_the_disk_cause(self):
        for e in (OSError(errno.ENOSPC, "No space left on device"), sqlite3.OperationalError("database or disk is full"),
                  backup.DiskSpaceError("x")):
            self.assertEqual(backup.problem_cause(e), "disk")
        for e in (backup.BackupError("x"), OSError(errno.EACCES, "denied"), RuntimeError("disk")):
            self.assertEqual(backup.problem_cause(e), "other")

    def test_d350_a_manual_run_a_prune_and_a_bundle_of_ours_report_from_the_cli(self):
        err = io.StringIO()
        with mock.patch("sys.stderr", err), mock.patch.object(backup, "run_scheduled",
                                                              side_effect=backup.BackupError("boom")):
            self.assertEqual(backup.main(["run", "--manual"]), 1)
        (p,) = self.problems()
        self.assertEqual((p["kind"], p["subject"]), ("manual", backup.HAND_FAIL_SUBJECT))
        self.assertFalse(self.paused()[0])
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(backup.main(["run", "--manual"]), 0)           # a good manual run clears it too
        self.assertEqual(self.problems(), [])
        with mock.patch("sys.stderr", io.StringIO()), mock.patch.object(backup, "prune",
                                                                        side_effect=backup.BackupError("left")):
            self.assertEqual(backup.main(["prune"]), 1)
        self.assertEqual([p["kind"] for p in self.problems()], ["prune"])
        with mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(backup.main(["prune", "--keep", "-1"]), 1)     # a bad argument is no backup failure
        self.assertEqual(len(self.problems()), 1)
        os.makedirs(self.dir, exist_ok=True)
        bad = os.path.join(self.dir, "afclaude-backup-0123abcd-20261022T000000008Z.tar.gz")
        with open(bad, "wb") as fh:
            fh.write(b"not a bundle")
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(backup.main(["verify", bad]), 1)
        self.assertEqual({p["kind"] for p in self.problems()}, {"verify"})  # same source: one row, the latest kind
        self.assertEqual(self.problems()[0]["failures"], 2)
        elsewhere = os.path.join(self.tmp, "elsewhere.tar.gz")
        with open(elsewhere, "wb") as fh:
            fh.write(b"not a bundle")
        before = self.problems()
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(backup.main(["verify", elsewhere]), 1)         # not in our directory: not "the backup"
        self.assertEqual(self.problems(), before)

    def test_d350_a_state_that_cannot_be_written_is_alerted_and_the_failure_still_raised(self):
        with mock.patch.object(backup, "set_problem", side_effect=RuntimeError("db gone")), \
                mock.patch.object(backup, "run_scheduled", side_effect=backup.BackupError("boom")):
            with self.assertRaisesRegex(backup.BackupError, "boom"):
                backup.daily_job()
        self.assertEqual(sorted(self.notes), sorted([backup.NO_STATE_SUBJECT, backup.FAIL_SUBJECT]))
        self.assertFalse(self.paused()[0])

    def test_d350_the_state_is_written_by_runners_and_the_host_only_and_per_source(self):
        a = {"kind": "wal", "cause": "other", "subject": "the WAL archive is behind", "detail": "x"}
        self.perform("backup.problem_set", "runner:wal_archive", source="wal_archive", **a)     # B4's hook
        with mock.patch("sys.stdout", io.StringIO()):
            backup.daily_job()                                              # a good bundle: only source `backup`
        self.assertEqual([p["source"] for p in self.problems()], ["wal_archive"])
        self.assertTrue(backup.clear_problem("wal_archive", actor="runner:wal_archive", via="runner"))
        self.assertFalse(backup.clear_problem("wal_archive", actor="runner:wal_archive", via="runner"))
        for actor in ("user:1", "agent:s1", "machine:1", "task-manager:s1"):
            with self.subTest(actor=actor), self.assertRaises(actions.Forbidden):
                self.perform("backup.problem_set", actor, source="backup", **a)
        with self.assertRaises(ValueError):
            self.perform("backup.problem_set", "runner:backup", source="Bad Source", **a)
        with self.assertRaises(ValueError):
            self.perform("backup.problem_set", "runner:backup", source="backup", **{**a, "cause": "meh"})

    def test_no_install_id_fails_loud(self):
        """The deploy order: a database without install_id makes the job fail and alert (banner state, no pause);
        the fix is `backup.py stamp` (the plan's deploy step), after which the next run works and clears the banner."""
        c = sqlite3.connect(self.src)
        c.execute("DELETE FROM meta WHERE key='install_id'")
        c.commit()
        c.close()
        with self.assertRaisesRegex(backup.BackupError, "backup.py stamp"):
            backup.daily_job()
        self.assertEqual((self.files(), self.rows()), ([], []))
        self.assertFalse(self.paused()[0])
        self.assertEqual(len(self.problems()), 1)
        backup.stamp(self.src)
        self.assertIn("(weekly,", backup.daily_job())
        self.assertEqual(self.problems(), [])                                # the next success clears it

    def test_a_full_disk_leaves_no_partial_and_no_row(self):
        real = tarfile.TarFile.addfile

        def full(tar, ti, fileobj=None):
            real(tar, ti, fileobj)
            raise OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(tarfile.TarFile, "addfile", full):
            with self.assertRaisesRegex(OSError, "No space"):
                backup.daily_job()
        self.assertEqual((self.files(), self.rows()), ([], []))
        self.assertFalse(self.paused()[0])
        self.assertEqual([p["cause"] for p in self.problems()], ["disk"])

    def test_too_little_free_space_is_refused_before_anything_is_written(self):
        gone = shutil._ntuple_diskusage(100, 99, 1)
        with mock.patch.object(shutil, "disk_usage", return_value=gone):
            with self.assertRaisesRegex(backup.BackupError, "not enough free space"):
                backup.run_scheduled()
        self.assertEqual((self.files(), self.rows()), ([], []))

    def test_cli_list_and_prune(self):
        names = [self.fake("daily", i) for i in (1, 2, 3)]
        self.assertEqual([r["file"] for r in backup.listing()], names[::-1])
        self.assertEqual([r["protected"] for r in backup.listing()], [True, False, False])
        res = backup.prune(keep=1, actor=self.OWNER)
        self.assertEqual(res["deleted"], names[:2])
        with self.assertRaisesRegex(ValueError, "non-negative"):
            backup.prune(keep=-1, actor=self.OWNER)
        self.assertEqual(backup.main(["list"]), 0)

    def test_insert_or_replace_cannot_replace_a_row(self):
        """INSERT OR REPLACE removes the replaced row without firing the delete triggers (recursive_triggers is
        off): refused before the conflict is resolved, by file name and by id; so is an upsert."""
        names = [self.fake("weekly", 1), self.fake("weekly", 2), self.fake("daily", 3)]      # all protected
        cols = ("file, created_at, tier, size, sha256, verified_at, install_id, install_epoch, schema_version, "
                "manifest")
        vals = "'{}', 't', 'manual', 1, 'x', 't', 'i', 0, 1, '{{}}'"
        before = [(r["id"], r["file"], r["tier"]) for r in self.rows()]
        c = self.conn()
        try:
            for sql in (f"INSERT OR REPLACE INTO backups({cols}) VALUES ({vals.format(names[2])})",
                        f"INSERT OR REPLACE INTO backups(id, {cols}) VALUES (1, {vals.format('zz')})",
                        f"INSERT INTO backups({cols}) VALUES ({vals.format(names[0])}) "
                        "ON CONFLICT(file) DO UPDATE SET tier='manual'",
                        f"REPLACE INTO backups({cols}) VALUES ({vals.format(names[1])})"):
                with self.subTest(sql=sql[:40]), self.assertRaisesRegex(sqlite3.IntegrityError, "write-once"):
                    c.execute(sql)
                c.rollback()
        finally:
            c.close()
        self.assertEqual([(r["id"], r["file"], r["tier"]) for r in self.rows()], before)

    def test_a_missing_gate_row_refuses_deletes(self):
        self.fake("daily", 1)
        self.fake("daily", 2)
        c = self.conn()
        try:
            c.execute("UPDATE backups_prune_gate SET allowed=1")
            c.execute("DELETE FROM backups_prune_gate")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "only through"):
                c.execute("DELETE FROM backups WHERE id=1")
            c.rollback()
        finally:
            c.close()

    def test_prune_removes_files_only_after_the_rows_committed(self):
        names = [self.fake("daily", i) for i in (1, 2, 3, 4)]
        real = os.remove

        def flaky(path, *a, **k):
            if path.endswith(names[1]):
                raise PermissionError(13, "denied")
            return real(path, *a, **k)
        with mock.patch.object(os, "remove", flaky):
            with self.assertRaisesRegex(backup.BackupError, f"committed.*{names[1]}"):
                backup.prune(keep=0, actor=actions.BACKUP_PRUNE_ACTOR, via="runner")
        self.assertEqual([r["file"] for r in self.rows()], [names[3]])           # rows gone (committed), floor stays
        self.assertEqual(set(self.files()), {names[1], names[3]})                # the one orphan is named, kept
        self.assertEqual([r["file"] for r in backup.listing()], [names[3], names[1]])
        self.assertEqual(backup.listing()[1], {"file": names[1], "unrecorded": True})

    def test_a_killed_run_leaves_work_files_the_next_run_removes_and_keeps_bundles(self):
        os.makedirs(self.dir, exist_ok=True)
        done = self.fake("weekly", 1)
        os.makedirs(os.path.join(self.dir, ".backup-abc123"))
        with open(os.path.join(self.dir, ".backup-abc123", "afclaude.db"), "wb") as fh:
            fh.write(b"x" * 100)
        part = "afclaude-backup-0123abcd-20261022T000000009Z.tar.gz.partial"
        with open(os.path.join(self.dir, part), "wb") as fh:
            fh.write(b"x")
        lone = "afclaude-backup-0123abcd-20261022T000000008Z.tar.gz"       # finished, never recorded
        with open(os.path.join(self.dir, lone), "wb") as fh:
            fh.write(b"x")
        self.assertEqual(backup.listing()[-1], {"file": lone, "unrecorded": True})
        res = backup.run_scheduled(now=self.t0)
        self.assertEqual(set(res["cleaned"]), {".backup-abc123", part})
        self.assertEqual(res["unrecorded"], [lone])                          # reported, not deleted
        self.assertEqual(set(self.files()), {done, lone, res["file"]})

    def test_the_job_line_names_an_unrecorded_bundle(self):
        os.makedirs(self.dir, exist_ok=True)
        lone = "afclaude-backup-0123abcd-20261022T000000008Z.tar.gz"
        with open(os.path.join(self.dir, lone), "wb") as fh:
            fh.write(b"x")
        with mock.patch("sys.stdout", io.StringIO()):
            line = backup.daily_job()
        self.assertIn("UNRECORDED", line)
        self.assertIn(lone, line)

    def test_two_runs_at_once_are_refused(self):
        import fcntl
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, backup.LOCK_NAME), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(backup.BackupError, "another backup is running"):
                backup.run_scheduled(now=self.t0)
        self.assertEqual(self.rows(), [])

    def test_a_recorded_bundle_is_never_removed_by_the_failure_path(self):
        """A failure after the record committed (here: closing the connection) must not delete the bundle, which
        is by now the protected latest."""
        real = store.connect
        state = {"n": 0}

        class Closing:
            def __init__(self, conn):
                self._c = conn

            def __getattr__(self, k):
                return getattr(self._c, k)

            def close(self):
                self._c.close()
                if state["n"] == 2:
                    raise RuntimeError("late failure")

        def wrapped(*a, **k):
            state["n"] += 1
            c = real(*a, **k)
            return Closing(c) if state["n"] == 2 else c       # the 2nd connect is the record's
        with mock.patch.object(store, "connect", wrapped):
            with self.assertRaisesRegex(RuntimeError, "late failure"):
                backup.run_scheduled(now=self.t0)
        (row,) = self.rows()
        self.assertEqual(self.files(), [row["file"]])

    def test_the_owner_hears_it_in_plain_words(self):
        import owner_text
        self.assertNotEqual(owner_text.for_subject(backup.FAIL_SUBJECT), owner_text.GENERIC)
        self.assertIn("backup", owner_text.for_subject("backup failed"))

    def test_the_setting_validation(self):
        for key, bad in (("backup_time", "25:00"), ("backup_time", "3pm"), ("backup_keep", -1),
                         ("backup_weekly_day", "someday")):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                self.perform("setting.set", self.OWNER, key=key, value=bad)
        self.perform("setting.set", self.OWNER, key="backup_time", value="4:05")
        c = self.conn()
        try:
            self.assertEqual(actions.get_setting(c, "backup_time"), "04:05")
        finally:
            c.close()


try:
    import masterkey
except ImportError:             # the host's python has no `cryptography`: the venv's runs these
    masterkey = None
NEED_KEY = unittest.skipIf(masterkey is None, "needs `cryptography` (the venv's python)")


class KeyBase(Base):
    """A source database that has its master key (the K7 state: meta.master_key_check, <data dir>/master.key)."""
    def setUp(self):
        super().setUp()
        self.src_dir = os.path.dirname(self.src)
        conn = store.connect(self.src)
        try:
            self.key_id = masterkey.ensure(self.src_dir, conn)
        finally:
            conn.close()
        self.addCleanup(masterkey.forget)
        with open(os.path.join(self.src_dir, masterkey.KEY_FILE)) as fh:
            self.key_text = fh.read()

    def forge_key(self, bundle, key_bytes, key_id=None):
        """`bundle` with the key member replaced by key_bytes and the manifest brought in line with it."""
        def mutate(m):
            m["files"][backup.KEY_MEMBER] = {"sha256": hashlib.sha256(key_bytes).hexdigest(), "size": len(key_bytes)}
            m["master_key"] = dict(m["master_key"], sha256=m["files"][backup.KEY_MEMBER]["sha256"],
                                   size=len(key_bytes), **({"key_id": key_id} if key_id else {}))
        return self.rebuild(bundle, mutate_manifest=mutate, extra=[(backup.KEY_MEMBER, key_bytes)])


@NEED_KEY
class MasterKey(KeyBase):
    """Format 2: the master key travels in every bundle (D-379), and a restore puts it back."""
    def test_create_reads_the_key_without_a_lock_file_so_a_read_only_data_folder_works(self):
        lock = os.path.join(self.src_dir, masterkey.LOCK_FILE)
        os.remove(lock)                      # setUp's ensure made it; the :ro mount of the rehearsal has none
        real_open = os.open
        def no_new_files(path, flags, *a, **kw):        # what a read-only mount does (root here can't be refused by mode)
            if flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR) and str(path).startswith(self.src_dir):
                raise OSError(30, "Read-only file system", path)
            return real_open(path, flags, *a, **kw)
        with mock.patch("masterkey.os.open", no_new_files):
            res = backup.create(self.out, self.src)
        self.assertEqual(res["manifest"]["master_key"]["key_id"], self.key_id)
        self.assertFalse(os.path.exists(lock))
    def test_every_bundle_carries_the_key_and_a_restore_writes_it(self):
        res = backup.create(self.out, self.src)
        m = res["manifest"]
        self.assertEqual((m["format_version"], m["kind"]), (2, "backup"))
        self.assertEqual(m["master_key"], dict(key_id=self.key_id, member=backup.KEY_MEMBER, **m["files"][backup.KEY_MEMBER]))
        self.assertIn(backup.KEY_MEMBER, m["files"])
        self.assertEqual(backup.verify(res["path"])["master_key"], m["master_key"])
        into = os.path.join(self.tmp, "new")
        r = backup.restore(res["path"], into)
        self.assertEqual(r["master_key"], self.key_id)
        path = os.path.join(into, "master.key")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with open(path) as fh:
            self.assertEqual(fh.read(), self.key_text)
        self.assertEqual(sorted(os.listdir(into)), ["afclaude.db", "master.key"])
        conn = store.connect(r["db"])
        try:
            self.assertEqual(masterkey.ensure(into, conn), self.key_id)       # the services would start
        finally:
            conn.close()

    def test_a_restore_with_password_sign_ins_says_how_to_reset_them(self):
        conn = store.connect(self.src)
        try:
            with store.transaction(conn):
                uid = store.add_user(conn, "person", "ann", "cli")["id"]
                store.add_person_login(conn, uid, "ann", None)
        finally:
            conn.close()
        r = backup.restore(backup.create(self.out, self.src)["path"], os.path.join(self.tmp, "plain"))
        self.assertNotIn("sign_ins", r)
        from dashboard.auth import passwords
        self.do(self.src, "auth.set_password", user_id=uid, phc=passwords.hash_password("correct horse battery"), version=0)
        r = backup.restore(backup.create(self.out, self.src)["path"], os.path.join(self.tmp, "signed"))
        self.assertIn("make new recovery codes", r["sign_ins"])

    def test_without_the_cryptography_package_create_verify_and_restore_end_in_one_error_line(self):
        """The host's bare python3 has no `cryptography`: a key-carrying bundle then fails clean, not with a traceback."""
        res = backup.create(self.out, self.src)
        real = __import__

        def no_crypto(name, *a, **k):
            if name == "masterkey":
                raise ModuleNotFoundError("No module named 'cryptography'", name="cryptography")
            return real(name, *a, **k)
        calls = [["create", "--out", os.path.join(self.tmp, "o2"), "--db", self.src], ["verify", res["path"]],
                 ["restore", res["path"], "--into", os.path.join(self.tmp, "into-nocrypto")]]
        for argv in calls:
            err = io.StringIO()
            with mock.patch.dict(sys.modules, {"masterkey": None}), mock.patch("builtins.__import__", no_crypto), \
                    mock.patch.object(sys, "stderr", err), mock.patch.object(sys, "stdout", io.StringIO()):
                rc = backup.main(argv)
            self.assertEqual(rc, 1, argv)
            self.assertEqual(err.getvalue().count("\n"), 1, argv)
            self.assertRegex(err.getvalue(), r"^error: .*cryptography.*(container|venv)", argv)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "into-nocrypto", "afclaude.db")))

    def test_a_database_without_a_key_check_has_no_key_member(self):
        conn = sqlite3.connect(self.src)
        conn.execute("DELETE FROM meta WHERE key='master_key_check'")
        conn.commit()
        conn.close()
        m = backup.create(self.out, self.src)["manifest"]
        self.assertIsNone(m["master_key"])
        self.assertNotIn(backup.KEY_MEMBER, m["files"])

    def test_the_key_comes_from_the_environment_too(self):
        os.remove(os.path.join(self.src_dir, masterkey.KEY_FILE))
        with mock.patch.dict(os.environ, {masterkey.ENV: self.key_text.strip()}):
            m = backup.create(self.out, self.src)["manifest"]
        self.assertEqual(m["master_key"]["key_id"], self.key_id)

    def test_a_key_that_cannot_be_found_or_does_not_match_fails_the_backup(self):
        os.remove(os.path.join(self.src_dir, masterkey.KEY_FILE))
        with self.assertRaisesRegex(backup.BackupError, "key can't be read"):
            backup.create(self.out, self.src)
        other = masterkey._b64(os.urandom(32))
        with mock.patch.dict(os.environ, {masterkey.ENV: other}), self.assertRaisesRegex(backup.BackupError, "does not match"):
            backup.create(self.out, self.src)
        self.assertEqual(self.leftovers(self.out), [])

    def test_a_format_1_bundle_of_a_database_with_a_check_needs_the_key_in_place(self):
        bundle = backup.create(self.out, self.src)["path"]
        v1 = self.rebuild(bundle, mutate_manifest=lambda m: (m.update(format_version=1, master_key=None),
                                                             m["files"].pop(backup.KEY_MEMBER)))
        into = os.path.join(self.tmp, "new")
        with self.assertRaisesRegex(backup.BackupError, "carries no key.*restore again"):
            backup.restore(v1, into)
        self.assertEqual(os.listdir(into), [])                                       # no database, no key, no lock file
        os.makedirs(into, exist_ok=True)
        with open(os.path.join(into, "master.key"), "w") as fh:                      # the install's own key put there first
            fh.write(self.key_text)
        os.chmod(os.path.join(into, "master.key"), 0o600)
        r = backup.restore(v1, into)
        self.assertIsNone(r["master_key"])
        self.assertEqual(sorted(os.listdir(into)), ["afclaude.db", "master.key"])
        wrong = os.path.join(self.tmp, "wrong")
        os.makedirs(wrong)
        with open(os.path.join(wrong, "master.key"), "w") as fh:
            fh.write(masterkey._b64(os.urandom(32)) + "\n")
        os.chmod(os.path.join(wrong, "master.key"), 0o600)
        with self.assertRaisesRegex(backup.BackupError, "does not match the restored database's master_key_check"):
            backup.restore(v1, wrong)
        self.assertEqual(os.listdir(wrong), ["master.key"])

    def test_a_key_in_the_environment_that_differs_refuses_the_restore_and_leaves_no_key(self):
        bundle = backup.create(self.out, self.src)["path"]
        into = os.path.join(self.tmp, "new")
        with mock.patch.dict(os.environ, {masterkey.ENV: masterkey._b64(os.urandom(32))}):
            with self.assertRaisesRegex(backup.BackupError, "would not start"):
                backup.restore(bundle, into)
        self.assertEqual(os.listdir(into), [])
        with mock.patch.dict(os.environ, {masterkey.ENV: self.key_text.strip()}):       # the same key: fine
            backup.restore(bundle, into)

    def test_an_oversized_key_member_is_refused_before_it_is_read(self):
        bundle = backup.create(self.out, self.src)["path"]
        big = b"x" * (backup.KEY_MAX + 1)
        self.refused(self.rebuild(bundle, extra=[(backup.KEY_MEMBER, big)]), "not a key .over 1024")      # the manifest still names the real one

    def test_a_tampered_or_foreign_key_member_is_refused(self):
        bundle = backup.create(self.out, self.src)["path"]
        flipped = self.rebuild(bundle, extra=[(backup.KEY_MEMBER, b"x" * len(self.key_text))])
        self.refused(flipped, "does not match its manifest")
        foreign = (masterkey._b64(os.urandom(32)) + "\n").encode()
        self.refused(self.forge_key(bundle, foreign), "key id")                       # manifest says one id, the key is another
        other = os.urandom(32)
        self.refused(self.forge_key(bundle, (masterkey._b64(other) + "\n").encode(), masterkey.key_id(other)),
                     "master_key_check")                                              # a consistent forgery: the DB's check refuses
        self.refused(self.forge_key(bundle, b"not a key\n"), "not a key")

    def test_a_database_with_a_check_but_a_format2_bundle_without_the_key_is_refused(self):
        bundle = backup.create(self.out, self.src)["path"]
        def drop(m):
            del m["files"][backup.KEY_MEMBER]
            m["master_key"] = None
        self.refused(self.rebuild(bundle, mutate_manifest=drop), "carries no master key")

    def test_an_existing_key_file_in_the_target_is_never_overwritten(self):
        bundle = backup.create(self.out, self.src)["path"]
        into = os.path.join(self.tmp, "new")
        os.makedirs(into)
        with open(os.path.join(into, "master.key"), "w") as fh:
            fh.write("mine\n")
        with self.assertRaisesRegex(backup.BackupError, "already holds master.key"):
            backup.restore(bundle, into)
        with open(os.path.join(into, "master.key")) as fh:
            self.assertEqual(fh.read(), "mine\n")
        self.assertEqual(sorted(os.listdir(into)), ["master.key"])

    def test_a_failed_database_link_leaves_no_key_behind(self):
        bundle = backup.create(self.out, self.src)["path"]
        into = os.path.join(self.tmp, "new")
        real = os.link
        def link(a, b, *k, **kw):
            if b.endswith("afclaude.db"):
                raise FileExistsError(b)
            return real(a, b, *k, **kw)
        with mock.patch.object(os, "link", link), self.assertRaises(FileExistsError):
            backup.restore(bundle, into)
        self.assertEqual(os.listdir(into), [])

    def test_the_daily_job_bundles_carry_the_key(self):
        with mock.patch.object(store, "DB_PATH", self.src):
            res = backup.run_scheduled(manual=True)
            path = os.path.join(backup.backup_dir(), res["file"])
        self.assertEqual(backup.verify(path)["master_key"]["key_id"], self.key_id)


class Format2(Base):
    """The move bundle without an archive ("leave") and the format-1 bundles still being read."""
    def test_a_move_bundle_is_named_and_restores_paused_whatever_restore_starts_paused_says(self):
        self.do(self.src, "setting.set", key="restore_starts_paused", value=False)
        self.do(self.src, "automation.set", paused=True, reason="moving to another server (D-161)")
        res = backup.create(self.out, self.src, kind="move", password=testenv.MOVE_PW)
        self.assertRegex(os.path.basename(res["path"]), r"^afclaude-move-[0-9a-f]{8}-\d{8}T\d{9}Z\.tar\.gz\.enc$")
        self.assertEqual(res["manifest"]["kind"], "move")
        self.assertIsNone(res["manifest"]["wal_archive"])
        self.assertEqual(backup.verify(res["path"], testenv.MOVE_PW)["kind"], "move")
        into = os.path.join(self.tmp, "new")
        r = backup.restore(res["path"], into, password=testenv.MOVE_PW)
        self.assertTrue(r["paused"])
        self.assertRegex(r["reason"], r"^moved from another server \(bundle of .*\): check the host setup, then resume")
        self.assertNotIn("paused at backup time", r["reason"])
        self.assertEqual(r["install_epoch"], 1)
        self.assertEqual(json.loads(self.meta(r["db"], "restored_from"))["kind"], "move")
        self.assertIsNone(r["archive"])
        self.assertEqual(r["kept"], [])
        self.assertIsNone(r["master_key"])

    def test_a_move_restore_settles_the_runner_state(self):
        import runner
        conn = store.connect(self.src)
        try:
            actions.run_begin(conn, boot_id="a" * 32, job="window_start", key="k1", timeout_s=None,
                              actor="runner:window_start", via="runner", rerun=False)
            actions.runner_job_set(conn, "runner", actor="runner", via="runner", heartbeat_at=runner._iso(
                datetime(2026, 1, 1, tzinfo=timezone.utc)))
        finally:
            conn.close()
        path = backup.create(self.out, self.src, kind="move", password=testenv.MOVE_PW)["path"]
        r = backup.restore(path, os.path.join(self.tmp, "new"), password=testenv.MOVE_PW)
        conn = store.connect(r["db"])
        try:
            self.assertEqual(store.running_runs(conn), [])
            self.assertTrue(actions.runner_state_get(conn)["clean_exit"])
            hb = store.parse_iso(store.get_runner_job(conn, "runner")["heartbeat_at"])
            self.assertGreater(hb, datetime(2026, 12, 1, tzinfo=timezone.utc))        # the restore time, not the old one
        finally:
            conn.close()

    def test_a_daily_restore_settles_the_runner_state_too(self):
        conn = store.connect(self.src)
        try:
            actions.run_begin(conn, boot_id="a" * 32, job="window_start", key="k1", timeout_s=None,
                              actor="runner:window_start", via="runner", rerun=False)
        finally:
            conn.close()
        r = backup.restore(backup.create(self.out, self.src)["path"], os.path.join(self.tmp, "new"))
        conn = store.connect(r["db"])
        try:
            self.assertEqual(store.running_runs(conn), [])
            self.assertTrue(actions.runner_state_get(conn)["clean_exit"])
        finally:
            conn.close()
        self.assertEqual(r["paused"], bool(r["paused"]))
        self.assertNotRegex(r["reason"] or "", "moved from another server")             # the pause still follows restore_starts_paused

    def test_two_archives_that_would_get_one_name_are_refused_before_anything_is_placed(self):
        bundle = backup.create(self.out, self.src)["path"]
        stamp = backup.verify(bundle)["created_at"].replace("-", "").replace(":", "").replace(".", "")
        clash = f"wal-archive.restored-{stamp}"
        with mock.patch.object(backup, "_read", side_effect=self.fake_read(clash)):
            into = os.path.join(self.tmp, "new")
            with self.assertRaisesRegex(backup.BackupError, "one name"):
                backup.restore(bundle, into)
        self.assertEqual(os.listdir(into), [])

    def test_the_manifest_limit_fits_a_long_undo_history_and_create_refuses_more_than_a_restore_reads(self):
        name = "wal-archive/ltx/9/" + "0" * 16 + "-" + "0" * 16 + ".ltx"
        entry = json.dumps({"files": {name: {"mtime": 1765000000, "sha256": "0" * 64, "size": 1 << 30}}}, indent=2)
        self.assertGreater(backup.MANIFEST_MAX, 30000 * len(entry))
        with mock.patch.object(backup, "MANIFEST_MAX", 500), self.assertRaisesRegex(backup.BackupError, "manifest would be too large"):
            backup.create(self.out, self.src)
        self.assertEqual(os.listdir(self.out), [])

    def fake_read(self, clash):
        real = backup._read
        def read(bundle, into, archives_into=None, **kw):
            m = real(bundle, into, archives_into=archives_into, **kw)
            for d in ("wal-archive", clash):
                os.makedirs(os.path.join(archives_into, d))
            return m
        return read

    def test_a_failing_work_directory_leaks_no_lock(self):
        bundle = backup.create(self.out, self.src)["path"]
        into = os.path.join(self.tmp, "new")
        with mock.patch.object(tempfile, "mkdtemp", side_effect=OSError("no space")), self.assertRaises(OSError):
            backup.restore(bundle, into)
        self.assertEqual(os.listdir(into), [])
        backup.restore(bundle, into)                              # the locks were released: it goes through

    def test_an_unknown_kind_is_refused_at_create(self):
        with self.assertRaisesRegex(backup.BackupError, "unknown bundle kind"):
            backup.create(self.out, self.src, kind="rollback")
        self.assertFalse(os.path.exists(self.out) and os.listdir(self.out))

    def test_a_format_1_bundle_still_verifies_and_restores(self):
        bundle = backup.create(self.out, self.src)["path"]
        v1 = self.rebuild(bundle, mutate_manifest=lambda m: m.update(format_version=1))
        self.assertEqual(backup.verify(v1)["format_version"], 1)
        r = backup.restore(v1, os.path.join(self.tmp, "new"))
        self.assertEqual(self.counts(r["db"])["tasks"], 30)
        self.assertIsNone(r["master_key"])

    def test_format_1_cannot_carry_the_new_things(self):
        bundle = backup.create(self.out, self.src)["path"]
        def kept(m):
            m["format_version"] = 1
            m["wal_archive"] = {"files": 1, "bytes": 3, "oldest_restorable": "a", "newest": "b", "kept": []}
            m["files"]["wal-archive/x"] = {"sha256": "0" * 64, "size": 3, "mtime": 1}
        with self.assertRaisesRegex(backup.BackupError, "wal_archive must be"):
            backup._check_manifest(self.manifest_of(bundle, kept))
        with self.assertRaisesRegex(backup.BackupError, "format 2 only|both present or both absent"):
            backup._check_manifest(self.manifest_of(bundle, lambda m: m.update(
                format_version=1, master_key={"key_id": "a", "member": backup.KEY_MEMBER, "sha256": "0" * 64, "size": 3})))

    def test_only_a_move_file_is_ever_marked_as_a_rehearsals(self):
        with self.assertRaisesRegex(backup.BackupError, "only a move file"):
            backup.create(self.out, self.src, rehearsal=True)
        bundle = backup.create(self.out, self.src)["path"]
        for value in (True, False, "yes"):
            with self.subTest(value=value), self.assertRaisesRegex(backup.BackupError, "manifest.rehearsal is only ever true"):
                backup._check_manifest(self.manifest_of(bundle, lambda m: m.update(rehearsal=value)))

    def manifest_of(self, bundle, mutate):
        with tarfile.open(bundle, "r:gz") as tar:
            m = json.loads(tar.extractfile(backup.MANIFEST).read())
        mutate(m)
        return m

    def test_a_restore_needs_free_space_for_the_members(self):
        bundle = backup.create(self.out, self.src)["path"]
        into = os.path.join(self.tmp, "new")
        with mock.patch.object(shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10, 9, 1)):
            with self.assertRaises(backup.DiskSpaceError):
                backup.restore(bundle, into)
        self.assertEqual(os.listdir(into), [])

    def test_a_restore_refuses_while_a_service_holds_the_data_folder(self):
        import fcntl
        bundle = backup.create(self.out, self.src)["path"]
        into = os.path.join(self.tmp, "new")
        for rel in (os.path.join("run", "runner.lock"), ".web.lock"):
            with self.subTest(lock=rel):
                os.makedirs(os.path.dirname(os.path.join(into, rel)), exist_ok=True)
                fd = os.open(os.path.join(into, rel), os.O_RDWR | os.O_CREAT)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    with self.assertRaisesRegex(backup.BackupError, "a service is running"):
                        backup.restore(bundle, into)
                finally:
                    os.close(fd)
                self.assertFalse(os.path.exists(os.path.join(into, "afclaude.db")))
                self.assertEqual([n for n in os.listdir(into) if n.startswith(".restore")], [])
        backup.restore(bundle, into)                            # the locks free: it goes through

    def test_content_digest_sees_an_update_the_counts_do_not(self):
        a = os.path.join(self.tmp, "a.db")
        b = os.path.join(self.tmp, "b.db")
        for p in (a, b):
            c = sqlite3.connect(p)
            c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
            c.execute("CREATE TABLE w (k TEXT PRIMARY KEY, v BLOB) WITHOUT ROWID")
            c.execute("CREATE TABLE _litestream_seq (id INTEGER PRIMARY KEY, seq INTEGER)")
            c.executemany("INSERT INTO t VALUES (?, ?)", [(1, "x"), (2, "y")])
            c.executemany("INSERT INTO w VALUES (?, ?)", [("b", b"\x00\x01"), ("a", None)])
            c.commit()
            c.close()
        ca, cb = sqlite3.connect(a), sqlite3.connect(b)
        try:
            self.assertEqual(backup.content_digest(ca), backup.content_digest(cb))
            cb.execute("INSERT INTO _litestream_seq VALUES (1, 5)")          # Litestream's own table: not part of it
            self.assertEqual(backup._differing_tables(ca, cb), [])
            cb.execute("UPDATE t SET v='z' WHERE id=2")
            self.assertEqual(row_counts_equal(ca, cb), True)
            self.assertNotEqual(backup.content_digest(ca), backup.content_digest(cb))
            self.assertEqual(backup._differing_tables(ca, cb), ["(same row counts, different content)"])
            cb.execute("INSERT INTO t VALUES (3, 'q')")
            self.assertEqual(backup._differing_tables(ca, cb), ["t"])
        finally:
            ca.close()
            cb.close()


def row_counts_equal(a, b):
    return backup.row_counts(a) == backup.row_counts(b)


class RestoredDirs(Base):
    """A review fix (RF-025): the directories a restore makes for the archives are private at every level."""
    def test_every_level_of_a_restored_archive_is_private(self):
        bundle = backup.create(self.out, self.src)["path"]
        name, data = "wal-archive/ltx/0/1.ltx", b"abc"

        def add(m):
            m["files"][name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "mtime": 1}
            m["wal_archive"] = {"files": 1, "bytes": len(data), "oldest_restorable": "a", "newest": "b", "kept": []}

        forged = self.rebuild(bundle, mutate_manifest=add, extra=[(name, data)])
        into, arch = os.path.join(self.tmp, "work"), os.path.join(self.tmp, "arch")
        os.makedirs(into)
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        backup._read(forged, into, archives_into=arch)
        for d in ("wal-archive", "wal-archive/ltx", "wal-archive/ltx/0"):
            self.assertEqual(os.stat(os.path.join(arch, d)).st_mode & 0o777, 0o700, d)


class KeptLineages(Base):
    """The manifest's rules for the archives a bundle carries (no binary: forged manifests)."""
    def setUp(self):
        super().setUp()
        self.m = backup.create(self.out, self.src)["manifest"]
        self.h = {"sha256": "0" * 64, "size": 3, "mtime": 1}
        self.k = "wal-archive.moved-20261201T101010Z"

    def manifest(self, kept_entry=None, extra_members=(), **wal_over):
        files = dict(self.m["files"], **{"wal-archive/ltx/0/1.ltx": self.h})
        for n in extra_members:
            files[n] = self.h
        kept = [kept_entry] if kept_entry else []
        wal = dict({"files": 1, "bytes": 3, "oldest_restorable": "a", "newest": "b", "kept": kept}, **wal_over)
        return dict(self.m, files=files, wal_archive=wal)

    def entry(self, **over):
        return dict({"name": self.k, "files": 1, "bytes": 3, "oldest": "a", "newest": "b"}, **over)

    def test_a_valid_kept_lineage(self):
        backup._check_manifest(self.manifest(self.entry(), [self.k + "/ltx/0/1.ltx"]))

    def test_every_inconsistency_is_refused(self):
        member = [self.k + "/ltx/0/1.ltx"]
        for name, m in (
                ("members without an entry", self.manifest(None, member)),
                ("an entry without members", self.manifest(self.entry())),
                ("a wrong file count", self.manifest(self.entry(files=2), member)),
                ("a wrong byte count", self.manifest(self.entry(bytes=4), member)),
                ("an extra key", self.manifest(self.entry(extra=1), member)),
                ("a name outside the pattern", self.manifest(self.entry(name="wal-archive.junk"), ["wal-archive.junk/ltx/0/1.ltx"])),
                ("a bad name for the lineage kind", self.manifest(self.entry(name="wal-archive.other-20261201T101010Z"),
                                                                  ["wal-archive.other-20261201T101010Z/ltx/0/1.ltx"])),
                ("a dot-dot", self.manifest(None, ["wal-archive.moved-20261201T101010Z/../x"])),
                ("only a kept lineage", dict(self.manifest(self.entry(), member),
                                              files=dict(self.m["files"], **{self.k + "/ltx/0/1.ltx": self.h}))),
                ("bytes of the active one", self.manifest(None, (), bytes=4))):
            with self.subTest(name), self.assertRaises(backup.BackupError):
                backup._check_manifest(m)


if __name__ == "__main__":
    unittest.main()
