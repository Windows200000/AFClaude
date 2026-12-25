"""Offline tests for phone_push.py and notify.notify's use of it: what counts as sent, the waiting list and its retries, the
dashboard notice, no recursion (D-234/D-235, D-306). No tmux, no claude, no real push."""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB, no real push)
import actions  # noqa: E402
import claude_auth  # noqa: E402
import notify  # noqa: E402
import owner_text  # noqa: E402
import phone_push as pp  # noqa: E402
import runner_state  # noqa: E402
import store  # noqa: E402
import workroot  # noqa: E402

UTC = timezone.utc
OFF = "Terminal notification sent. Mobile push not sent (Remote Control inactive)."
BUSY = "Not sent \u2014 this terminal is active, so your output here already reaches the user"


def tool(sent, content, **more):
    return json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": content}]},
                       "toolUseResult": {"message": "x", "pushSent": sent, **more}})


def says(text, stop="end_turn", **more):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "stop_reason": stop,
                                                        "content": [{"type": "text", "text": text}]}, **more})


class Outcome(unittest.TestCase):
    def test_only_the_tools_own_yes_is_sent(self):
        self.assertEqual(pp.outcome([tool(True, "Terminal notification sent. Mobile push requested.")]), pp.SENT)
        for content in (OFF, BUSY):
            got = pp.outcome([tool(False, content), says("DONE, the message was sent")])
            self.assertTrue(got.startswith(pp.FAILED), got)
            self.assertIn(content[:30], got)
            self.assertFalse(pp.delivered(got))

    def test_the_sessions_second_try_counts(self):
        self.assertIsNone(pp.outcome([tool(False, BUSY), says("again", stop="tool_use")]))      # still at it
        self.assertEqual(pp.outcome([tool(False, BUSY), tool(True, "sent")]), pp.SENT)

    def test_no_tool_call_an_api_error_and_a_half_line(self):
        self.assertIn("did not call the push tool", pp.outcome([says("DONE")]))
        self.assertIn("Claude did not answer", pp.outcome([says("You've hit your limit", isApiErrorMessage=True)]))
        self.assertIsNone(pp.outcome(['{"type": "assist', "[1]"]))

    def test_delivered_takes_nothing_unknown(self):
        for r in (OFF, BUSY, "ok", "", None, pp.WAITING, "push failed: x"):
            self.assertFalse(pp.delivered(r), r)
        self.assertTrue(pp.delivered(pp.SENT))


class Send(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.lines = [tool(True, "ok")]
        self.path = os.path.join(testenv.DIR, "phone-push.jsonl")
        self.addCleanup(lambda: os.path.exists(self.path) and os.unlink(self.path))
        clock = iter(range(0, 100000, 50))
        for p in (mock.patch.object(pp, "_place", lambda: workroot.LaunchPlan("/w", "/w/.claude-afclaude", "/w")),
                  mock.patch.object(pp.host, "run_on_host", side_effect=self.host),
                  mock.patch.object(pp, "_transcript", side_effect=self.transcript),
                  mock.patch.object(claude_auth, "is_expired", lambda: False),
                  mock.patch.object(pp.time, "sleep"), mock.patch.object(pp.time, "monotonic", lambda: next(clock))):
            p.start()
            self.addCleanup(p.stop)

    rc = 0

    def host(self, argv, env=None, timeout=None):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.rc, "", "no tmux" if self.rc else "")

    def transcript(self, session, place):
        if self.lines is None:
            return None
        with open(self.path, "w") as fh:
            fh.write("\n".join(self.lines))
        return self.path

    def test_a_session_with_remote_control_sends_it_and_is_ended(self):
        self.assertEqual(pp.send("Hello\nowner"), pp.SENT)
        start, kill = self.calls
        self.assertNotIn("--no-remote-control", start)         # without its own connection the tool never pushes
        self.assertIn("Hello owner", start[start.index("--message") + 1])
        self.assertIn(f"sleep {pp.QUIET}", start[start.index("--message") + 1])
        name = start[start.index("--tmux") + 1]
        self.assertTrue(name.startswith(pp.TMUX + "-"))
        self.assertEqual(kill, ["tmux", "kill-session", "-t", "=" + name])

    def test_every_other_end_is_a_failed_push_and_the_session_is_ended(self):
        for lines, rc, want in (([tool(False, OFF), says("DONE")], 0, "Remote Control inactive"), (None, 0, "no answer"), (None, 1, "no tmux")):
            with self.subTest(want):
                self.lines, self.rc, self.calls = lines, rc, []
                got = pp.send("x", pp.TMUX)
                self.assertTrue(got.startswith(pp.FAILED) and want in got, got)
                self.assertEqual([c[:2] for c in self.calls if c[0] == "tmux"], [["tmux", "kill-session"]] * 2)

    def test_an_expired_login_starts_nothing_and_a_new_one_is_recorded(self):
        with mock.patch.object(claude_auth, "is_expired", lambda: True):
            self.assertIn(claude_auth.SHORT, pp.send("x"))
        self.assertEqual(self.calls, [])
        self.lines = [says("Failed to authenticate: OAuth session expired and could not be refreshed", isApiErrorMessage=True)]
        with mock.patch.object(claude_auth, "record_expired") as rec:
            self.assertIn(pp.FAILED, pp.send("x"))
        rec.assert_called_once()

    def test_a_crash_is_a_failed_push(self):
        with mock.patch.object(pp, "_place", side_effect=workroot.WorkingRootUnset("no root")):
            self.assertIn("no root", pp.send("x"))


