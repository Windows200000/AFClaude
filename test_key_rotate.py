#!/usr/bin/env python3
"""Tests for `afclaude key rotate` (phase 6a S11, key_rotate.py, actions.py's masterkey.rotate; D-161, D-235,
D-379): every sealed value re-sealed and the login still working, on a small and a large database; the process
killed at each step, a full disk and a database error, each leaving the old key with old values or the new with
new, and the next run finishing or starting over; the refusals (services running, an env key, no key, a foreign
key, an agent); the list of sealed columns against the schema; backups made before a rotation.

Needs the venv (cryptography): .venv/bin/python -m unittest test_key_rotate
"""
import ast
import contextlib
import errno
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import store  # noqa: E402

_MISSING = [m for m in ("cryptography", "starlette") if importlib.util.find_spec(m) is None]
SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'the web stack'} (not {sys.executable}): "
        "run with .venv/bin/python -m unittest test_key_rotate"
        ) if _MISSING or sys.version_info < (3, 12) else ""
if not SKIP:
    import backup  # noqa: E402
    import key_rotate  # noqa: E402
    import masterkey  # noqa: E402
    import rollback  # noqa: E402
    import wal_archive  # noqa: E402
    from dashboard import credentials  # noqa: E402
    from dashboard.auth import totp  # noqa: E402

PW = "correct horse battery staple"
NOW = 1_800_000_000.0

# A child that runs the rotation and ends like a killed process (os._exit: no cleanup, no finally) at `point`.
CHILD = """
import os, sys
sys.path.insert(0, sys.argv[1])
import key_rotate, store
db, point = sys.argv[2], sys.argv[3]
def die(*a, **k):
    os._exit(9)
if point == "writing":                  # the new key's file is half written
    os.fsync = die
elif point == "written":                # the new key is on disk, the database untouched
    key_rotate.actions.perform = die
elif point == "in_transaction":         # every value re-sealed, nothing committed
    real = store.set_meta
    store.set_meta = lambda conn, k, v: die() if k == "master_key_check" else real(conn, k, v)
elif point == "unsynced":               # the database's disk fails: every commit is written, none is synced
    key_rotate.actions.perform = lambda *a, real=key_rotate.actions.perform, **k: (open(os.environ["ARM"], "w").close(),
                                                                                   real(*a, **k))[1]
elif point == "committed":              # the database is on the new key, the file not renamed
    key_rotate._install = die
elif point == "renamed":                # renamed, the folder not yet synced
    real_sync, n = key_rotate._sync_dir, []
    def sync(path):
        n.append(1)
        die() if len(n) == 2 else real_sync(path)
    key_rotate._sync_dir = sync
key_rotate.rotate(db, "cli")
"""

# Loaded into a child (LD_PRELOAD): the sync of a *-wal file fails as soon as the file $ARM exists.
SYNC_FAILS = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
static int hit(int fd) {
    char l[64], p[4096]; const char *a = getenv("ARM"); ssize_t n;
    if (!a || access(a, F_OK)) return 0;
    snprintf(l, sizeof l, "/proc/self/fd/%d", fd);
    n = readlink(l, p, sizeof p - 1);
    if (n < 4) return 0;
    p[n] = 0;
    return !strcmp(p + n - 4, "-wal");
}
#define WRAP(name) int name(int fd) { static int (*r)(int); if (!r) r = dlsym(RTLD_NEXT, #name); \
    if (hit(fd)) { errno = EIO; return -1; } return r(fd); }
