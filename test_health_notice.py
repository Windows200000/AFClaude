#!/usr/bin/env python3
"""Tests for health_notice.py (D-717): failing health checks reach AFClaude's task-manager. Temp DBs only.

    python3 -m unittest test_health_notice
"""
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import health_notice  # noqa: E402
import permissions  # noqa: E402
import store  # noqa: E402
from test_proposals import Proposals  # noqa: E402

spec = importlib.util.spec_from_file_location("delegation_reminder", os.path.join(HERE, "hooks", "delegation_reminder.py"))
reminder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reminder)


class Health(Proposals):
    def setUp(self):
        super().setUp()
        self.tm = self.sess["A"]                       # project alpha's task-manager: here AFClaude's own
        self.alpha = store.manager_project(self.conn, self.tm)
        patch = mock.patch.object(permissions, "afclaude_project_id", lambda conn: self.alpha)
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, status="fail", name="disk", detail="0.5 GB free", fix="free disk space"):
        actions.hostcheck_put(self.conn, [{"name": name, "status": status, "detail": detail, "fix": fix}],
                              actor="runner:host_check", via="runner")
        time.sleep(1.1)                                # `since` has whole seconds

    def told(self, session=None):
        return health_notice.notice(session or self.tm, self.db)

    def test_a_failure_once_then_solved_then_again(self):
        self.assertEqual(self.told(), "")
        self.put()
        text = self.told()
        self.assertIn("information only", text)
        self.assertRegex(text, r"Health check failing since \S.*: disk\. 0\.5 GB free\. Fix: free disk space\.")
        self.assertEqual(self.told(), "")
        self.put()                                     # the same state again
        self.put("skip")
        self.assertEqual(self.told(), "")
        self.put("ok")
        self.assertIn("solved (it was failing): disk", self.told())
        self.assertEqual(self.told(), "")
        self.put()
        self.assertIn("failing since", self.told())

    def test_a_failure_that_recovered_and_failed_again_unseen_is_told_again(self):
        self.put()
        self.assertTrue(self.told())
        self.put("ok")
        self.put()
        self.assertIn("failing since", self.told())

    def test_a_warning_once_and_only_when_new(self):
        self.put("warn")
        text = self.told()
        self.assertIn("warning since", text)
        self.assertNotIn("Fix:", text)
        self.assertEqual(self.told(), "")
        self.put("ok")
        self.assertEqual(self.told(), "")
        self.put()
        self.assertTrue(self.told())
        self.put("warn")
        self.assertIn("no longer failing, now a warning", self.told())

    def test_two_at_a_time_tell_it_once(self):
        self.put()
        out: list[str] = []
        threads = [threading.Thread(target=lambda: out.append(self.told())) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(bool(x) for x in out), 1, out)

    def test_other_sessions_and_other_projects_get_nothing(self):
        self.put()
        self.assertEqual(self.told(self.sess["B"]), "")            # another project's task-manager
        self.assertEqual(self.told(self.sess["AG"]), "")           # no task-manager
        self.assertTrue(self.told())                               # none of it was marked

    def test_a_subagents_call_gets_nothing_and_the_hook_prints_context(self):
        self.put()

        def hook(payload):
            out = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch("sys.stdout", out), \
                    mock.patch.object(health_notice, "db_path", lambda: self.db):
                self.assertEqual(health_notice.main(), 0)
            return out.getvalue()

        self.assertEqual(hook({"session_id": self.tm, "agent_id": "x"}), "")
        got = json.loads(hook({"session_id": self.tm, "tool_name": "Bash"}))["hookSpecificOutput"]
        self.assertEqual(got["hookEventName"], "PostToolUse")
        self.assertIn("disk", got["additionalContext"])

    def test_a_locked_database_is_silent_and_nothing_is_marked(self):
        self.put()
        lock = sqlite3.connect(self.db, isolation_level=None)
        try:
            lock.execute("BEGIN IMMEDIATE")
            start = time.monotonic()
            self.assertEqual(self.told(), "")
            self.assertLess(time.monotonic() - start, 5)
        finally:
            lock.close()
        self.assertIn("disk", self.told())

    def test_a_missing_database_is_silent(self):
        self.assertEqual(health_notice.notice(self.tm, self.db + ".none"), "")

    def test_a_backup_problem_by_its_own_rule(self):
        """D-366: the WAL check writes its row only from the Nth failure in a row; told from then on, once."""
        def fail(n):
            actions.perform(self.conn, "backup.problem_set",
                            {"source": "wal_archive", "kind": "verify", "cause": "other", "subject": "backup keeps failing",
                             "since": "2026-01-01T00:00:00+00:00", "failures": n}, actor="runner:wal", via="runner")
        self.assertEqual(self.told(), "")
        fail(3)
        self.assertIn("backup (wal_archive). backup keeps failing", self.told())
        fail(4)
        self.assertEqual(self.told(), "")
        actions.perform(self.conn, "backup.problem_clear", {"source": "wal_archive"}, actor="runner:wal", via="runner")
        self.assertIn("solved (it was failing): backup (wal_archive)", self.told())
        self.assertEqual(self.told(), "")

    def test_the_next_prompt_carries_it_but_a_local_command_leaves_it(self):
        self.put()
        with mock.patch.object(reminder, "db_path", lambda: self.db):
            self.assertEqual(reminder.health_notice_text(self.tm, "/clear"), "")
            self.assertIn("disk", reminder.health_notice_text(self.tm, "hello"))

    def test_the_quiet_look_loads_no_repo_module(self):
        code = ("import sys; sys.path.insert(0, %r); import health_notice; health_notice.notice('s', %r); "
                "print([m for m in ('store', 'actions', 'permissions') if m in sys.modules])" % (HERE, self.db))
        self.assertEqual(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
