#!/usr/bin/env python3
"""Phase 5e G1 (docs/phase5e_plan.md §3.8, §5 E1; D-161): a restored data folder is complete. A bundle of a DB restored into an
empty folder is all a new install has: the dispatcher's dry-run and the readers that used to look beside the code (the own-session
list, the machine identity file, the usage review state) answer from the DB and the new folder alone, never from a file of the
old data folder (which here is removed before they run)."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import actions
import backup
import store

HERE = os.path.dirname(os.path.abspath(__file__))
SID = "11111111-2222-4333-8444-555555555555"


class RestoredFolder(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="afclaude-restore-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.old = os.path.join(self.tmp, "old-data")
        os.makedirs(self.old)
        db = os.path.join(self.old, "afclaude.db")
        conn = store.connect(db, create=True)
        try:
            actions.perform(conn, "task.add", {"title": "t", "project": "P"}, actor="cli", via="cli")
            actions.own_session_add(conn, SID, actor="cli", via="cli")
            conn.commit()
        finally:
            conn.close()
        self.bundle = backup.create(os.path.join(self.tmp, "out"), db=db)["path"]

    def test_a_restore_into_an_empty_folder_needs_no_file_of_the_old_one(self) -> None:
        new = os.path.join(self.tmp, "new-data")
        backup.restore(self.bundle, new)
        shutil.rmtree(self.old)                                  # nothing of the old folder is read from here on
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
        env.update(AFCLAUDE_DATA=new, AFCLAUDE_IN_CONTAINER="1", AFCLAUDE_HOST_REPO=HERE)
        code = ("import runner_state, afclaude_config, usage_review, export_quickview as q\n"
                "print(json.dumps({'own': sorted(runner_state.own_sessions()), 'identity': afclaude_config.config_file(),\n"
                "                  'state': usage_review.STATE, 'out': q.OUT}))")
        r = subprocess.run([sys.executable, "-c", "import json\n" + code], cwd=HERE, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(got["own"], [SID])                      # the DB's list, no own_sessions.txt anywhere
        for k in ("identity", "state", "out"):                   # every path beside the code is in the new folder
            self.assertTrue(got[k].startswith(new + os.sep), (k, got[k]))
        self.assertEqual(sorted(os.listdir(new))[:1], ["afclaude.db"])

    def test_the_dispatcher_dry_run_decides_from_the_restored_db_alone(self) -> None:
        new = os.path.join(self.tmp, "new-data")
        backup.restore(self.bundle, new)
        shutil.rmtree(self.old)
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
        env.update(AFCLAUDE_DATA=new, AFCLAUDE_IN_CONTAINER="1", AFCLAUDE_HOST_REPO=HERE)
        r = subprocess.run([sys.executable, "dispatcher.py", "--once", "--json"], cwd=HERE, env=env, capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-800:])
        self.assertFalse([f for f in os.listdir(new) if f.endswith(".bak")])


if __name__ == "__main__":
    unittest.main()