WRAP(fsync)
WRAP(fdatasync)
"""


@unittest.skipIf(SKIP, SKIP)
class Case(unittest.TestCase):
    """A temp data dir with its master key (no process holds it) and a person with a full login."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-rotate-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(masterkey.ENV, None)
        self.dir = os.path.join(self.tmp, "data")
        os.makedirs(self.dir)
        self.db = os.path.join(self.dir, "afclaude.db")
        store.connect(self.db, create=True).close()
        self.addCleanup(masterkey.forget)
        masterkey.forget()
        with self.opened() as conn:
            self.uid = actions.perform(conn, "user.create_person", {"label": "Ann", "username": "ann"},
                                       actor="cli", via="cli")["user_id"]
            self.seed = totp.new_seed()
            credentials.set_password(conn, self.uid, PW)
            credentials.replace_totp(conn, self.uid, self.seed, totp.code_at(self.seed, totp.step_at(NOW)), now=NOW)
            self.codes = credentials.new_recovery_codes(conn, self.uid)
        self.old = self.filekey()

    # ------------------------------------------------------------ helpers
    @contextlib.contextmanager
    def opened(self, data=None):
        """A connection with the key loaded, as a running service has; on leaving, the key is dropped again."""
        data = data or self.dir
        conn = store.connect(os.path.join(data, "afclaude.db"))
        try:
            masterkey.ensure(data, conn)
            yield conn
        finally:
            masterkey.forget()
            conn.close()

    def filekey(self, data=None):
        return masterkey.file_key(data or self.dir)

    def path(self, name):
        return os.path.join(self.dir, name)

    def query(self, sql, args=(), data=None):
        conn = sqlite3.connect(os.path.join(data or self.dir, "afclaude.db"))
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def check(self, data=None):
        return self.query("SELECT value FROM meta WHERE key='master_key_check'", data=data)[0][0]

    def sealed(self, data=None):
        return self.query("SELECT kind, secret, version, updated_at, last_step FROM credentials "
                          "WHERE kind IN ('totp','recovery_pepper') ORDER BY id", data=data)

    def assert_login_works(self, data=None, code=0):
        """A restarted service: the key loads and every factor of the person works."""
        with self.opened(data) as conn:
            self.assertIsNotNone(credentials.login_password(conn, self.uid, PW))
            later = NOW + 3600 * (code + 1)
            self.assertTrue(credentials.use_totp(conn, self.uid, totp.code_at(self.seed, totp.step_at(later)),
                                                 now=later))
            self.assertTrue(credentials.use_recovery_code(conn, self.uid, self.codes[code]))

    def assert_consistent(self, key, data=None):
        """The database is wholly on `key`: its check and every sealed value."""
        self.assertEqual(self.check(data), masterkey.check_value(key))
        kid = masterkey.key_id(key)
        self.assertEqual([r[1].split(":")[1] for r in self.sealed(data)], [kid] * len(self.sealed(data)))

    def files(self):
        return sorted(f for f in os.listdir(self.dir) if f.startswith("master.key"))

    def kill_at(self, point):
        r = subprocess.run([sys.executable, "-c", CHILD, HERE, self.db, point], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 9, r.stderr[-2000:])

    def refused(self, pattern, exc=None, actor="cli"):
        before = (self.sealed(), self.check(), self.filekey(), self.files())
        with self.assertRaisesRegex(exc or key_rotate.RotateError, pattern):
            key_rotate.rotate(self.db, actor)
        self.assertEqual((self.sealed(), self.check(), self.filekey(), self.files()), before)


