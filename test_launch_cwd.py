"""The launch cwd (5e, X6 review): a launch runs in the session's driven_sessions row cwd (the path map
rewrites it on a move/restore; the transcript keeps its old cwd, X0), the transcript's cwd only for a row
without one, and neither (or a directory that is gone) is an error, never the repo instead (D-235).
Every start path: the keep-alive's starts (_fire_start), its compaction, the inbox wake and the dispatcher."""
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import dispatcher  # noqa: E402
import host  # noqa: E402
import inbox_worker as iw  # noqa: E402
import keepalive as ka  # noqa: E402
import store  # noqa: E402
import txsource  # noqa: E402
import test_compaction as tc  # noqa: E402  (its Env: a fake tmux session and transcript)

UTC = timezone.utc
SID = tc.SID
OTHER = "eeeeeeee-0000-4000-8000-000000000005"
REAL_FIRE = ka.fire              # tc.Env replaces it


def set_row_cwd(sid, cwd, **fields):
    conn = store.connect()
    try:
        with store.transaction(conn):
            if store.get_driven_session(conn, sid) is None:
                store.upsert_driven_session(conn, sid, kind=fields.pop("kind", "task-manager"),
                                            started_at=store.now_iso(), **fields)
            conn.execute("UPDATE driven_sessions SET cwd=? WHERE session_id=?", (cwd, sid))
    finally:
        conn.close()


class Dirs(unittest.TestCase):
    """A mapped (new) and an old directory, both existing: the row must win over the transcript."""
    def setUp(self):
        super().setUp()
        self.tmpd = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpd.cleanup)
        self.new = os.path.join(self.tmpd.name, "new", "proj")
        self.old_dir = os.path.join(self.tmpd.name, "old", "proj")
        os.makedirs(self.new)
        os.makedirs(self.old_dir)

    def transcript(self, cwd):
        path = os.path.join(self.tmpd.name, "t.jsonl")
        now = datetime.now(UTC)
        with open(path, "w") as fh:
            for e in (tc.owner(now), tc.assistant(now)):
                fh.write(json.dumps(dict(e, cwd=cwd) if cwd else e) + "\n")
        return path


class LaunchCwd(Dirs):
    def setUp(self):
        super().setUp()
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("DELETE FROM driven_sessions WHERE session_id=?", (OTHER,))
        finally:
            conn.close()

    def test_the_row_cwd_wins_over_the_transcript(self):
        set_row_cwd(OTHER, self.new)
        self.assertEqual(ka.launch_cwd(None, OTHER, self.transcript(self.old_dir)), self.new)
        conn = store.connect()
        try:
            self.assertEqual(ka.launch_cwd(conn, OTHER, self.transcript(self.old_dir)), self.new)
        finally:
            conn.close()

    def test_a_row_without_cwd_takes_the_transcript_cwd(self):
        set_row_cwd(OTHER, None)
        self.assertEqual(ka.launch_cwd(None, OTHER, self.transcript(self.old_dir)), self.old_dir)

    def test_no_row_takes_the_transcript_cwd(self):
        self.assertEqual(ka.launch_cwd(None, OTHER, self.transcript(self.old_dir)), self.old_dir)

    def test_neither_is_an_error_never_the_repo(self):
        for path in (None, self.transcript(None)):
            with self.subTest(path=path), mock.patch.object(ka, "transcript_path", lambda sid: None), \
                    self.assertRaisesRegex(ka.LaunchCwdError, "has no launch cwd"):
                ka.launch_cwd(None, OTHER, path)

    def test_a_gone_row_cwd_is_an_error_not_the_transcript_or_the_repo(self):
        set_row_cwd(OTHER, os.path.join(self.tmpd.name, "gone"))
        with self.assertRaisesRegex(ka.LaunchCwdError, "from its driven_sessions row.*not an existing directory"):
            ka.launch_cwd(None, OTHER, self.transcript(self.old_dir))

    def test_a_gone_transcript_cwd_is_an_error_not_the_repo(self):
        with self.assertRaisesRegex(ka.LaunchCwdError, "from its transcript"):
            ka.launch_cwd(None, OTHER, self.transcript(os.path.join(self.tmpd.name, "gone")))