class Queue(unittest.TestCase):
    def setUp(self):
        self.results, self.pushed, self.notes = [], [], []
        testenv_clear()
        self.addCleanup(testenv_clear)
        for p in (mock.patch("runner.wake", lambda: True),
                  mock.patch.object(notify, "push", side_effect=lambda text, tmux=None: self.pushed.append((text, tmux)) or self.results.pop(0)),
                  mock.patch("project_docs.append_note", side_effect=lambda doc, text, actor: self.notes.append((doc, text)))):
            p.start()
            self.addCleanup(p.stop)

    def notices(self):
        conn = store.connect()
        try:
            return [n for n in store.list_notices(conn, include_dismissed=True)]
        finally:
            conn.close()

    def waiting(self):
        return runner_state.load(pp.COMPONENT, default={"waiting": {}}).get("waiting") or {}

    def test_an_alert_waits_for_the_job_and_its_outcome_is_written_down(self):
        self.results = [pp.SENT]
        self.assertEqual(notify.notify("owner role given to machine user 1", "x"), pp.WAITING)
        self.assertEqual(self.pushed, [])
        self.assertTrue(pp.pending())
        self.assertIn(pp.SENT, pp.tick())
        self.assertEqual(self.pushed, [(owner_text.push_line("owner role given to x"), pp.TMUX)])
        self.assertFalse(pp.pending())
        self.assertIn(pp.SENT, self.notes[-1][1])
        self.assertNotIn(pp.NOTICE_TITLE, [n["title"] for n in self.notices()])

    def test_three_tries_then_the_dashboard_says_it_once_and_nothing_pauses(self):
        self.results = [f"push failed: {OFF}"] * 6
        for text in ("one", "two"):
            self.assertEqual(pp.enqueue(text, "s"), pp.WAITING)
            now = datetime.now(UTC)
            pp.tick(now)
            self.assertFalse(pp.pending(None, now + timedelta(minutes=9)))
            pp.tick(now + timedelta(minutes=11))
            self.assertFalse(pp.pending(None, now + timedelta(minutes=60)))
            pp.tick(now + timedelta(minutes=72))
            self.assertEqual(self.waiting(), {})
        self.assertEqual(len(self.pushed), 6)
        self.assertIn("Remote Control inactive", self.notes[-1][1])
        found = [n for n in self.notices() if n["title"] == pp.NOTICE_TITLE]
        self.assertEqual(len(found), 1)
        self.assertEqual(actions.notice_unreadable(found[0]["title"], found[0]["text"]), [])
        self.assertFalse(__import__("failstop").paused()["paused"])

    def test_the_same_text_waits_once_and_a_storm_is_cut(self):
        for i in range(pp.WAITING_MAX):
            self.assertEqual(pp.enqueue(f"t{i}", "s"), pp.WAITING)
        self.assertEqual(pp.enqueue("t0", "s"), pp.WAITING)
        self.assertEqual(len(self.waiting()), pp.WAITING_MAX)
        self.assertIn(pp.FAILED, pp.enqueue("more", "s"))

    def test_an_old_text_and_a_cut_off_last_try_are_not_sent_again(self):
        pp.enqueue("x", "s")
        self.assertIn("waited too long", pp.tick(datetime.now(UTC) + timedelta(hours=7)))
        pp.enqueue("y", "s")
        doc = pp._load()
        next(iter(doc["waiting"].values()))["tries"] = pp.TRIES
        runner_state.save(pp.COMPONENT, doc)
        self.assertIn("cut off", pp.tick())
        self.assertEqual(self.pushed, [])

    def test_without_a_runner_it_is_sent_directly_after_the_alert_is_written(self):
        self.results = [pp.SENT]
        with mock.patch("runner.wake", lambda: False):
            self.assertEqual(notify.notify("disk full", "x"), pp.SENT)
        self.assertEqual([d for d, _t in self.notes], ["alerts", "progress", "alerts"])
        self.assertIn(pp.SENT, self.notes[-1][1])

    def test_the_job_never_pushes_about_itself(self):
        for what in ("failed", "timed out"):
            self.assertIn("skipped", notify.notify(f"{pp.JOB} {what}", "x"))
        self.assertEqual((self.pushed, self.waiting()), ([], {}))


class Dashboard(unittest.TestCase):
    def test_an_alert_the_page_does_not_show_gets_a_notice_a_day(self):
        with mock.patch.object(pp, "enqueue", return_value=pp.WAITING), mock.patch("project_docs.append_note") as note:
            notify.notify("the nightly task x was not done", "detail")
            notify.notify("the nightly task y was not done", "detail")
            notify.notify("AFClaude STOPPED: usage reading failed", "detail")
            notify.notify("role refusal: x", "detail", do_push=False)
        conn = store.connect()
        self.addCleanup(conn.close)
        found = [n for n in store.list_notices(conn) if n["title"] == notify.NOTICE_TITLE and "nightly task" in n["text"]]
        self.assertEqual(len(found), 1)
        self.assertIn("by its own banner", note.call_args_list[4].args[1])
        self.assertNotIn("dashboard", note.call_args_list[6].args[1])

    def test_a_notice_that_can_not_be_posted_is_said(self):
        with mock.patch.object(store, "connect", side_effect=store.DBUnavailable("gone", "missing")):
            self.assertIn("no dashboard notice", pp.post_notice("t", "x", "s"))

    def test_what_the_page_shows_already(self):
        for s in ("AFClaude STOPPED (X): y", "a session stood still on a question: 1", "host check disk failed", claude_auth.SUBJECT):
            self.assertTrue(owner_text.shown_on_page(s), s)
        for s in ("owner role given to x", "deploy: y", "something new"):
            self.assertFalse(owner_text.shown_on_page(s), s)


def testenv_clear():
    doc = runner_state.load(pp.COMPONENT, default={"waiting": {}})
    doc["waiting"] = {}
    runner_state.save(pp.COMPONENT, doc)


if __name__ == "__main__":
    unittest.main()