class Rotate(Case):
    def test_rotates_every_sealed_value_and_the_login_still_works(self):
        before = self.sealed()
        out = key_rotate.rotate(self.db, "cli")
        new = self.filekey()
        self.assertEqual((out["finished"], out["resealed"], out["key_id"]), (False, 2, masterkey.key_id(new)))
        self.assertNotEqual(new, self.old)
        self.assert_consistent(new)
        after = self.sealed()
        self.assertNotEqual([r[1] for r in after], [r[1] for r in before])
        self.assertEqual([r[2:] for r in after], [r[2:] for r in before])       # the factors themselves are unchanged
        self.assertEqual(os.stat(self.path("master.key")).st_mode & 0o777, 0o600)
        self.assertNotIn("master.key.new", self.files())
        self.assert_login_works()
        with self.opened():
            with self.assertRaisesRegex(masterkey.MasterKeyError, "sealed with another master key"):
                masterkey.open(masterkey.TOTP_PURPOSE, before[0][1], str(self.uid))

    def test_audited_without_key_material(self):
        key_rotate.rotate(self.db, "cli")
        rows = self.query("SELECT * FROM audit_log WHERE action='masterkey.rotate'")
        self.assertEqual(len(rows), 1)
        dump = json.dumps(self.query("SELECT * FROM audit_log"))
        for key in (self.old, self.filekey()):
            self.assertNotIn(masterkey._b64(key).rstrip("="), dump)
            self.assertNotIn(key.hex(), dump)
        self.assertNotIn("v1:" + masterkey.key_id(self.filekey()), dump)

    def test_a_large_copy_of_the_database(self):
        conn = store.connect(self.db)
        masterkey.ensure(self.dir, conn)
        with store.transaction(conn):
            conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)",
                             [(f"filler:{i}", "x" * 10_000) for i in range(3000)])
            for i in range(1000):
                uid = 10_000 + i
                conn.execute("INSERT INTO users(id, label, kind, created_at, created_by) VALUES (?, ?, 'person', ?, 'cli')",
                             (uid, f"u{i}", store.now_iso()))
                store.put_credential(conn, uid, "totp", credentials.seal_seed(uid, self.seed))
                store.put_credential(conn, uid, "recovery_pepper", credentials.make_recovery_codes(uid)[1])
        masterkey.forget()
        conn.close()
        copy = os.path.join(self.tmp, "copy")
        os.makedirs(copy)
        backup.snapshot(self.db, os.path.join(copy, "afclaude.db"))
        shutil.copy2(self.path("master.key"), os.path.join(copy, "master.key"))
        self.assertGreater(os.path.getsize(os.path.join(copy, "afclaude.db")), 25_000_000)
        began = time.monotonic()
        out = key_rotate.rotate(os.path.join(copy, "afclaude.db"), "cli")
        self.assertLess(time.monotonic() - began, 60)
        self.assertEqual(out["resealed"], 2002)
        self.assert_consistent(self.filekey(copy), copy)
        self.assert_login_works(copy)
        with self.opened(copy) as conn:
            row = store.get_credential(conn, 10_999, "totp")
            self.assertEqual(masterkey.open(masterkey.TOTP_PURPOSE, row["secret"], "10999"), self.seed)
        self.assert_consistent(self.old)                                        # the original was not touched

    def test_the_command(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(key_rotate.identity, "cli_actor", return_value="cli"):
            self.assertEqual(key_rotate.main(["rotate", "--db", self.db]), 0)
            os.environ[masterkey.ENV] = masterkey._b64(self.filekey())
            self.assertEqual(key_rotate.main(["rotate", "--db", self.db]), 1)
        self.assertIn("2 sealed value(s) re-sealed", out.getvalue())
        self.assertIn("afclaude key rotate:", err.getvalue())
        self.assertIn("does not revoke them", out.getvalue())
        self.assertIn("authenticator app", out.getvalue())
        r = subprocess.run([sys.executable, os.path.join(HERE, "afclaude.py"), "key", "--help"], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rotate", r.stdout)


class Cut(Case):
    """Cut off at each step: old key with old values, or new with new, and the next run finishes or starts over."""
    def test_killed_before_the_commit(self):
        before = self.sealed()
        for point in ("writing", "written", "in_transaction"):
            with self.subTest(point):
                self.kill_at(point)
                self.assertEqual(self.sealed(), before)
                self.assert_consistent(self.old)
                self.assertEqual(self.filekey(), self.old)
                self.assertIn("master.key.new.tmp" if point == "writing" else "master.key.new", self.files())
        self.assert_login_works(code=0)                                         # the services start on the old key
        out = key_rotate.rotate(self.db, "cli")
        self.assertEqual((out["finished"], out["resealed"]), (False, 2))
        self.assertNotEqual(self.filekey(), self.old)
        self.assert_consistent(self.filekey())
        self.assertEqual([f for f in self.files() if f.startswith("master.key.new")], [])
        self.assert_login_works(code=1)

    def test_killed_between_the_commit_and_the_rename(self):
        self.kill_at("committed")
        new = masterkey.pending_key(self.dir)
        self.assertEqual(self.filekey(), self.old)
        self.assert_consistent(new)
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        with self.assertRaisesRegex(masterkey.MasterKeyError, "interrupted.*afclaude key rotate"):
            masterkey.ensure(self.dir, conn)                                    # the services refuse to start
        with self.assertRaisesRegex(backup.BackupError, "afclaude key rotate"):
            backup.create(os.path.join(self.tmp, "out"), self.db)
        said = io.StringIO()
        with contextlib.redirect_stdout(said), mock.patch.object(key_rotate.identity, "cli_actor", return_value="cli"):
            self.assertEqual(key_rotate.main(["rotate", "--db", self.db]), 0)
        self.assertIn(f"finished: the database and master.key are on key id {masterkey.key_id(new)}", said.getvalue())
        self.assertIn("does not revoke them", said.getvalue())
        self.assertEqual(self.filekey(), new)
        self.assertNotIn("master.key.new", self.files())
        self.assert_login_works()

    def test_killed_after_the_rename(self):
        self.kill_at("renamed")
        self.assertNotEqual(self.filekey(), self.old)
        self.assert_consistent(self.filekey())
        self.assert_login_works(code=0)
        self.assertEqual(key_rotate.rotate(self.db, "cli")["finished"], False)
        self.assert_login_works(code=1)

    def test_full_disk_while_writing_the_new_key(self):
        before = (self.sealed(), self.files())
        with mock.patch.object(key_rotate.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):
                key_rotate.rotate(self.db, "cli")
        self.assertEqual((self.sealed(), self.files()), before)
        self.assert_consistent(self.old)

    def test_database_error_inside_the_transaction(self):
        real = store.reseal_credential
        calls = []

        def fail_second(conn, cid, old, new):
            calls.append(cid)
            if len(calls) == 2:
                raise sqlite3.OperationalError("database or disk is full")
            return real(conn, cid, old, new)
        before = self.sealed()
        with mock.patch.object(store, "reseal_credential", fail_second):
            with self.assertRaises((sqlite3.OperationalError, store.DBError)):
                key_rotate.rotate(self.db, "cli")
        self.assertEqual(self.sealed(), before)
        self.assert_consistent(self.old)
        self.assertNotIn("master.key.new", self.files())
        self.assert_login_works()

    def test_error_after_the_commit_keeps_the_new_key(self):
        real = actions.perform

        def then_fail(*a, **k):
            real(*a, **k)
            raise sqlite3.OperationalError("disk I/O error")
        with mock.patch.object(key_rotate.actions, "perform", then_fail):
            with self.assertRaises(sqlite3.OperationalError):
                key_rotate.rotate(self.db, "cli")
        self.assert_consistent(masterkey.pending_key(self.dir))
        self.assertTrue(key_rotate.rotate(self.db, "cli")["finished"])
        self.assert_login_works()

    @unittest.skipUnless(shutil.which("gcc"), "needs gcc: the failing sync is a preloaded library")
    def test_a_commit_whose_sync_fails_never_costs_the_new_key(self):
        """SQLite reports the commit as failed and every open connection reads the old values, but its frames are in the
        WAL: the next first connection recovers them, so the database is on the new key after all."""
        lib = os.path.join(self.tmp, "syncfails.so")
        subprocess.run(["gcc", "-shared", "-fPIC", "-x", "c", "-o", lib, "-", "-ldl"], input=SYNC_FAILS, text=True,
                       check=True, timeout=60)
        env = dict(os.environ, LD_PRELOAD=lib, ARM=os.path.join(self.tmp, "armed"))
        r = subprocess.run([sys.executable, "-c", CHILD, HERE, self.db, "unsynced"], capture_output=True, text=True,
                           timeout=100, env=env)
        self.assertIn("disk I/O error", r.stderr)
        self.assertEqual(self.filekey(), self.old)
        pending = masterkey.pending_key(self.dir)
        self.assertIn(self.check(), [masterkey.check_value(k) for k in (self.old, pending) if k is not None])
        key_rotate.rotate(self.db, "cli")                                        # the disk works again
        self.assert_consistent(self.filekey())
        self.assert_login_works()

    def test_no_key_file_changes_before_the_database_s_state_is_on_the_disk(self):
        """After a kill the commit can be in the WAL without being synced; after a failed one its frames can still come
        back: with the check not settled, neither the rename nor the removal of a leftover may happen."""
        for point in ("written", "committed"):
            with self.subTest(point):
                self.kill_at(point)
                files = {f: masterkey._read_file(self.path(f)) for f in ("master.key", "master.key.new")}
                with mock.patch.object(key_rotate, "_settled_check", side_effect=sqlite3.OperationalError("disk I/O error")):
                    with self.assertRaises(sqlite3.OperationalError):
                        key_rotate.rotate(self.db, "cli")
                self.assertEqual({f: masterkey._read_file(self.path(f)) for f in files}, files)

    def test_settling_commits_and_changes_nothing(self):
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        before = list(conn.iterdump())
        size = os.path.getsize(self.db + "-wal")
        conn.execute("PRAGMA synchronous=OFF")
        self.assertEqual(key_rotate._settled_check(conn), masterkey.check_value(self.old))
        self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertGreater(os.path.getsize(self.db + "-wal"), size)              # a real commit
        self.assertEqual(list(conn.iterdump()), before)

    def test_the_rename_fails(self):
        real = os.replace

        def replace(src, dst):
            if dst.endswith(os.sep + "master.key"):
                raise OSError(errno.EIO, "I/O error")
            real(src, dst)
        err = io.StringIO()
        with mock.patch.object(key_rotate.os, "replace", replace), contextlib.redirect_stderr(err), \
                mock.patch.object(key_rotate.identity, "cli_actor", return_value="cli"):
            self.assertEqual(key_rotate.main(["rotate", "--db", self.db]), 1)
        self.assertIn("run it again", err.getvalue())
        self.assert_consistent(masterkey.pending_key(self.dir))
        self.assertTrue(key_rotate.rotate(self.db, "cli")["finished"])
        self.assert_login_works()


class Refused(Case):
    def test_while_a_process_holds_the_key(self):
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        masterkey.ensure(self.dir, conn)
        self.refused("stop the services.*docker compose .* run --rm")
        masterkey.forget()
        self.assertEqual(key_rotate.rotate(self.db, "cli")["resealed"], 2)

    def test_two_at_the_same_time(self):
        inner = []

        def second(*a, real=key_rotate._write_new, **k):
            real(*a, **k)
            r = subprocess.run([sys.executable, "-c", CHILD, HERE, self.db, "none"], capture_output=True, text=True,
                               timeout=100)
            inner.append((r.returncode, r.stderr.strip().splitlines()[-1]))
        with mock.patch.object(key_rotate, "_write_new", second):
            self.assertEqual(key_rotate.rotate(self.db, "cli")["resealed"], 2)
        self.assertEqual(inner[0][0], 1)
        self.assertIn("a running process holds the master key", inner[0][1])
        self.assert_consistent(self.filekey())

    def test_while_the_runner_or_web_lock_is_held(self):
        for rel in (rollback.RUNNER_LOCK, rollback.WEB_LOCK):
            with self.subTest(rel):
                fds = rollback.hold_locks(self.dir, wait=0)
                try:
                    self.refused("a service is running")
                finally:
                    for fd in fds:
                        os.close(fd)

    def test_no_process_gets_the_key_while_a_rotation_runs(self):
        fd = masterkey.lock_users(self.dir, exclusive=True)
        self.addCleanup(os.close, fd)
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        with self.assertRaisesRegex(masterkey.MasterKeyError, "a master key rotation is running"):
            masterkey.ensure(self.dir, conn)

    def test_a_key_from_the_environment_gets_instructions(self):
        os.environ[masterkey.ENV] = value = masterkey._b64(self.old)
        self.refused(f"(?s){masterkey.ENV}.*stop the services.*master.key.*afclaude key rotate")
        os.remove(self.path("master.key"))                                      # following them
        with self.assertRaisesRegex(key_rotate.RotateError, masterkey.ENV):
            key_rotate.rotate(self.db, "cli")
        del os.environ[masterkey.ENV]
        with self.assertRaisesRegex(key_rotate.RotateError, "there is no .*master.key"):
            key_rotate.rotate(self.db, "cli")
        with open(os.open(self.path("master.key"), os.O_WRONLY | os.O_CREAT, 0o600), "w") as fh:
            fh.write(value)
        self.assertEqual(key_rotate.rotate(self.db, "cli")["resealed"], 2)
        os.environ[masterkey.ENV] = masterkey._b64(self.filekey())
        self.assert_login_works()

    def test_a_key_that_is_not_the_databases(self):
        with open(self.path("master.key"), "w") as fh:
            fh.write(masterkey._b64(os.urandom(32)))
        self.refused("does not match the database")
        with open(self.path("master.key.new"), "w") as fh:
            fh.write(masterkey._b64(os.urandom(32)))
        os.chmod(self.path("master.key.new"), 0o600)
        self.refused("nor does master.key.new")

    def test_a_planted_new_key_or_a_linked_one(self):
        new, elsewhere = self.path("master.key.new"), os.path.join(self.tmp, "elsewhere")

        def plant(text, mode=0o600):
            with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as fh:
                fh.write(text)
            os.chmod(new, mode)
        good = masterkey._b64(os.urandom(32))
        for text, mode, pattern in (("", 0o600, "must be 32 bytes.*remove master.key.new"),
                                    ("not a key!", 0o600, "not valid base64.*remove master.key.new"),
                                    (good, 0o644, "accessible to others")):
            with self.subTest(pattern):
                plant(text, mode)
                self.refused(pattern)
        os.remove(new)
        for make in (lambda: os.symlink(elsewhere, new), lambda: os.mkfifo(new, 0o600), lambda: os.mkdir(new)):
            make()                                                              # a dangling link first
            self.refused("not a plain file")
            os.rmdir(new) if os.path.isdir(new) else os.remove(new)
        plant(good)                                                             # a key, but not this database's
        self.assertEqual(key_rotate.rotate(self.db, "cli")["finished"], False)
        self.assertNotEqual(masterkey._b64(self.filekey()), good)               # never used
        self.assert_login_works()
        os.rename(self.path("master.key"), elsewhere)
        os.symlink(elsewhere, self.path("master.key"))
        self.refused("not a plain file")

    def test_a_sealed_value_this_version_does_not_know(self):
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        masterkey.ensure(self.dir, conn)
        blob = masterkey.seal("oidc-secret", b"x")
        masterkey.forget()
        with conn:
            conn.execute("INSERT INTO meta(key, value) VALUES ('oidc', ?)", (json.dumps({"secret": blob}),))
        self.refused("meta.value holds 1 value")

    def test_a_row_the_key_cannot_open(self):
        conn = sqlite3.connect(self.db)
        with conn:
            conn.execute("UPDATE credentials SET secret=(SELECT secret FROM credentials WHERE kind='totp') "
                         "WHERE kind='recovery_pepper'")
        conn.close()
        self.refused("can't be opened")

    def test_no_master_key_yet_no_database_a_fence(self):
        empty = os.path.join(self.tmp, "fresh", "afclaude.db")
        os.makedirs(os.path.dirname(empty))
        with self.assertRaisesRegex(key_rotate.RotateError, "no database"):
            key_rotate.rotate(empty, "cli")
        store.connect(empty, create=True).close()
        with self.assertRaisesRegex(key_rotate.RotateError, "no master key yet"):
            key_rotate.rotate(empty, "cli")
        token = store.fence_acquire(self.db, "test")
        try:
            self.refused("a maintenance is running")
        finally:
            store.fence_release(self.db, token)

    def test_an_agent_and_another_user(self):
        self.refused("masterkey.rotate", actions.Forbidden, actor="agent:abc")
        with store.connect(self.db) as conn:
            machine = store.add_user(conn, "machine", "host", "owner")
        conn.close()
        self.refused("masterkey.rotate", actions.Forbidden, actor=f"machine:{machine['id']}")
        with mock.patch.object(key_rotate.os, "geteuid", return_value=os.geteuid() + 1):
            self.refused("belongs to another user")

    def test_the_action_refuses_values_that_are_not_the_databases(self):
        have = self.check()
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        rows = store.sealed_credentials(conn)
        good = [[r["id"], r["secret"], r["secret"]] for r in rows]
        kid = masterkey.key_id(self.old)
        for old_check, values in (("0" * 64, good), (have, good[:1]), (have, good + good[:1]),
                                  (have, [[good[0][0], good[1][1], good[0][2]], good[1]])):
            with self.assertRaisesRegex(ValueError, "changed since.*nothing was rotated"):
                actions.perform(conn, "masterkey.rotate", {"old_check": old_check, "check": "1" * 64, "key_id": kid,
                                                           "values": values}, actor="cli", via="cli")
        params = {"old_check": have, "check": "1" * 64, "key_id": "0" * 12, "values": good}
        with self.assertRaisesRegex(ValueError, "not under the new key"):
            actions.perform(conn, "masterkey.rotate", params, actor="cli", via="cli")
        for via in ("dashboard", "mcp", "runner"):
            with self.assertRaisesRegex(actions.Forbidden, "afclaude key rotate"):
                actions.perform(conn, "masterkey.rotate", dict(params, key_id=kid), actor="cli", via=via)
        self.assertEqual(self.check(), have)


class SealedColumns(Case):
    """masterkey's list of what is sealed, against the schema and the code that seals."""
    # columns whose name suggests a secret and that the master key does not seal
    NOT_SEALED = {
        ("machine_credentials", "token_sha256"), ("sessions", "token_sha256"),
    }

    def test_the_list_matches_the_schema(self):
        self.assertEqual(set(masterkey.SEALED_KINDS), set(store.SEALED_CREDENTIAL_KINDS))
        self.assertLessEqual(set(masterkey.SEALED_KINDS), set(store.CREDENTIAL_KINDS))
        with self.opened() as conn, store.transaction(conn):
            store.put_oidc_client_secret(conn, masterkey.seal(masterkey.OIDC_SECRET_PURPOSE, b"idp-secret"), "cli")
        columns = [(t, c[1]) for (t,) in self.query("SELECT name FROM sqlite_master WHERE type='table'")
                   for c in self.query(f"PRAGMA table_info({t})")]
        self.assertLessEqual(set(masterkey.SEALED_COLUMNS), set(columns))
        sealed_looking = [(t, c) for t, c in columns if re.search(r"secret|sealed|pepper|seed|cipher|encrypt", c)]
        self.assertEqual(sorted(set(sealed_looking) - self.NOT_SEALED), sorted(masterkey.SEALED_COLUMNS),
                         "a new column that looks secret: add it to masterkey.SEALED_COLUMNS and the rotation, "
                         "or to NOT_SEALED here")
        found = {(t, c) for t, c in columns
                 if self.query(f'SELECT 1 FROM {t} WHERE "{c}" LIKE \'v1:%:%:%\' LIMIT 1')}
        self.assertEqual(found, set(masterkey.SEALED_COLUMNS))

    def uses(self, *names):
        """{(file, the first capitalised or named purpose argument)} of every call of masterkey.<names> in the code, and
        every use that is no plain call (an alias, a from-import): the check below could not follow that one."""
        calls, odd = set(), []
        for folder, dirs, files in os.walk(HERE):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "data", "work")]
            for name in files:
                if not name.endswith(".py") or name.startswith("test_") or name == "masterkey.py":
                    continue
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    text = fh.read()
                if "masterkey" not in text:
                    continue
                tree, called = ast.parse(text), set()
                for n in ast.walk(tree):
                    if isinstance(n, ast.Call) and self.is_use(n.func, names):
                        called.add(n.func)
                        args = [ast.unparse(a).split(".")[-1] for a in n.args]
                        calls.add((name, args[1] if n.func.attr.endswith("_with") else args[0]))
                    elif (isinstance(n, ast.ImportFrom) and n.module == "masterkey"
                          or isinstance(n, ast.Import) and any(a.name == "masterkey" and a.asname for a in n.names)):
                        odd.append(f"{name}:{n.lineno}")
                odd += [f"{name}:{n.lineno}" for n in ast.walk(tree) if self.is_use(n, names) and n not in called]
        self.assertEqual(odd, [], "use masterkey.<function>(...) directly, so these tests see every use")
        return calls

    @staticmethod
    def is_use(node, names):
        return (isinstance(node, ast.Attribute) and node.attr in names and isinstance(node.value, ast.Name)
                and node.value.id == "masterkey")

    def test_every_sealing_call_uses_a_listed_purpose(self):
        self.assertEqual(self.uses("seal", "seal_with"),
                         {("credentials.py", "TOTP_PURPOSE"), ("credentials.py", "PEPPER_PURPOSE"), ("key_rotate.py", "purpose"),
                          ("key_rotate.py", "OIDC_SECRET_PURPOSE"),
                          ("oidc_login.py", "OIDC_SECRET_PURPOSE")},
                         "something new is sealed: list it in masterkey.SEALED_KINDS/SEALED_COLUMNS so a rotation "
                         "re-seals it")

    def test_every_keyed_hash_may_be_lost_in_a_rotation(self):
        """masterkey.mac values can't be made again under the new key: only what may start over uses it."""
        self.assertEqual(self.uses("mac"), {("credentials.py", "FAILURE_PURPOSE"),      # the sign-in rate limit's counters
                                            ("sessions.py", "PRE_PURPOSE")},            # a sign-in that is half way
                         "a new keyed hash: a rotation makes every stored one worthless; if that may not be, seal it")


