"""The one-time start insert (phase 5e, docs/phase5e_plan.md §5): `tasks.py start-insert add` ->
the audited action start_insert.set -> runner_state `start_insert:<session id>`; the keep-alive's start
joins it, marked as a system line, and consumes it once the start went out."""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import keepalive as ka  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402
import test_compaction as tc  # noqa: E402  (its Env: a fake tmux session and transcript)

SID, NEW = tc.SID, tc.NEW
LINE = "AFClaude moved to new folders on this host: your working folder is now /new/root."


def clear_inserts():
    conn = store.connect()
    try:
        with store.transaction(conn):
            conn.execute("DELETE FROM runner_state WHERE component=?", (actions.START_INSERT_COMPONENT,))
    finally:
        conn.close()


def put(sid=SID, text=LINE, source="cutover-5e", actor="cli", via="cli"):
    conn = store.connect()
    try:
        return actions.perform(conn, "start_insert.set", {"session_id": sid, "text": text, "source": source},
                               actor=actor, via=via)
    finally:
        conn.close()


def record(sid=SID):
    conn = store.connect()
    try:
        return actions.start_insert_get(conn, sid)
    finally:
        conn.close()


def last_audit():
    conn = store.connect()
    try:
        return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0])
    finally:
        conn.close()


SINCE = [0]


def audits(action):
    """This test's audit rows of `action` (the hermetic DB keeps the earlier tests' rows)."""
    conn = store.connect()
    try:
        return [r for r in store.audit_log(conn, limit=500, target_type="start_insert")
                if r["action"] == action and int(r["id"]) > SINCE[0]]
    finally:
        conn.close()


