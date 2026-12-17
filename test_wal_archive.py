#!/usr/bin/env python3
"""Offline tests for the WAL archive (wal_archive.py, phase 5c step B4 of docs/phase5c_plan.md; D-175; temp DBs).

Without the binary: the generated config, the settings, `wal_autocheckpoint = 0` in store.connect, the lag
and size checks (a fake archive listing, a real WAL), the failed-check counting (D-366: silent, then one alert + banner, never a pause), the
child's exit code and its missing binary. With the real Litestream binary (AFCLAUDE_LITESTREAM or `litestream`
on the PATH; skipped with that reason when absent): three writer processes and a restore to a moment between
two writes; Litestream killed, the WAL grown, the size check checkpoints, Litestream re-snapshots and the gap is
reported; `wal-status`. Everything runs in temp directories, and the only process signalled is a child this
test started."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import actions
import owner_text
import runner_jobs
import store
import wal_archive

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.environ.get(wal_archive.BIN_ENV) or shutil.which("litestream")
NEED_BIN = unittest.skipUnless(BIN and os.access(BIN, os.X_OK),
                               f"no Litestream binary: set {wal_archive.BIN_ENV} to one (the image has it)")
UTC = timezone.utc


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afclaude-wal-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "afclaude.db")
        self.archive = os.path.join(self.tmp, wal_archive.ARCHIVE_SUBDIR)
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)

    def env(self, **extra):
        return dict(os.environ, AFCLAUDE_DB=self.db, **({wal_archive.BIN_ENV: BIN} if BIN else {}), **extra)

    def rows(self, db, table="tasks"):
        c = sqlite3.connect(db)
        try:
            return sorted(r[0] for r in c.execute(f"SELECT title FROM {table}"))
        finally:
            c.close()


class Config(Base):
    def test_config_for_the_retention(self):
        text = wal_archive.config_text("/d/afclaude.db", "/d/wal-archive", 7)
        self.assertIn('- path: "/d/afclaude.db"', text)
        self.assertIn('path: "/d/wal-archive"', text)
        self.assertIn("interval: 84h", text)         # a snapshot per half window ...
        self.assertIn("retention: 252h", text)       # ... kept for the window and one more: the oldest is never younger than it
        self.assertIn("levels:\n  - interval: 5m\n", text)  # one level: every level repeats the whole window's changes
        self.assertIn(f"truncate-page-n: {wal_archive.TRUNCATE_PAGES}", text)
        self.assertIn("interval: 12h\n  retention: 36h", wal_archive.config_text("/d", "/a", 1))
        with self.assertRaises(ValueError):
            wal_archive.config_text("/d", "/a", 0)

    def test_settings(self):
        for key, default, lo, hi in (("db_wal_retention_days", 7, 1, 30), ("db_wal_max_mb", 128, 64, 4096),
                                     ("db_wal_archive_max_mb", 2048, 128, 1_048_576),
                                     ("db_wal_min_free_mb", 1024, 64, 1_048_576),
                                     ("db_wal_lag_alert_s", 120, 30, 3600)):
            self.assertEqual(actions.get_setting(self.conn, key), default)
            spec = actions.SETTINGS[key]
            self.assertEqual(spec.section, "storage")
            self.assertEqual(spec.bounds, (lo, hi))
            spec.check(lo)
            spec.check(hi)
            for bad in (lo - 1, hi + 1):
                with self.assertRaises(ValueError):
                    spec.check(bad)
        # Litestream truncates at 32 MB; the runner's limit is above it, always
        self.assertGreater(actions.SETTINGS["db_wal_max_mb"].bounds[0] * wal_archive.MB,
                           wal_archive.TRUNCATE_PAGES * 4096)

    def test_every_connection_leaves_the_checkpoints_to_litestream(self):
        self.assertEqual(self.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    @unittest.skipUnless(hasattr(sqlite3.Connection, "setconfig"), "Python 3.12+ (the container's)")
    def test_the_last_connection_to_close_leaves_the_wal(self):
        path = os.path.join(self.tmp, "close.db")
        c = store.connect(path, create=True)
        c.execute("INSERT INTO meta(key, value) VALUES ('k', 'v')")
        c.commit()
        c.close()                       # the last one: SQLite would checkpoint and delete the WAL
        self.assertGreater(os.path.getsize(path + "-wal"), 0)

    @unittest.skipUnless(hasattr(sqlite3.Connection, "setconfig"), "Python 3.12+ (the container's)")
    def test_the_entrypoints_migrate_leaves_the_wal_too(self):
        path = os.path.join(self.tmp, "migrate.db")
        c = store.connect(path, create=True)
        c.execute("INSERT INTO meta(key, value) VALUES ('k', 'v')")
        c.commit()
        c.close()
        size = os.path.getsize(path + "-wal")
        self.assertGreater(size, 0)
        store.migrate(path)                 # `store.py migrate`: a no-op on a current database, and the last to close
        self.assertEqual(os.path.getsize(path + "-wal"), size)

    def test_prepare_writes_a_private_config_and_archive_dir(self):
        with mock.patch.dict(os.environ, {wal_archive.BIN_ENV: sys.executable}), \
                mock.patch.object(store, "DB_PATH", self.db):
            binary, cfg, log = wal_archive.prepare()
        self.assertEqual(binary, sys.executable)
        self.assertEqual(stat.S_IMODE(os.stat(cfg).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.archive).st_mode), 0o700)
        with open(cfg, encoding="utf-8") as fh:
            self.assertIn(f'path: "{self.archive}"', fh.read())
        self.assertEqual(os.path.dirname(log), self.tmp)

    def test_missing_binary_is_an_error(self):
        with mock.patch.dict(os.environ, {wal_archive.BIN_ENV: os.path.join(self.tmp, "nope")}):
            with self.assertRaises(wal_archive.WalArchiveError) as cm:
                wal_archive.litestream_bin()
        self.assertIn("missing", cm.exception.subject)

    def test_child_becomes_the_binary_with_its_log_and_exit_code(self):
        fake = os.path.join(self.tmp, "fake-litestream")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho \"pid $$ args $*\"\necho 'boom: cannot open' >&2\nexit 3\n")
        os.chmod(fake, 0o700)
        env = dict(os.environ, AFCLAUDE_DB=self.db, **{wal_archive.BIN_ENV: fake})
        p = subprocess.run([sys.executable, os.path.join(HERE, "wal_archive.py"), "wal-run"], env=env,
                           capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(p.returncode, 3)                    # Litestream's own exit code: one process, no wrapper
        self.assertEqual(p.stderr, "")                       # its output is the log file
        with open(os.path.join(self.tmp, wal_archive.LOG_NAME), encoding="utf-8") as fh:
            log = fh.read()
        self.assertIn("boom: cannot open", log)
        self.assertIn("args replicate -config", log)
        with mock.patch.object(store, "DB_PATH", self.db):
            self.assertIn("boom", wal_archive.log_tail())    # what the runner's alert carries


class Checks(Base):
    """check(): the size and lag rules on a real WAL and a fake archive listing."""
    def setUp(self):
        super().setUp()
        self.now = datetime.now(UTC)

    pad = 0

    def write_wal(self, n=30, size=4000):
        for _ in range(n):
            Checks.pad += 1
            self.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (f"pad{Checks.pad}", "x" * size))
        self.conn.commit()

    def files(self, *created):
        return [{"level": 0, "min_txid": "1", "max_txid": "1", "size": 1, "created": c} for c in created]

    def check(self, files, **kw):
        with mock.patch.object(wal_archive, "ltx_files", return_value=files):
            return wal_archive.check(self.conn, self.now, db=self.db, archive=self.archive, **kw)

    def test_size_over_the_limit_checkpoints_and_reports_the_gap(self):
        self.write_wal(40)
        wal = self.db + "-wal"
        self.assertGreater(os.path.getsize(wal), 128 * 1024)
        with mock.patch.object(wal_archive, "MB", 1024):                  # the default 128 MB is now 128 KB
            with self.assertRaises(wal_archive.WalArchiveError) as cm:
                self.check([])
        self.assertIn("checkpointed it", cm.exception.subject)
        self.assertLess(os.path.getsize(wal), 64 * 1024)                   # TRUNCATE: back to a few frames (the gap's row)
        gap = actions.runner_state_get(self.conn)["wal"]["gap"]
        self.assertGreater(gap["wal_bytes"], 128 * 1024)
        self.assertEqual(gap["limit_bytes"], 128 * 1024)
        with mock.patch.object(wal_archive, "ltx_files", return_value=[]):
            self.assertEqual(wal_archive.status(self.conn, self.db, self.archive)["last_gap"], gap)

    def test_size_check_that_cannot_checkpoint_fails_too(self):
        self.write_wal(40)
        other = sqlite3.connect(self.db)
        self.addCleanup(other.close)
        other.execute("BEGIN")
        other.execute("SELECT count(*) FROM meta").fetchone()               # a reader at this point of the WAL
        self.write_wal(5)
        self.conn.execute("PRAGMA busy_timeout=0")
        with mock.patch.object(wal_archive, "MB", 1024):
            with self.assertRaises(wal_archive.WalArchiveError) as cm:
                self.check([])
        self.assertIn("could not be checkpointed", cm.exception.subject)
        self.assertNotIn("wal", actions.runner_state_get(self.conn))        # no gap: nothing was checkpointed

    def test_in_step_archive_is_fine(self):
        self.write_wal(3, 100)
        written = datetime.fromtimestamp(os.path.getmtime(self.db + "-wal"), UTC)
        res = self.check(self.files(written - timedelta(hours=3), written + timedelta(seconds=1)))
        self.assertEqual(res["lag_s"], 0)
        res = self.check(self.files(written.replace(microsecond=0)))        # stamped to the second, 0.x s "older"
        self.assertEqual(res["lag_s"], 0)

    def test_a_change_the_archive_lacks_is_lag_past_the_setting(self):
        self.write_wal(3, 100)
        written = datetime.fromtimestamp(os.path.getmtime(self.db + "-wal"), UTC)
        old = self.files(written - timedelta(minutes=10))
        self.now = written + timedelta(seconds=100)                         # waiting 100 s: under 120
        self.assertAlmostEqual(self.check(old)["lag_s"], 100, delta=0.1)
        self.now = written + timedelta(seconds=130)
        with self.assertRaises(wal_archive.WalArchiveError) as cm:
            self.check(old)
        self.assertIn("lags behind", cm.exception.subject)
        actions.perform(self.conn, "setting.set", {"key": "db_wal_lag_alert_s", "value": 300}, actor="cli", via="cli")
        self.assertAlmostEqual(self.check(old)["lag_s"], 130, delta=0.1)                     # the limit is the setting

    def test_no_lag_alert_in_the_boot_grace_of_a_deploy(self):
        self.write_wal(3, 100)
        written = datetime.fromtimestamp(os.path.getmtime(self.db + "-wal"), UTC)
        old = self.files(written - timedelta(minutes=10))
        self.now = written + timedelta(seconds=400)
        actions.runner_state_put(self.conn, {"boot": {"started_at": (self.now - timedelta(minutes=2)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ")}}, actor=actions.RUNNER_ACTOR, via="runner")
        self.assertEqual(self.check(old)["lag_s"], 0)        # the new Litestream is still starting (snapshot)
        self.now += timedelta(minutes=10)                    # grace over: the same state alerts
        with self.assertRaises(wal_archive.WalArchiveError) as cm:
            self.check(old)
        self.assertIn("lags behind", cm.exception.subject)

    def test_an_archive_over_its_budget_fails(self):
        os.makedirs(self.archive)
        actions.perform(self.conn, "setting.set", {"key": "db_wal_archive_max_mb", "value": 128}, actor="cli", via="cli")
        with mock.patch.object(wal_archive, "_dir_size", return_value=(127 * wal_archive.MB, 3)):
            self.assertEqual(self.check(self.files(self.now))["lag_s"], 0)     # 127 MB of 128
        with mock.patch.object(wal_archive, "_dir_size", return_value=(129 * wal_archive.MB, 3)):
            with self.assertRaises(wal_archive.WalArchiveError) as cm:
                self.check(self.files(self.now))
        self.assertIn("over its size limit", cm.exception.subject)
        self.assertIn("db_wal_archive_max_mb", cm.exception.detail)

    def test_a_nearly_full_volume_fails(self):
        usage = shutil.disk_usage(self.tmp)._replace(free=100 * wal_archive.MB)
        with mock.patch.object(wal_archive.shutil, "disk_usage", return_value=usage):
            with self.assertRaises(wal_archive.WalArchiveError) as cm:
                self.check(self.files(self.now))
        self.assertIn("nearly full", cm.exception.subject)
        self.assertIn("100 MB free", cm.exception.detail)
        usage = usage._replace(free=5000 * wal_archive.MB)
        with mock.patch.object(wal_archive.shutil, "disk_usage", return_value=usage):
            self.assertEqual(self.check(self.files(self.now))["lag_s"], 0)

    def test_an_idle_database_has_no_lag(self):
        self.write_wal(3, 100)
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")                # no frame left in the WAL
        self.now += timedelta(days=2)
        self.assertEqual(self.check(self.files(self.now - timedelta(days=2)))["lag_s"], 0)

    def test_a_file_litestream_deletes_during_the_walk_is_skipped(self):
        os.makedirs(self.archive)
        for n in ("a", "b", "c"):
            with open(os.path.join(self.archive, n), "wb") as fh:
                fh.write(b"x" * 10)
        real = os.path.getsize

        def gone_b(path):
            if path.endswith("b"):
                raise FileNotFoundError(path)
            return real(path)
        with mock.patch.object(wal_archive.os.path, "getsize", gone_b):
            self.assertEqual(wal_archive._dir_size(self.archive), (20, 2))

    def test_an_empty_archive_after_the_boot_grace_fails(self):
        actions.runner_state_put(self.conn, {"boot": {"started_at": (self.now - timedelta(minutes=1)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ")}}, actor=actions.RUNNER_ACTOR, via="runner")
        self.assertEqual(self.check([])["newest"], None)                     # just booted: Litestream is starting
        self.now += timedelta(minutes=10)
        with self.assertRaises(wal_archive.WalArchiveError) as cm:
            self.check([])
        self.assertIn("is empty", cm.exception.subject)


class FailedChecks(Base):
    """D-366: a failed check of the continuous backup is logged and counted; the owner hears of it (one alert and
    the red banner, source `wal_archive`) only after db_wal_alert_after_checks in a row, and automation is never
    paused; the next good check clears the banner and the count."""
    def setUp(self):
        super().setUp()
        p = mock.patch.object(store, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)
        self.alerts = []
        p = mock.patch.object(wal_archive.failstop, "_notify", lambda subj, body: self.alerts.append((subj, body)))
        p.start()
        self.addCleanup(p.stop)
        self.bad = wal_archive.WalArchiveError("the WAL archive lags behind the database", "waited 300 s")
        self.ok = {"wal_bytes": 0, "lag_s": 0.0, "newest": None, "judged": True}

    def run_check(self, result):
        """check_job() with check() giving `result` (an exception to raise, or the result dict)."""
        err = isinstance(result, Exception)
        with mock.patch.object(wal_archive, "check", side_effect=result if err else None, return_value=result), \
                mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            if err:
                with self.assertRaises(runner_jobs.Reported):       # dealt with here: the runner adds no alert
                    wal_archive.check_job()
                return None
            return wal_archive.check_job()

    def problems(self):
        return store.backup_problem_rows(self.conn)

    def count(self):
        return int(wal_archive._fail_state(self.conn).get("failures") or 0)

    def test_setting_default_and_bounds(self):
        spec = actions.SETTINGS["db_wal_alert_after_checks"]
        self.assertEqual((actions.get_setting(self.conn, "db_wal_alert_after_checks"), spec.bounds, spec.section),
                         (3, (1, 60), "storage"))
        self.assertIn("D-366", spec.doc)

    def test_a_single_failed_check_shows_nothing_to_the_owner(self):
        self.run_check(self.bad)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.problems(), [])
        self.assertFalse(failstop_paused())
        self.assertEqual(self.count(), 1)

    def test_several_in_a_row_alert_once_set_the_banner_and_never_pause(self):
        for _ in range(2):
            self.run_check(self.bad)
        self.assertEqual((self.alerts, self.problems()), ([], []))
        self.run_check(self.bad)                                              # the third
        self.assertEqual([a[0] for a in self.alerts], [wal_archive.FAIL_SUBJECT])    # no "STOPPED": not a pause
        (row,) = self.problems()
        self.assertEqual((row["source"], row["kind"], row["cause"], row["failures"]), ("wal_archive", "wal", "other", 3))
        self.assertEqual(row["since"], wal_archive._fail_state(self.conn)["since"])    # the streak's first failure
        self.assertIn("lags behind", row["detail"])
        for _ in range(3):
            self.run_check(self.bad)                                          # more failures: no second alert
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.problems()[0]["failures"], 6)
        self.assertEqual(self.count(), 6)
        self.assertFalse(failstop_paused())

    def test_a_good_check_clears_the_banner_and_the_count(self):
        for _ in range(3):
            self.run_check(self.bad)
        self.assertEqual(len(self.problems()), 1)
        line = self.run_check(self.ok)
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.count(), 0)
        self.assertIn("ok again after 3", line)
        for _ in range(2):                                                     # the count started over
            self.run_check(self.bad)
        self.assertEqual((len(self.alerts), self.problems()), (1, []))
        self.run_check(self.bad)
        self.assertEqual(len(self.alerts), 2)                                  # a new run of failures: a new alert
        self.assertEqual(len(self.problems()), 1)

    def test_a_good_check_in_between_resets_the_count(self):
        for _ in range(2):
            self.run_check(self.bad)
        self.run_check(self.ok)
        for _ in range(2):
            self.run_check(self.bad)
        self.assertEqual((self.alerts, self.problems()), ([], []))

    def test_the_setting_is_respected(self):
        actions.perform(self.conn, "setting.set", {"key": "db_wal_alert_after_checks", "value": 5}, actor="cli", via="cli")
        for _ in range(4):
            self.run_check(self.bad)
        self.assertEqual((self.alerts, self.problems()), ([], []))
        self.run_check(self.bad)
        self.assertEqual((len(self.alerts), len(self.problems())), (1, 1))
        self.run_check(self.ok)
        actions.perform(self.conn, "setting.set", {"key": "db_wal_alert_after_checks", "value": 1}, actor="cli", via="cli")
        self.run_check(self.bad)                                              # 1: told at once
        self.assertEqual((len(self.alerts), len(self.problems())), (2, 1))

    def test_a_full_disk_is_worded_for_freeing_space(self):
        disk = wal_archive.WalArchiveError(wal_archive.DISK_SUBJECT, "10 MB free")
        for _ in range(3):
            self.run_check(disk)
        self.assertEqual(self.problems()[0]["cause"], "disk")
        self.assertIn("free some disk space", owner_text.backup_banner("wal", "disk")["text"])
        self.assertEqual(wal_archive.problem_cause(wal_archive.WalArchiveError(wal_archive.ARCHIVE_SIZE_SUBJECT)), "disk")

    def test_the_banner_and_the_alert_are_plain_words(self):
        b = owner_text.backup_banner("wal", "other")
        self.assertIn("continuous backup", b["title"])
        for text in (b["title"], b["text"], owner_text.backup_banner("wal", "disk")["text"],
                     owner_text.for_subject(wal_archive.FAIL_SUBJECT)):
            self.assertNotRegex(text, r"WAL|Litestream|python3|D-\d|`")
        self.assertIsNotNone(owner_text.matched(wal_archive.FAIL_SUBJECT))

    def test_a_banner_that_cannot_be_set_is_alerted_not_swallowed(self):
        with mock.patch.object(wal_archive.backup, "set_problem", side_effect=OSError("no")):
            for _ in range(6):
                self.run_check(self.bad)
        subjects = [a[0] for a in self.alerts]
        self.assertEqual(subjects.count(wal_archive.backup.NO_STATE_SUBJECT), 1)     # once per streak, not per minute
        self.assertEqual(subjects.count(wal_archive.FAIL_SUBJECT), 1)
        self.assertFalse(failstop_paused())

    def boot(self, minutes_ago):
        actions.runner_state_put(self.conn, {"boot": {"started_at": (datetime.now(UTC) - timedelta(minutes=minutes_ago)
                                                                      ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")}},
                                 actor=actions.RUNNER_ACTOR, via="runner")

    def test_a_check_the_boot_grace_skipped_is_not_a_good_check(self):
        """A runner restart during an outage must not clear the banner, the count or the one alert."""
        for _ in range(3):
            self.run_check(self.bad)
        before = (self.problems(), wal_archive._fail_state(self.conn))
        self.boot(1)
        with mock.patch.object(wal_archive, "ltx_files", return_value=[]), mock.patch("sys.stdout"):
            line = wal_archive.check_job()                      # inside the grace: an empty archive is not judged
        self.assertIn("not judged", line)
        self.assertEqual((self.problems(), wal_archive._fail_state(self.conn)), before)
        self.assertEqual(len(self.alerts), 1)
        self.boot(10)                                           # after the grace the same state is judged: a failure
        with mock.patch.object(wal_archive, "ltx_files", return_value=[]), mock.patch("sys.stderr"):
            with self.assertRaises(runner_jobs.Reported):
                wal_archive.check_job()
        self.assertEqual((self.count(), len(self.alerts)), (4, 1))
        self.assertEqual(self.problems()[0]["since"], before[0][0]["since"])

    def test_a_real_failed_check_counts_through_the_job(self):
        with mock.patch.object(wal_archive, "ltx_files", return_value=[]), \
                mock.patch.object(wal_archive, "datetime") as dt, mock.patch("sys.stderr"):
            dt.now.return_value = datetime.now(UTC) + timedelta(hours=1)
            with self.assertRaises(runner_jobs.Reported):
                wal_archive.check_job()                                        # an empty archive, long after the boot
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.alerts, [])
        self.assertEqual(wal_archive.status(self.conn, self.db, self.archive)["failed_checks_in_a_row"], 1)


def failstop_paused():
    return bool(wal_archive.failstop.paused().get("paused"))


class PruneKept(Base):
    """D-175 / D-349 / docs/phase5c_b6_plan.md §5: kept archives age out with the retention; only their windows matter
    here, so `window` is made up (the directories are real)."""
    NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        self.windows = {}
        p = mock.patch.object(wal_archive, "window", lambda d: self.windows[os.path.basename(d)])
        p.start()
        self.addCleanup(p.stop)

    def kept(self, name, newest_days_ago):
        os.makedirs(os.path.join(self.tmp, name, "0000"))
        with open(os.path.join(self.tmp, name, "0000", "f.ltx"), "wb") as fh:
            fh.write(b"x" * 10)
        hi = self.NOW - timedelta(days=newest_days_ago)
        self.windows[name] = (hi - timedelta(days=3), hi)

    def names(self):
        return sorted(n for n in os.listdir(self.tmp) if n.startswith("wal-archive"))

    def test_a_kept_archive_past_the_retention_is_removed_one_inside_it_stays(self):
        self.kept("wal-archive.moved-20261201T000000Z", 8)
        self.kept("wal-archive.before-20261205T000000Z", 6.9)
        self.kept("wal-archive.restored-20261110T000000Z", 40)
        os.makedirs(self.archive)                                 # the active archive is never touched
        os.makedirs(os.path.join(self.tmp, "wal-archive.notes"))  # nor a directory that is not a kept lineage
        self.assertEqual(wal_archive.prune_kept(self.tmp, self.NOW, 7),
                         ["wal-archive.moved-20261201T000000Z", "wal-archive.restored-20261110T000000Z"])
        self.assertEqual(self.names(), ["wal-archive", "wal-archive.before-20261205T000000Z", "wal-archive.notes"])
        self.assertEqual(wal_archive.prune_kept(self.tmp, self.NOW, 7), [])

    def test_the_exact_cutoff_keeps_the_archive_and_one_second_before_it_removes_it(self):
        self.kept("wal-archive.before-20261201T000000Z", 7)                  # newest == now - 7 days
        self.assertEqual(wal_archive.prune_kept(self.tmp, self.NOW, 7), [])
        self.assertEqual(wal_archive.prune_kept(self.tmp, self.NOW + timedelta(seconds=1), 7),
                         ["wal-archive.before-20261201T000000Z"])

    def test_an_out_of_range_retention_removes_nothing(self):
        self.kept("wal-archive.moved-20261101T000000Z", 40)
        for bad in (0, -3, 31, 7.5, "7", True, None):
            with self.assertRaisesRegex(wal_archive.WalArchiveError, "retention is out of range"):
                wal_archive.prune_kept(self.tmp, self.NOW, bad)
        self.assertEqual(self.names(), ["wal-archive.moved-20261101T000000Z"])

    def test_a_removal_that_fails_is_an_error_naming_the_archive(self):
        self.kept("wal-archive.moved-20261201T000000Z", 8)
        with mock.patch.object(wal_archive.shutil, "rmtree", side_effect=PermissionError("read-only")):
            with self.assertRaisesRegex(wal_archive.WalArchiveError, "moved-20261201T000000Z could not be removed.*read-only"):
                wal_archive.prune_kept(self.tmp, self.NOW, 7)
        self.assertEqual(self.names(), ["wal-archive.moved-20261201T000000Z"])

    def test_a_kept_archive_that_cannot_be_read_is_an_error_and_is_not_removed(self):
        os.makedirs(os.path.join(self.tmp, "wal-archive.before-20261201T000000Z"))
        self.windows = {}
        def broken(d):
            raise wal_archive.WalArchiveError("the WAL archive holds no snapshot", "nothing")
        with mock.patch.object(wal_archive, "window", broken):
            with self.assertRaisesRegex(wal_archive.WalArchiveError, "before-20261201T000000Z can't be read"):
                wal_archive.prune_kept(self.tmp, self.NOW, 7)
        self.assertEqual(self.names(), ["wal-archive.before-20261201T000000Z"])

    def test_status_lists_the_kept_archives_with_size_and_window(self):
        self.kept("wal-archive.moved-20261201T000000Z", 8)
        self.kept("wal-archive.before-20261205T000000Z", 6)
        res = wal_archive.status(self.conn, self.db, self.archive)
        self.assertEqual([(k["name"], k["bytes"], k["files"], k["newest"]) for k in res["kept"]],
                         [("wal-archive.before-20261205T000000Z", 10, 1, "2026-12-14T12:00:00Z"),
                          ("wal-archive.moved-20261201T000000Z", 10, 1, "2026-12-12T12:00:00Z")])
        self.assertEqual(res["kept"][0]["oldest"], "2026-12-11T12:00:00Z")


class PruneInTheCheck(Base):
    """check_job prunes after the checks; a removal that fails is a failed check (D-366 counting, no pause)."""
    def setUp(self):
        super().setUp()
        self.alerts = []
        for target, new in ((store, mock.patch.object(store, "DB_PATH", self.db)),
                            (wal_archive.failstop, mock.patch.object(wal_archive.failstop, "_notify",
                                                                     lambda subj, body: self.alerts.append((subj, body)))),
                            (wal_archive, mock.patch.object(wal_archive, "check",
                                                            return_value={"wal_bytes": 0, "lag_s": 0.0, "newest": None,
                                                                          "judged": True}))):
            new.start()
            self.addCleanup(new.stop)

    def count(self):
        return int(wal_archive._fail_state(self.conn).get("failures") or 0)

    def test_the_job_removes_old_kept_archives_and_says_so(self):
        os.makedirs(os.path.join(self.tmp, "wal-archive.before-20261201T000000Z"))
        old = datetime.now(timezone.utc) - timedelta(days=30)
        with mock.patch.object(wal_archive, "window", return_value=(old - timedelta(days=3), old)), \
                mock.patch("sys.stdout"):
            line = wal_archive.check_job()
        self.assertIn("removed kept undo history past the retention: wal-archive.before-20261201T000000Z", line)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "wal-archive.before-20261201T000000Z")))
        self.assertEqual(self.count(), 0)

    def test_a_failing_removal_is_a_failed_check_and_never_pauses(self):
        os.makedirs(os.path.join(self.tmp, "wal-archive.before-20261201T000000Z"))
        old = datetime.now(timezone.utc) - timedelta(days=30)
        with mock.patch.object(wal_archive, "window", return_value=(old - timedelta(days=3), old)), \
                mock.patch.object(wal_archive.shutil, "rmtree", side_effect=OSError("busy")), \
                mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            for _ in range(3):
                with self.assertRaises(runner_jobs.Reported):
                    wal_archive.check_job()
        self.assertEqual(self.count(), 3)
        self.assertEqual([a[0] for a in self.alerts], [wal_archive.FAIL_SUBJECT])      # D-366: after several in a row
        self.assertFalse(failstop_paused())


class PruneHourly(Base):
    """prune_due: the kept lineages are listed at most once per PRUNE_EVERY (L4), a failed pass is not stamped (R3)."""
    NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    def run_due(self, now):
        with mock.patch.object(store, "DB_PATH", self.db), mock.patch.object(wal_archive, "prune_kept",
                                                                              return_value=[]) as pk:
            wal_archive.prune_due(self.conn, now)
        return pk

    def test_the_second_pass_inside_the_hour_does_not_list_the_lineages_again(self):
        self.assertEqual(self.run_due(self.NOW).call_count, 1)
        self.assertEqual(self.run_due(self.NOW + timedelta(minutes=59)).call_count, 0)
        self.assertEqual(self.run_due(self.NOW + timedelta(hours=1)).call_count, 1)
        self.assertEqual(self.run_due(self.NOW + timedelta(hours=1, minutes=30)).call_count, 0)    # stamped again at +1 h

    def test_a_failed_pass_is_not_stamped_and_runs_again_at_once(self):
        with mock.patch.object(store, "DB_PATH", self.db), \
                mock.patch.object(wal_archive, "prune_kept", side_effect=wal_archive.WalArchiveError("busy", "x")):
            with self.assertRaises(wal_archive.WalArchiveError):
                wal_archive.prune_due(self.conn, self.NOW)
        self.assertIsNone(actions.runner_state_get(self.conn).get(wal_archive.PRUNED_STATE))
        self.assertEqual(self.run_due(self.NOW + timedelta(seconds=5)).call_count, 1)

    def test_an_unreadable_stamp_means_never_pruned(self):
        actions.runner_state_put(self.conn, {wal_archive.PRUNED_STATE: "garbage"}, actor=wal_archive.ACTOR, via="runner")
        self.assertEqual(self.run_due(self.NOW).call_count, 1)
        self.assertEqual(actions.runner_state_get(self.conn)[wal_archive.PRUNED_STATE], wal_archive._iso(self.NOW))

    def test_a_retention_that_is_not_a_number_is_a_counted_failed_check(self):
        alerts = []
        store.put_setting(self.conn, "db_wal_retention_days", "abc")
        self.conn.commit()
        with mock.patch.object(store, "DB_PATH", self.db), \
                mock.patch.object(wal_archive.failstop, "_notify", lambda subj, body: alerts.append(subj)), \
                mock.patch.object(wal_archive, "check", return_value={"wal_bytes": 0, "lag_s": 0.0, "newest": None,
                                                                      "judged": True}), \
                mock.patch.object(wal_archive, "prune_kept") as pk, mock.patch("sys.stderr"):
            with self.assertRaises(runner_jobs.Reported):
                wal_archive.check_job()
        pk.assert_not_called()
        self.assertEqual(int(wal_archive._fail_state(self.conn).get("failures") or 0), 1)


    def test_a_bool_or_a_value_that_is_not_an_int_is_a_failed_check_and_removes_nothing(self):
        for bad in (True, False, 7.5, [7], "7"):
            store.put_setting(self.conn, "db_wal_retention_days", bad)
            self.conn.commit()
            with mock.patch.object(wal_archive, "prune_kept") as pk, self.assertRaisesRegex(
                    wal_archive.WalArchiveError, "retention is not a number"):
                wal_archive.prune_due(self.conn, self.NOW)
            pk.assert_not_called()

    def test_saved_text_that_is_not_json_is_a_failed_check(self):
        self.conn.execute("INSERT OR REPLACE INTO settings(key, value, version, updated_at, updated_by) VALUES "
                          "('db_wal_retention_days', '{oops', 1, '2026-12-17T00:00:00.000Z', 'test')")
        self.conn.commit()
        with mock.patch.object(wal_archive, "prune_kept") as pk, self.assertRaisesRegex(
                wal_archive.WalArchiveError, "can't be read.*not valid JSON"):
            wal_archive.prune_due(self.conn, self.NOW)
        pk.assert_not_called()

    def test_a_stamp_in_the_future_counts_as_due(self):
        actions.runner_state_put(self.conn, {wal_archive.PRUNED_STATE: wal_archive._iso(self.NOW + timedelta(days=3))},
                                 actor=wal_archive.ACTOR, via="runner")
        self.assertEqual(self.run_due(self.NOW).call_count, 1)
        self.assertEqual(actions.runner_state_get(self.conn)[wal_archive.PRUNED_STATE], wal_archive._iso(self.NOW))


class DiesWithParent(unittest.TestCase):
    """spawn_child (the catch-up's Litestream) is killed with its parent, not left running on a fenced database."""
    PARENT = (
        "import os, sys, time\n"
        "import wal_archive\n"
        "p = wal_archive.spawn_child(['sleep', '60'], os.open(os.devnull, os.O_WRONLY))\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(60)\n")

    @staticmethod
    def gone(pid):
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] == "Z"      # a zombie (nobody reaps it here) is gone too
        except FileNotFoundError:
            return True

    def test_sigkill_of_the_parent_ends_the_child(self):
        parent = subprocess.Popen([sys.executable, "-c", self.PARENT], cwd=os.path.dirname(os.path.abspath(__file__)),
                                  stdout=subprocess.PIPE, text=True)
        child = 0
        try:
            child = int(parent.stdout.readline())
            self.assertFalse(self.gone(child))
            parent.kill()                                    # the real parent of the test process itself, a small Python
            parent.wait()
            deadline = time.monotonic() + 10
            while not self.gone(child) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(self.gone(child), "the child outlived its killed parent")
        finally:
            parent.stdout.close()
            if child and not self.gone(child):
                os.kill(child, 9)                            # only the pid this test started and just saw

    def test_a_parent_that_is_not_the_caller_makes_the_child_exit(self):
        prctl = mock.Mock(return_value=0)                             # the real prctl is never called on this process
        with mock.patch("os._exit", side_effect=SystemExit) as ex:
            with self.assertRaises(SystemExit):
                wal_archive._die_with_parent(os.getpid() + 1, prctl)  # the parent it was started by is not this one
        ex.assert_called_once_with(127)
        prctl.assert_called_once_with(wal_archive.PR_SET_PDEATHSIG, wal_archive.signal.SIGKILL, 0, 0, 0)