class HostDirInContainer(Dirs):
    """In the container a directory outside the repo is asked of the kit's read-only `doc-files read`."""
    def setUp(self):
        super().setUp()
        self.calls = []
        self.answer = types.SimpleNamespace(returncode=0, stdout='{"PROGRESS.md": null}', stderr="")
        for obj, name, val in ((host, "in_container", lambda: True),
                               (host, "run_on_host", self.kit)):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)

    def kit(self, argv, **kw):
        self.calls.append(argv)
        return self.answer

    def test_outside_the_repo_the_kit_answers(self):
        ka.check_host_dir("/srv/work/proj/")
        self.assertEqual(self.calls, [["doc-files", "read", "/srv/work/proj", "PROGRESS.md"]])

    def test_a_kit_denial_is_an_error(self):
        self.answer = types.SimpleNamespace(returncode=126, stdout="", stderr="")
        for line in txsource.GONE_DIR:
            self.answer.stderr = line + "\n"
            with self.subTest(line), self.assertRaisesRegex(ka.LaunchCwdGone, "not an existing directory"):
                ka.check_host_dir("/srv/work/gone")

    def test_a_denial_of_the_file_means_the_directory_exists(self):
        for why in ("doc-files: PROGRESS.md over 1048576 bytes", "doc-files: PROGRESS.md is not UTF-8",
                    "doc-files: PROGRESS.md is not a regular file", "doc-files: PROGRESS.md: Permission denied",
                    "doc-files: PROGRESS.md: Too many levels of symbolic links",
                    "output over 2097152 bytes"):                    # its JSON, escaped, over the kit's cap
            self.answer = types.SimpleNamespace(returncode=126, stdout="", stderr=f"host_exec: denied ({why})\n")
            with self.subTest(why):
                ka.check_host_dir("/srv/work/proj")

    def test_the_gone_answer_is_the_kits_own(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "docker", "host-kit", "host_exec.py")) as fh:
            src = fh.read()
        for line in txsource.GONE_DIR:
            self.assertIn('deny("' + line.removeprefix("host_exec: denied (")[:-1] + '")', src)
        self.assertIn('print(f"host_exec: denied ({why})", file=sys.stderr)', src)
        self.assertIn('deny(f"output over {OUT_MAX} bytes")', src)

    def test_an_unchecked_directory_is_an_error_but_not_gone(self):
        for rc, err in ((255, "ssh: connection refused"), (255, txsource.GONE_DIR[0]), (1, "not a directory"),
                        (126, "host_exec: denied (not whitelisted)"), (255, "host_exec: denied (output over 9 bytes)"),
                        (126, "ssh: output over 9 bytes"), (255, "host_exec: denied (doc-files: PROGRESS.md is not UTF-8)")):
            self.answer = types.SimpleNamespace(returncode=rc, stdout="", stderr=err)
            with self.subTest(rc=rc, err=err), self.assertRaisesRegex(ka.LaunchCwdError, "could not be checked") as c:
                ka.check_host_dir("/srv/work/proj")
            self.assertNotIsInstance(c.exception, ka.LaunchCwdGone)
        for exc in (subprocess.TimeoutExpired("ssh", 20), host.HostKitError("old kit")):
            with self.subTest(exc=exc), mock.patch.object(host, "run_on_host", mock.Mock(side_effect=exc)), \
                    self.assertRaisesRegex(ka.LaunchCwdError, "could not be checked") as c:
                ka.check_host_dir("/srv/work/proj")
            self.assertNotIsInstance(c.exception, ka.LaunchCwdGone)

    def test_the_repo_is_looked_at_locally(self):
        ka.check_host_dir(host.repo_dir())
        self.assertEqual(self.calls, [])