class Writer(unittest.TestCase):
    def setUp(self):
        clear_inserts()
        self.addCleanup(clear_inserts)
        SINCE[0] = last_audit()

    def test_set_writes_the_record_unconsumed_with_an_audit_row(self):
        r = put()
        self.assertEqual((r["session_id"], r["text"], r["source"], r["consumed_at"]), (SID, LINE, "cutover-5e", None))
        conn = store.connect()
        try:
            rows = store.state_rows(conn, actions.START_INSERT_COMPONENT)
        finally:
            conn.close()
        self.assertEqual(list(rows), [json.dumps([f"start_insert:{SID}"])])
        rec = json.loads(next(iter(rows.values())))
        self.assertEqual(set(rec), {"text", "source", "created_at", "consumed_at"})
        a = audits("start_insert.set")
        self.assertEqual(len(a), 1)
        self.assertEqual((a[0]["actor"], a[0]["target_id"]), ("cli", SID))
        self.assertNotIn(LINE, json.dumps(a[0]["after"]))                       # named by size and sha256 only
        self.assertEqual(a[0]["after"]["text"]["chars"], len(LINE))

    def test_set_again_replaces_and_unconsumes(self):
        put()
        conn = store.connect()
        try:
            actions.perform(conn, "start_insert.consume", {"session_ids": [SID], "by": "k1"}, actor="runner:keepalive",
                            via="runner")
        finally:
            conn.close()
        self.assertIsNotNone(record()["consumed_at"])
        put(text="the second line")
        self.assertEqual((record()["text"], record()["consumed_at"]), ("the second line", None))
        self.assertEqual(ka.start_insert_for(SID), "the second line")

    def test_consume_is_one_time(self):
        put()
        conn = store.connect()
        try:
            actions.perform(conn, "start_insert.consume", {"session_ids": [SID], "by": "k1"}, actor="runner:keepalive",
                            via="runner")
            with self.assertRaises(actions.Conflict):
                actions.perform(conn, "start_insert.consume", {"session_ids": [SID], "by": "k2"},
                                actor="runner:keepalive", via="runner")
            with self.assertRaises(store.NotFound):
                actions.perform(conn, "start_insert.consume", {"session_ids": [NEW], "by": "k2"},
                                actor="runner:keepalive", via="runner")
        finally:
            conn.close()
        self.assertEqual(record()["consumed_by"], "k1")
        self.assertIsNone(ka.start_insert_for(SID))
        self.assertEqual(len(audits("start_insert.consume")), 1)

    def test_bad_input_is_refused(self):
        for params in ({"session_id": "abcdef01", "text": LINE, "source": "x"},            # not a full id
                       {"session_id": SID, "text": "  ", "source": "x"},
                       {"session_id": SID, "text": "x" * (actions.START_INSERT_TEXT_MAX + 1), "source": "x"},
                       {"session_id": SID, "text": LINE, "source": "Cut Over!"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                conn = store.connect()
                try:
                    actions.perform(conn, "start_insert.set", params, actor="cli", via="cli")
                finally:
                    conn.close()
        self.assertIsNone(record())

    def test_a_malformed_record_raises(self):
        conn = store.connect()
        try:
            with store.transaction(conn):
                store.state_set(conn, actions.START_INSERT_COMPONENT, actions.start_insert_key(SID), '{"text": 1}',
                                "cli", "cli")
        finally:
            conn.close()
        with self.assertRaises(ValueError):
            ka.start_insert_for(SID)

    def test_the_cli(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(tasks.main(["start-insert", "add", "--session", SID, "--source", "cutover-5e",
                                         "--text", LINE, "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["text"], LINE)
        out = io.StringIO()
        with redirect_stdout(out):
            tasks.main(["start-insert", "show", "--session", SID])
        self.assertIn("not consumed yet", out.getvalue())
        self.assertEqual(ka.start_insert_for(SID), LINE)


class InStarts(tc.Env):
    """The keep-alive's start (_fire_start) joins it, marked, and consumes it once the start went out."""
    KEY = "window-start-2026-10-07"

    def setUp(self):
        super().setUp()
        clear_inserts()
        self.addCleanup(clear_inserts)
        SINCE[0] = last_audit()

    def start(self, key=KEY):
        at = tc.NIGHT + timedelta(days=1)
        self.sent.clear()
        ka.handle_fire(SID, {"uuid": key, "timestamp": at, "budget": "b", "headroom": 14.0, "start_at": at},
                       "window start, CONTINUE: test", ka.load_state(), tc.Armed())
        return ka.load_state()["handled"].get(key)

    def test_the_start_carries_it_once_marked_and_consumes_it(self):
        put()
        rec = self.start()
        msg = self.sent[0][1]
        marked = ka.START_INSERT_MARK.format(source="cutover-5e", text=LINE)
        self.assertEqual((msg.count(LINE), msg.count(marked)), (1, 1))
        self.assertIn("not a message from the owner", marked)
        self.assertEqual(rec["start_insert"], [SID])
        self.assertEqual(record()["consumed_by"], self.KEY)
        self.assertEqual(len(audits("start_insert.consume")), 1)
        rec2 = self.start(self.KEY + "-s2")                    # the next start: not again
        self.assertNotIn(LINE, self.sent[0][1])
        self.assertNotIn("start_insert", rec2)

    def test_a_failed_start_keeps_it(self):
        put()
        ka.fire = lambda *a, **k: (1, "", "ka_resume.sh: no such session")
        rec = self.start()
        self.assertEqual(rec["result"], "launcher-failed")
        self.assertIsNone(record()["consumed_at"])
        self.assertEqual(ka.start_insert_for(SID), LINE)
        self.assertEqual(audits("start_insert.consume"), [])

    def test_a_dry_run_keeps_it(self):
        put()
        at = tc.NIGHT + timedelta(days=1)
        ka.handle_fire(SID, {"uuid": "k-dry", "timestamp": at, "budget": "b", "start_at": at}, "test",
                       ka.load_state(), tc.DryRun())
        self.assertEqual(ka.start_insert_for(SID), LINE)

    def test_no_record_leaves_the_start_text_unchanged(self):
        self.start()
        plain = self.sent[0][1]
        self.assertNotIn("[AFClaude system line", plain)
        old = ka.start_insert_line
        ka.start_insert_line = lambda sid: (None, [])          # the start as it was before the reader existed
        self.addCleanup(setattr, ka, "start_insert_line", old)
        self.start(self.KEY + "-s2")
        self.assertEqual(self.sent[0][1], plain)

    def test_a_record_of_the_id_before_a_clear_goes_along(self):
        """D-328: written for the id the project named; the session went on as another id after a /clear."""
        conn = store.connect()
        try:
            with store.transaction(conn):
                store.state_set(conn, "keepalive", json.dumps(["cleared", NEW]), json.dumps({"to": SID}),
                                "runner:keepalive", "runner")
        finally:
            conn.close()
        self.addCleanup(self._drop_link)
        put(sid=NEW, text="the older line")
        put()
        line, sids = ka.start_insert_line(SID)
        self.assertEqual((line.count(LINE), "the older line" in line, sids), (1, False, [NEW, SID]))
        self.start()
        self.assertEqual((record(NEW)["consumed_by"], record(SID)["consumed_by"]), (self.KEY, self.KEY))

    def _drop_link(self):
        conn = store.connect()
        try:
            with store.transaction(conn):
                store.state_delete(conn, "keepalive", json.dumps(["cleared", NEW]))
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