class RelativeArchivePath(Base):
    def test_a_missing_archive_directory_is_a_clear_error_naming_the_resolved_path(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)
        for call in (lambda: wal_archive.window("no-such-archive"),
                     lambda: wal_archive.restore_to("no-such-archive", os.path.join(self.tmp, "out.db"))):
            with self.assertRaises(wal_archive.WalArchiveError) as cm:
                call()
            self.assertIn(os.path.join(os.path.realpath(self.tmp), "no-such-archive"), str(cm.exception.args) + str(cm.exception))
            self.assertNotIn("no snapshot", str(cm.exception))


@NEED_BIN
class Replication(Base):
    """The real binary: a child run as the runner runs it, writers in their own processes."""
    def setUp(self):
        super().setUp()
        self.child = None
        self.addCleanup(self.stop)

    def start(self):
        self.child = subprocess.Popen([sys.executable, os.path.join(HERE, "wal_archive.py"), "wal-run"],
                                      env=self.env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
        self.wait_for(lambda: any(f["level"] == wal_archive.SNAPSHOT_LEVEL for f in self.ltx()),
                      "the first snapshot")

    def stop(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()                               # our own child (SIGTERM: a final sync, then exit)
            try:
                self.child.wait(30)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.child = None

    def ltx(self):
        return wal_archive.ltx_files(self.archive)

    def wait_for(self, cond, what, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return
            time.sleep(0.3)
        log = ""
        try:
            log = open(os.path.join(self.tmp, wal_archive.LOG_NAME), encoding="utf-8").read()[-1500:]
        except OSError:
            pass
        self.fail(f"timed out waiting for {what}\n{log}")

    def writers(self, prefix, n=3):
        """n writer processes at once, each inserting one task through the real store/actions path."""
        code = ("import sys, actions, store\n"
                "c = store.connect()\n"
                "actions.perform(c, 'task.add', {'title': sys.argv[1], 'project': 'P'}, actor='cli', via='cli')\n"
                "c.close()\n")
        procs = [subprocess.Popen([sys.executable, "-c", code, f"{prefix}{i}"], cwd=HERE, env=self.env())
                 for i in range(n)]
        for p in procs:
            self.assertEqual(p.wait(60), 0)

    def restore(self, out, timestamp=None):
        cmd = [BIN, "restore", "-o", out]
        if timestamp:
            cmd += ["-timestamp", timestamp]
        subprocess.run(cmd + [f"file://{self.archive}"], check=True, capture_output=True, timeout=60)

    def synced(self):
        """Wait until the archive holds every change committed so far (the lag check's own rule)."""
        def done():
            written = datetime.fromtimestamp(os.path.getmtime(self.db + "-wal"), UTC)
            return max(f["created"] for f in self.ltx()) + wal_archive.SYNC_SLACK >= written
        self.wait_for(done, "the archive to catch up")

    def test_a_relative_archive_path_works_like_the_absolute_one(self):
        self.start()
        self.writers("early-")
        self.synced()
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)
        rel = wal_archive.ARCHIVE_SUBDIR
        self.assertEqual(wal_archive.window(rel), wal_archive.window(self.archive))
        wal_archive.restore_to(rel, "rel.db")
        wal_archive.restore_to(self.archive, os.path.join(self.tmp, "abs.db"))
        self.assertEqual(self.rows(os.path.join(self.tmp, "rel.db")), self.rows(os.path.join(self.tmp, "abs.db")))

    def test_restore_to_a_moment_between_two_writes(self):
        self.start()
        self.writers("early-")
        self.synced()
        time.sleep(2.2)
        moment = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        time.sleep(2.2)
        self.writers("late-")
        self.synced()
        self.restore(os.path.join(self.tmp, "at.db"), moment)
        self.restore(os.path.join(self.tmp, "latest.db"))
        early = [f"early-{i}" for i in range(3)]
        late = [f"late-{i}" for i in range(3)]
        at = self.rows(os.path.join(self.tmp, "at.db"))
        self.assertEqual([t for t in at if t.startswith("early-")], early)          # exactly the earlier state
        self.assertEqual([t for t in at if t.startswith("late-")], [])
        self.assertEqual(self.rows(os.path.join(self.tmp, "latest.db")), self.rows(self.db))
        self.assertTrue(set(early + late) <= set(self.rows(os.path.join(self.tmp, "latest.db"))))
        c = sqlite3.connect(os.path.join(self.tmp, "at.db"))
        try:
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            c.close()

    @unittest.skipUnless(hasattr(sqlite3.Connection, "setconfig"), "Python 3.12+ (the container's)")
    def test_a_write_while_litestream_is_down_costs_no_full_copy(self):
        """The runner's stop and the entrypoint's migrate write while Litestream is not running; the closing of that
        last connection must not delete the WAL (Litestream would write the whole database again at its start)."""
        for i in range(6):
            self.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (f"big{i}", os.urandom(300_000).hex()))
        self.conn.commit()
        self.start()
        self.synced()
        self.conn.close()
        self.stop()
        known = {(f["min_txid"], f["max_txid"]) for f in self.ltx() if f["level"] == 0}
        db_bytes = os.path.getsize(self.db)
        self.assertGreater(db_bytes, 3_000_000)
        c = store.connect(self.db)
        c.execute("INSERT INTO meta(key, value) VALUES ('while-down', 'x')")
        c.commit()
        c.close()                                                            # the last connection to close
        self.start()
        self.wait_for(lambda: any((f["min_txid"], f["max_txid"]) not in known for f in self.ltx() if f["level"] == 0),
                      "the write's change in the archive")
        new = [f for f in self.ltx() if f["level"] == 0 and (f["min_txid"], f["max_txid"]) not in known]
        self.assertLess(max(f["size"] for f in new), db_bytes // 4)          # a page set, not a second copy

    def test_status_names_the_archive_and_its_oldest_moment(self):
        self.start()
        self.writers("s-")
        self.synced()
        with mock.patch.object(store, "DB_PATH", self.db):
            st = wal_archive.status(self.conn, self.db, self.archive)
        self.assertGreater(st["archive_bytes"], 0)
        self.assertGreaterEqual(st["snapshots"], 1)
        self.assertLessEqual(st["oldest_restorable"], st["newest_replicated"])
        self.assertEqual(st["retention_days"], 7)
        self.assertIsNone(st["last_gap"])
        self.assertGreater(st["wal_bytes"], 0)
        out = subprocess.run([sys.executable, os.path.join(HERE, "backup.py"), "wal-status"], env=self.env(),
                             capture_output=True, text=True, timeout=60, check=True).stdout
        self.assertEqual(json.loads(out)["snapshots"], st["snapshots"])

    def test_the_check_passes_on_a_real_archive_in_step(self):
        """The `litestream ltx` output format the parser reads, and the lag rule, against the real binary."""
        self.start()
        self.writers("c-")
        self.synced()
        with mock.patch.object(store, "DB_PATH", self.db):
            res = wal_archive.check(self.conn, db=self.db, archive=self.archive)
        self.assertTrue(res["judged"])
        self.assertIsNotNone(res["newest"])
        self.assertEqual(res["lag_s"], 0)

    def test_litestream_down_the_wal_grows_the_check_checkpoints_and_the_gap_is_reported(self):
        self.start()
        self.writers("before-")
        self.synced()
        time.sleep(2.2)
        before = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        time.sleep(1.2)
        self.stop()                                                          # Litestream gone: nobody checkpoints
        big = store.connect(self.db)
        try:
            for i in range(60):
                big.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (f"pad{i}", "x" * 3000))
                big.commit()
            actions.perform(big, "task.add", {"title": "during-gap", "project": "P"}, actor="cli", via="cli")
            wal = os.path.getsize(self.db + "-wal")
            self.assertGreater(wal, 128 * 1024)                               # autocheckpoint 0: it only grows
            with mock.patch.object(wal_archive, "MB", 1024), mock.patch.object(wal_archive, "ltx_files", return_value=[]):
                with self.assertRaises(wal_archive.WalArchiveError) as cm:
                    wal_archive.check(big, db=self.db, archive=self.archive)
            self.assertIn("checkpointed it", cm.exception.subject)
            self.assertLess(os.path.getsize(self.db + "-wal"), 64 * 1024)
            self.assertIn("gap", actions.runner_state_get(big)["wal"])
            actions.perform(big, "task.add", {"title": "after-gap", "project": "P"}, actor="cli", via="cli")
        finally:
            big.close()
        self.start()                                                         # it finds the broken WAL: a new snapshot
        self.synced()
        self.restore(os.path.join(self.tmp, "latest.db"))
        self.assertEqual(self.rows(os.path.join(self.tmp, "latest.db")), self.rows(self.db))   # incl. the gap's rows
        self.restore(os.path.join(self.tmp, "old.db"), before)                # before the gap: still exact
        old = self.rows(os.path.join(self.tmp, "old.db"))
        self.assertIn("before-0", old)
        self.assertNotIn("during-gap", old)
        with mock.patch.object(store, "DB_PATH", self.db):
            self.assertIsNotNone(wal_archive.status(self.conn, self.db, self.archive)["last_gap"])


if __name__ == "__main__":
    unittest.main()