class Starts(tc.Env):
    """Every keep-alive start kind (window start, chained, run-now, fill-up, last stretch, top-up) goes
    through _fire_start and launches in the row's mapped cwd, not the transcript's old one."""
    KEY = "window-start-2026-10-07"

    def setUp(self):
        super().setUp()
        d = self.tmp.name
        self.new, self.old_dir = os.path.join(d, "new"), os.path.join(d, "old")
        os.makedirs(self.new)
        os.makedirs(self.old_dir)
        set_row_cwd(SID, self.new)
        self.cwds = []
        inner = ka.fire

        def fire(sid, cwd, *a, **kw):
            self.cwds.append(cwd)
            return inner(sid, cwd, *a, **kw)
        ka.fire = fire
        self.write([dict(tc.owner(self.now), cwd=self.old_dir), dict(tc.assistant(self.now), cwd=self.old_dir)])
        self.make_old()

    def start(self, key, **extra):
        at = tc.NIGHT + timedelta(days=1)
        self.cwds.clear()
        stall = {"uuid": key, "timestamp": at, "budget": "b", "headroom": 14.0, "start_at": at, **extra}
        ka.handle_fire(SID, stall, "test start", ka.load_state(), tc.Armed())
        return ka.load_state()["handled"].get(key)

    def test_every_start_kind_launches_in_the_mapped_cwd(self):
        kinds = {"window": {}, "chained": {"chained": SID}, "run-now": {"run_now": True},
                 "fillup": {"prompt": "fillup", "fields": {"remaining": "30", "reset": "04:00 CEST"}},
                 "last-mile": {"prompt": "last_mile"}, "top-up": {"refire": 1}}
        for n, (kind, extra) in enumerate(kinds.items()):
            with self.subTest(kind=kind):
                rec = self.start(f"{self.KEY}-{n}", **extra)
                self.assertEqual(rec["result"], "continued-in-place", rec)
                self.assertEqual(self.cwds, [self.new])

    def test_no_row_cwd_takes_the_transcript_cwd(self):
        set_row_cwd(SID, None)
        rec = self.start(self.KEY + "-t")
        self.assertEqual(rec["result"], "continued-in-place", rec)
        self.assertEqual(self.cwds, [self.old_dir])

    def test_neither_aborts_the_start(self):
        set_row_cwd(SID, None)
        self.write([tc.owner(self.now), tc.assistant(self.now)])
        self.make_old()
        rec = self.start(self.KEY + "-n")
        self.assertEqual(rec["result"], "start-failed")
        self.assertIn("LaunchCwdError", rec["error"])
        self.assertEqual((self.cwds, self.sent), ([], []))

    def test_a_gone_row_cwd_aborts_the_start(self):
        set_row_cwd(SID, os.path.join(self.tmp.name, "gone"))
        rec = self.start(self.KEY + "-g")
        self.assertEqual(rec["result"], "start-failed")
        self.assertIn("not an existing directory", rec["error"])
        self.assertEqual(self.sent, [])

    def test_the_compaction_types_in_the_mapped_cwd(self):
        self.handoff("Phase 1 state.", at=self.now - timedelta(days=3))
        self.idle_transcript()
        self.cwds.clear()
        d, rec = self.compact()
        self.assertEqual((d.due, rec["status"]), (True, "compacted"), rec)
        self.assertEqual(self.cwds, [self.new] * 3)          # the save, the /clear and the hand-off back

    def test_a_compaction_with_a_gone_cwd_is_recorded_failed_before_the_save_prompt(self):
        set_row_cwd(SID, os.path.join(self.tmp.name, "gone"))
        self.handoff("Phase 1 state.", at=self.now - timedelta(days=3))
        self.idle_transcript()
        self.compact()
        recs = list(ka.load_state()["compactions"].values())
        self.assertEqual([r["status"] for r in recs], ["failed"])
        self.assertIn("LaunchCwdGone", recs[0]["error"])
        self.assertTrue(self.paused()["paused"])
        self.assertEqual(self.sent, [])


