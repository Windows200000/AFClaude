"""Offline tests for phone_push.py and notify.notify's use of it: what counts as sent, the waiting list and its retries, the
dashboard notice, no recursion (D-234/D-235, D-306). No tmux, no claude, no real push."""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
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


REAL_PLACE = pp._place


class Send(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.lines = [tool(True, "ok")]
        clock = iter(range(0, 100000, 50))
        for p in (mock.patch.object(pp, "_place", lambda: workroot.LaunchPlan("/w", "/w/.claude-afclaude", "/w")),
                  mock.patch.object(pp.host, "run_on_host", side_effect=self.host),
                  mock.patch.object(pp.host, "has_guard_kit", lambda: self.guard_kit),
                  mock.patch.object(pp, "_transcript", side_effect=self.transcript),
                  mock.patch.object(claude_auth, "blocks_push", lambda *a: False),
                  mock.patch.object(pp, "time", SimpleNamespace(sleep=lambda _s: None, monotonic=lambda: next(clock)))):
            p.start()
            self.addCleanup(p.stop)

    rc = 0
    kill_fails = False
    guard_kit = True

    def host(self, argv, env=None, timeout=None):
        self.calls.append(argv)
        if argv[0] == "tmux" and self.kill_fails:
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, self.rc, "", "no tmux" if self.rc else "")

    def transcript(self, session, place):
        return None if self.lines is None else "\n".join(self.lines)

    def test_a_session_with_remote_control_sends_it_and_is_ended(self):
        self.assertEqual(pp.send("Hello\nowner"), pp.SENT)
        start, kill = self.calls
        self.assertNotIn("--no-remote-control", start)         # without its own connection the tool never pushes
        self.assertIn("Hello owner", start[start.index("--message") + 1])
        self.assertIn("--push-only", start)                    # the push tool and nothing else: it goes out without the memory guard
        self.assertNotIn("sleep", start[start.index("--message") + 1])
        name = start[start.index("--tmux") + 1]
        self.assertTrue(name.startswith(pp.TMUX + "-"))
        self.assertEqual(kill, ["tmux", "kill-session", "-t", "=" + name])

    def test_an_older_kit_gets_the_session_it_knows(self):
        self.guard_kit = False
        self.assertEqual(pp.send("x"), pp.SENT)
        self.assertNotIn("--push-only", self.calls[0])
        self.assertIn(f"sleep {pp.QUIET}", self.calls[0][self.calls[0].index("--message") + 1])

    def test_every_other_end_is_a_failed_push_and_the_session_is_ended(self):
        for lines, rc, want in (([tool(False, OFF), says("DONE")], 0, "Remote Control inactive"), (None, 0, "no answer"), (None, 1, "no tmux")):
            with self.subTest(want):
                self.lines, self.rc, self.calls = lines, rc, []
                got = pp.send("x", pp.TMUX)
                self.assertTrue(got.startswith(pp.FAILED) and want in got, got)
                self.assertEqual([c[:2] for c in self.calls if c[0] == "tmux"], [["tmux", "kill-session"]] * 2)

    def test_an_expired_login_starts_nothing_and_a_new_one_is_recorded(self):
        with mock.patch.object(claude_auth, "blocks_push", lambda *a: True):
            self.assertIn(claude_auth.SHORT, pp.send("x"))
        self.assertEqual(self.calls, [])
        self.lines = [says("Failed to authenticate: OAuth session expired and could not be refreshed", isApiErrorMessage=True)]
        with mock.patch.object(claude_auth, "record_expired") as rec:
            self.assertIn(pp.FAILED, pp.send("x"))
        rec.assert_called_once()
        self.assertIn(rec.call_args.kwargs["place"], (claude_auth.DEFAULT, claude_auth.OWN))

    def test_a_sent_push_stays_sent_when_the_session_can_not_be_ended(self):
        self.kill_fails = True
        self.assertEqual(pp.send("x", pp.TMUX), pp.SENT)       # else the next try sends it again

    def test_its_prompt_is_recorded_as_afclaudes_own(self):
        """Without the typed_messages row the usage split counts every alert as the owner's own chat."""
        import usage_split
        pp.send("x")
        start = self.calls[0]
        conn = store.connect()
        self.addCleanup(conn.close)
        rows = store.typed_messages(conn, start[start.index("--session") + 1], "2000-01-01T00:00:00Z")
        self.assertEqual([(w["driver"], w["text_sha256"]) for w in rows], [("auto", usage_split.text_hash(start[start.index("--message") + 1]))])

    def test_a_broken_database_does_not_hold_the_push(self):
        place = pp.workroot.LaunchPlan("/w", "/w/.claude-afclaude", "/w")
        with mock.patch.object(store, "connect", side_effect=store.DBUnavailable("gone", "missing")), \
                mock.patch.object(pp, "_place", REAL_PLACE), \
                mock.patch.object(pp.host, "host_config", lambda: {"roots": ["/old", "/w"], "config_dirs": {"afc": "/w/.claude-afclaude", "x": "/w/y"}}), \
                mock.patch.object(pp, "_transcript", side_effect=self.transcript) as read:
            self.assertEqual(pp.send("the database is broken"), pp.SENT)
            self.assertEqual(read.call_args.args[1], place)
            with mock.patch.object(pp.host, "host_config", lambda: {"config_dirs": {}}):
                self.assertIn(pp.FAILED, pp.send("x"))          # never a guessed folder

    def test_over_the_bridge_the_sessions_own_folder_is_read(self):
        """No session row names it (a new install, a broken database): the readers' listing would not see it."""
        import base64
        import txsource
        sid = "11111111-2222-3333-4444-555555555555"
        line = tool(True, "ok").encode() + b"\n"
        asked = []

        def call(argv):
            asked.append(argv[:2])
            if argv[0] == "transcripts":
                return {"files": [{"path": f"-w/{sid}/subagents/agent-1.jsonl"}, {"path": f"-w/{sid}.jsonl"}]}
            off, n = int(argv[3]), 40
            return {"size": len(line), "data": base64.b64encode(line[off:off + n]).decode()}
        with mock.patch.object(txsource, "_call", side_effect=call), \
                mock.patch.object(txsource.host, "host_config", lambda: {"config_dirs": {"afc": "/w/c"}}), \
                mock.patch.object(store, "connect", side_effect=store.DBUnavailable("gone", "missing")):
            self.assertEqual(pp.outcome(txsource.new_session_text(sid, "/w/c").splitlines()), pp.SENT)
            self.assertIsNone(txsource.new_session_text(sid[:-1] + "6", "/w/c"))
            with self.assertRaises(txsource.TxError):
                txsource.new_session_text(sid, "/other")
        self.assertEqual({a[1] for a in asked}, {"afc"})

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
        with mock.patch.object(pp, "_end_left_over") as end:
            self.assertIn("cut off", pp.tick())
        end.assert_called_once()                               # no further try ends the session the cut-off one left
        self.assertEqual(self.pushed, [])

    def test_the_runners_own_start_queues_before_its_socket_is_there(self):
        """A push takes a minute and a half: sent directly, two alerts of a boot would hold the start past the watchdog's limit."""
        with mock.patch("runner.wake", lambda: False):
            with pp.runner_boot():
                self.assertEqual(notify.notify("the previous runner did not exit cleanly", "x"), pp.WAITING)
            self.assertEqual((self.pushed, len(self.waiting())), ([], 1))
            self.assertIsNone(pp.enqueue("later", "s"))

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