class BeforeTheRotation(Case):
    """D-161: what was saved before a rotation restores complete, with its own key."""
    def test_a_bundle_restores_with_its_own_key(self):
        bundle = backup.create(os.path.join(self.tmp, "out"), self.db)["path"]
        key_rotate.rotate(self.db, "cli")
        into = os.path.join(self.tmp, "restored")
        backup.restore(bundle, into, actor="cli")
        self.assertEqual(self.filekey(into), self.old)
        self.assert_consistent(self.old, into)
        self.assert_login_works(into)
        os.environ[masterkey.ENV] = masterkey._b64(self.filekey())      # the new key in the env: refused, clearly
        with self.assertRaisesRegex(backup.BackupError, "hold different keys"):
            backup.restore(bundle, os.path.join(self.tmp, "restored-env"), actor="cli")
        del os.environ[masterkey.ENV]
        later = backup.create(os.path.join(self.tmp, "out2"), self.db)["path"]
        new = os.path.join(self.tmp, "restored-new")
        backup.restore(later, new, actor="cli")
        self.assertEqual(self.filekey(new), self.filekey())
        self.assert_login_works(new)

    def test_a_moment_before_the_rotation_from_a_later_bundle_is_refused(self):
        """restore --at: the bundle's key is the new one, the moment's database is on the old one."""
        before = os.path.join(self.tmp, "before.db")
        backup.snapshot(self.db, before)
        key_rotate.rotate(self.db, "cli")
        os.makedirs(self.path("wal-archive/generations"))
        with open(self.path("wal-archive/generations/x"), "w") as fh:
            fh.write("x")
        moment = datetime(2026, 12, 5, tzinfo=timezone.utc)
        with (mock.patch.object(wal_archive, "window", return_value=(moment, moment)),
              mock.patch.object(wal_archive, "restore_to", lambda archive, out, at=None: shutil.copy(before, out))):
            bundle = backup.create(os.path.join(self.tmp, "out"), self.db, with_archive=True)["path"]
        into = os.path.join(self.tmp, "restored")
        with mock.patch.object(wal_archive, "restore_to", lambda archive, out, at=None: shutil.copy(before, out)):
            with self.assertRaisesRegex(backup.BackupError, "does not match the restored.*made before it"):
                backup.restore(bundle, into, actor="cli", at=moment)
        self.assertEqual([f for f in os.listdir(into) if f in ("afclaude.db", "master.key")], [])

    def staged_rollback(self, rotate_first):
        """rollback.prepare on the database as it is before a rotation: (facts, work folder)."""
        before = os.path.join(self.tmp, "before.db")
        backup.snapshot(self.db, before)
        if rotate_first:
            key_rotate.rotate(self.db, "cli")
        at = datetime(2026, 12, 5, tzinfo=timezone.utc)
        picked = rollback.Pick(os.path.join(self.dir, "wal-archive"), at, at, at, False, None)
        work = os.path.join(self.tmp, "work")
        os.makedirs(work)
        with mock.patch.object(rollback, "pick", return_value=picked), \
                mock.patch.object(wal_archive, "restore_to", lambda archive, out, at=None: shutil.copy(before, out)):
            return rollback.prepare(self.db, at, work), work

    def test_a_rollback_across_the_rotation_is_refused(self):
        with self.assertRaisesRegex(rollback.RollbackError, "another master key.*bundle made before"):
            self.staged_rollback(rotate_first=True)
        self.assert_consistent(self.filekey())

    def test_a_rotation_between_a_rollback_s_checks_and_its_swap_is_caught(self):
        facts, work = self.staged_rollback(rotate_first=False)
        key_rotate.rotate(self.db, "cli")
        with self.assertRaisesRegex(rollback.RollbackError, "another master key"):
            rollback._maintenance(self.db, self.dir, work, facts, 0, "cli")
        self.assert_consistent(self.filekey())
        self.assert_login_works()

if __name__ == "__main__":
    unittest.main()