class InboxWake(tc.Env):
    """An inbox "now" message is typed in with the row's mapped cwd (the wake of an idle task-manager too)."""
    def setUp(self):
        super().setUp()
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM inbox_messages")
        self.new, self.old_dir = os.path.join(self.tmp.name, "new"), os.path.join(self.tmp.name, "old")
        os.makedirs(self.new)
        os.makedirs(self.old_dir)
        set_row_cwd(SID, self.new)
        self.write([dict(tc.owner(self.now - timedelta(minutes=5)), cwd=self.old_dir),
                    dict(tc.assistant(self.now - timedelta(minutes=5)), cwd=self.old_dir)])
        self.make_old()
        self.cwds = []
        inner = ka.fire

        def fire(sid, cwd, *a, **kw):
            self.cwds.append(cwd)
            return inner(sid, cwd, *a, **kw)
        ka.fire = fire
        p = mock.patch.object(iw.failstop, "_notify", lambda subject, body: None)
        p.start()
        self.addCleanup(p.stop)

    def deliver(self):
        m = actions.perform(self.conn, "inbox.post", {"text": "Is it live?", "session_id": SID},
                            actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": "now", "reason": "q"},
                        actor="runner:inbox", via="runner")
        return iw.deliver(self.conn, store.get_inbox(self.conn, m["id"]), datetime.now(UTC), verify=lambda *a: None)

    def test_delivered_in_the_mapped_cwd(self):
        self.assertEqual(self.deliver(), "delivered")
        self.assertEqual(self.cwds, [self.new])

    def test_a_gone_row_cwd_fails_the_delivery(self):
        set_row_cwd(SID, os.path.join(self.tmp.name, "gone"))
        self.assertEqual(self.deliver(), "failed")
        self.assertEqual((self.cwds, self.sent), ([], []))


class Dispatcher(Dirs):
    """The dispatcher's continue: the row's cwd when it has one (a gone one fails, alerted); without one
    as before (the transcript's or the sessions row's, else not resumable)."""
    def setUp(self):
        super().setUp()
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM driven_sessions WHERE session_id=?", (OTHER,))
        self.alerts, self.fired = [], []
        self.path = self.transcript(self.old_dir)
        for obj, name, val in ((dispatcher, "fail_stop", lambda subject, body="": self.alerts.append(subject)),
                               (ka, "transcript_path", lambda sid: self.path),
                               (ka, "evaluate", lambda sid, now, getter: ("FIRE", "d", None)),
                               (ka, "claim_tmux", lambda *a, **kw: "afc-stall-x"),
                               (ka, "preflight", lambda sid, tmux: (True, [], "resume")),
                               (dispatcher, "session_model", lambda sid: None),
                               (ka, "fire", lambda sid, cwd, *a, **kw: self.fired.append(cwd) or (0, "ok", ""))):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)

    def go(self):
        self.st = st = {"handled": {}, "sessions": {}, "alerted": {}, "rc_held": {}, "starts": {}}
        p = dispatcher.Pass(self.conn, {}, st, datetime.now(UTC), True)
        with mock.patch.object(p, "track", lambda *a, **kw: None):    # the bookkeeping after the fire is not under test
            return p.continue_stalled({"session_id": OTHER, "stall_uuid": "u1", "title": "x"}, "u1")

    def test_the_row_cwd_wins(self):
        set_row_cwd(OTHER, self.new, kind="stall")
        self.assertEqual(dispatcher.session_cwd(self.conn, OTHER), self.new)
        self.assertEqual(self.go(), ("started", "afc-stall-x"))
        self.assertEqual(self.fired, [self.new])

    def test_without_a_row_cwd_as_before(self):
        self.assertEqual(dispatcher.session_cwd(self.conn, OTHER), self.old_dir)
        self.path = self.transcript(os.path.join(self.tmpd.name, "gone"))
        self.assertIsNone(dispatcher.session_cwd(self.conn, OTHER))
        self.assertEqual(self.go(), ("refused", "no existing working directory recorded; not resumable"))
        self.assertEqual((self.fired, self.alerts), ([], []))

    def test_an_owner_session_whose_folder_is_gone_is_a_quiet_refusal(self):
        gone = os.path.join(self.tmpd.name, "gone")
        set_row_cwd(OTHER, gone, kind="stall")
        for recorded in (gone, os.path.join(self.tmpd.name, "gone too"), None):
            self.path = self.transcript(recorded)
            self.assertEqual(self.go()[0], "refused")
        outcome, detail = self.go()
        self.assertIn("not an existing directory", detail)
        self.assertEqual((self.fired, self.alerts), ([], []))

    def test_an_owner_session_whose_folder_was_moved_goes_on_in_the_transcripts(self):
        set_row_cwd(OTHER, os.path.join(self.tmpd.name, "gone"), kind="stall")     # the transcript names old_dir
        self.assertEqual(self.go(), ("started", "afc-stall-x"))
        self.assertEqual((self.fired, self.alerts), ([self.old_dir], []))

    def test_a_gone_folder_of_afclaudes_own_row_fails_and_alerts(self):
        for kind in ("task-manager", "review"):
            with self.subTest(kind=kind):
                with store.transaction(self.conn):
                    self.conn.execute("DELETE FROM driven_sessions WHERE session_id=?", (OTHER,))
                self.alerts.clear()
                set_row_cwd(OTHER, os.path.join(self.tmpd.name, "gone"), kind=kind)
                with self.assertRaises(ka.LaunchCwdGone):
                    dispatcher.session_cwd(self.conn, OTHER)
                self.assertEqual(self.go()[0], "failed")
                self.assertEqual((self.fired, len(self.alerts)), ([], 1))

    def test_a_folder_that_could_not_be_checked_is_an_error_for_an_owner_session_too(self):
        set_row_cwd(OTHER, "/srv/work/proj", kind="stall")
        down = types.SimpleNamespace(returncode=255, stdout="", stderr="ssh: connection refused")
        for name, run in (("bridge down", mock.Mock(return_value=down)),
                          ("timeout", mock.Mock(side_effect=subprocess.TimeoutExpired("ssh", 20))),
                          ("old kit", mock.Mock(side_effect=host.HostKitError("old kit")))):
            self.alerts.clear()
            with self.subTest(name), mock.patch.object(host, "in_container", lambda: True), \
                    mock.patch.object(host, "run_on_host", run):
                outcome, detail = self.go()
                self.assertEqual(outcome, "failed")
                self.assertIn("could not be checked", detail)
                self.assertEqual((self.fired, len(self.alerts)), ([], 1))
                self.assertEqual(self.st["handled"], {})             # tried again once the pause is cleared

    def test_the_first_continue_in_a_folder_the_container_has_no_mount_of(self):
        """No row yet: the transcript's folder, then the sessions row's, are asked of the kit (D-206)."""
        ok = types.SimpleNamespace(returncode=0, stdout='{"PROGRESS.md": null}', stderr="")
        gone = types.SimpleNamespace(returncode=126, stdout="", stderr=txsource.GONE_DIR[0] + "\n")
        down = types.SimpleNamespace(returncode=255, stdout="", stderr="ssh: connection refused")
        first, second = "/srv/work/first", "/srv/work/second"
        self.path = self.transcript(first)
        for name, answers, outcome, fired, alerts, handled in (
                ("there", {first: ok}, "started", [first], 0, ["u1"]),
                ("the sessions row's", {first: gone, second: ok}, "started", [second], 0, ["u1"]),
                ("both gone", {first: gone, second: gone}, "refused", [], 0, []),
                ("bridge down", {first: down, second: ok}, "failed", [], 1, [])):
            self.fired.clear()
            self.alerts.clear()
            with self.subTest(name), mock.patch.object(host, "in_container", lambda: True), \
                    mock.patch.object(store, "get_session", lambda conn, sid: {"cwd": second}), \
                    mock.patch.object(host, "run_on_host", lambda argv, a=answers, **kw: a[argv[2]]):
                self.assertEqual(self.go()[0], outcome)
                self.assertEqual((self.fired, len(self.alerts), list(self.st["handled"])), (fired, alerts, handled))

    def test_a_failed_check_never_ends_the_pass_and_is_tried_again(self):
        first = "eeeeeeee-0000-4000-8000-000000000006"
        st = {"handled": {}, "sessions": {}, "alerted": {}, "rc_held": {}, "starts": {}}
        rows = [({"session_id": s, "stall_uuid": u, "title": "x"}, u) for s, u in ((first, "u1"), (OTHER, "u2"))]
        cwds = {first: self.new, OTHER: OSError("transcript unreadable")}

        def session_cwd(conn, sid):
            if isinstance(cwds[sid], Exception):
                raise cwds[sid]
            return cwds[sid]

        def one_pass():
            p = dispatcher.Pass(self.conn, {}, st, datetime.now(UTC), True)
            todo = [(r, k) for r, k in rows if k not in st["handled"]]
            with mock.patch.object(p, "track", lambda *a, **kw: None), mock.patch.object(p, "verify", lambda: None), \
                    mock.patch.object(p, "cleanup", lambda ex: None), \
                    mock.patch.object(p, "stalled_candidates", lambda ex: todo), \
                    mock.patch.object(dispatcher, "excluded_sessions", lambda cfg, conn: {}), \
                    mock.patch.object(dispatcher, "session_cwd", session_cwd):
                p.run()
        for n in (1, 2):                      # the second pass: the pause was cleared, the check still fails
            one_pass()
            self.assertEqual({k: h["result"] for k, h in st["handled"].items()}, {"u1": "launched"})
            self.assertEqual((self.fired, len(self.alerts)), ([self.new], n))
        cwds[OTHER] = self.old_dir
        one_pass()
        self.assertEqual({k: h["result"] for k, h in st["handled"].items()}, {"u1": "launched", "u2": "launched"})
        self.assertEqual(self.fired, [self.new, self.old_dir])


class UnmountedLaunch(tc.Env):
    def test_the_launch_and_the_row_take_a_folder_that_is_not_mounted(self):
        """The later steps of that first continue, with the real ka.fire: the kit gets the folder and the row records it."""
        cwd = "/srv/work/not-mounted"
        ran = []
        conn = store.connect()
        self.addCleanup(conn.close)
        with store.transaction(conn):
            conn.execute("DELETE FROM driven_sessions WHERE session_id=?", (OTHER,))
        ka.claim_tmux(OTHER, "stall", title="x", arm=True, actor=dispatcher.identity.DISPATCHER, conn=conn)

        def run(argv, **kw):
            ran.append(argv)
            return types.SimpleNamespace(returncode=0, stdout="ok", stderr="")
        with mock.patch.object(host, "in_container", lambda: True), mock.patch.object(host, "run_on_host", run):
            rc, _, _ = REAL_FIRE(OTHER, cwd, "go on", "resume", driver="auto", prompt="continue_foreign",
                                 actor=dispatcher.identity.DISPATCHER)
        self.assertEqual(rc, 0)
        self.assertEqual(ran[-1][ran[-1].index("--cwd") + 1], cwd)
        self.assertEqual(store.get_driven_session(conn, OTHER)["cwd"], cwd)


if __name__ == "__main__":
    unittest.main()
