#!/usr/bin/env python3
"""Offline tests for the expired Claude login as a handled state (D-685): no failure pause from any place that finds it,
one message per expiry, nothing that needs Claude started while it lasts, and after the sign-in the missed window start,
the run-now requests and the messages go on by themselves. Every other failure pauses as before. The triage's side is in
test_inbox (TriageRetry), the rc thread's in test_dispatcher, the usage read's in test_claude_auth."""
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import claude_auth  # noqa: E402
import dispatcher  # noqa: E402
import export_quickview as qv  # noqa: E402
import failstop  # noqa: E402
import hostcheck  # noqa: E402
import inbox  # noqa: E402
import inbox_worker as iw  # noqa: E402
import keepalive as ka  # noqa: E402
import models  # noqa: E402
import owner_text  # noqa: E402
import run_now  # noqa: E402
import runner  # noqa: E402
import runner_jobs  # noqa: E402
import runner_state  # noqa: E402
import schedule  # noqa: E402
import store  # noqa: E402
import usage_review  # noqa: E402
import usage_sampler  # noqa: E402
import test_run_now as trn  # noqa: E402
import test_window_ping as twp  # noqa: E402

FOUND = "Failed to authenticate: OAuth session expired and could not be refreshed"
NIGHT, S2, SID = twp.NIGHT, twp.S2, twp.SID
MIN5 = timedelta(minutes=5)


def sign_in():
    for place in (claude_auth.DEFAULT, claude_auth.OWN):
        claude_auth.record_ok("test", ka.USAGE_STATE_FILE, place=place)


def expire(place=claude_auth.DEFAULT, now=None):
    claude_auth.record_expired("usage read", FOUND, ka.USAGE_STATE_FILE, now, place=place)


def paused():
    return failstop.paused()["paused"]


def refusal(at, text="Please run /login · API Error: 401"):
    return {"type": "assistant", "uuid": "e1", "timestamp": at.isoformat(), "isApiErrorMessage": True,
            "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": text}]}}


class Clean(unittest.TestCase):
    def setUp(self):
        ka.USAGE_STATE_FILE = runner_state.live_path("keepalive.usage_refresh")
        testenv.unpause()
        doc = runner_state.load(claude_auth.COMPONENT, ka.USAGE_STATE_FILE)
        doc[claude_auth.KEY] = {"expired": False}            # earlier tests' sign-ins out
        runner_state.save(claude_auth.COMPONENT, doc, ka.USAGE_STATE_FILE)
        self.addCleanup(testenv.unpause)
        self.addCleanup(sign_in)
        self.addCleanup(ka.LAST_REFRESH.clear)
        self.told = []
        for mod, name in ((failstop, "_notify"), (ka, "alert")):
            p = mock.patch.object(mod, name, lambda s, b="": self.told.append(s))
            p.start()
            self.addCleanup(p.stop)

    def transcript(self, *entries):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        self.addCleanup(os.unlink, path)
        with os.fdopen(fd, "w") as fh:
            fh.writelines(json.dumps(e) + "\n" for e in entries)
        return path


class Door(Clean):
    """failstop.fail with the login's subject."""

    def report(self, component="sampler", subject=claude_auth.SUBJECT):
        return failstop.fail(component, subject, "d", log=lambda m: None)

    def test_one_message_per_expiry_from_all_callers_and_no_pause(self):
        expire()
        for c in ("sampler", "keepalive", "dispatcher", "inbox", "usage_review"):
            self.assertTrue(self.report(c)["waits_login"])
            expire()                                       # the next refused call keeps the expiry
        self.assertEqual((self.told, paused()), ([claude_auth.SUBJECT], False))

    def test_expired_twice_is_told_twice(self):
        for _ in range(2):
            expire()
            self.report()
            sign_in()
        self.assertEqual(self.told, [claude_auth.SUBJECT] * 2)

    def test_the_other_folder_expiring_later_is_told_too(self):
        expire()
        self.report()
        expire(claude_auth.OWN)
        self.report()
        self.assertEqual(len(self.told), 2)

    def test_without_the_state_it_is_a_failure_as_before(self):
        self.report()
        self.assertEqual(self.told, ["AFClaude STOPPED: " + claude_auth.SUBJECT])
        self.assertTrue(paused())

    def test_a_state_that_can_not_be_written_or_read_pauses(self):
        expire()
        with mock.patch.object(claude_auth, "note_told", lambda *a, **kw: False):
            self.assertNotIn("waits_login", self.report())
        self.assertTrue(paused())
        testenv.unpause()
        with mock.patch.object(runner_state, "load_failed", lambda component=None: "x"):
            self.assertNotIn("waits_login", self.report())
        self.assertTrue(paused())

    def test_another_failure_meanwhile_pauses_and_the_sign_in_does_not_lift_it(self):
        expire()
        self.report()
        self.report(subject="/usage breakdown parsing failed")
        self.assertTrue(paused())
        sign_in()
        self.report("keepalive", "another")
        self.assertIn("/usage breakdown parsing failed", failstop.paused()["reason"])
        self.assertNotIn(claude_auth.SHORT, failstop.paused()["reason"])

    def test_the_job_wrappers_do_not_count_it_as_a_failure(self):
        expire()
        reports = runner_jobs._Reports()
        with mock.patch.object(failstop, "fail", failstop.fail):
            reports.install()
            failstop.fail("sampler", claude_auth.SUBJECT, log=lambda m: None)
            self.assertEqual(reports.subjects, [])
            failstop.fail("sampler", "other", log=lambda m: None)
            self.assertEqual(reports.subjects, ["other"])
        with run_now._counting_reports() as seen:
            failstop.fail("sampler", claude_auth.SUBJECT, log=lambda m: None)
        self.assertEqual(seen, [])


class Places(Clean):
    def test_the_sampler_ends_ok_for_the_login_only(self):
        expire()
        for why, rc, stops in ((claude_auth.SUBJECT, 0, False), (ka.USAGE_FAILED, 1, True)):
            with mock.patch.object(usage_sampler, "sample", side_effect=failstop.Failed(why, "x")), \
                    mock.patch.object(usage_sampler, "log", lambda m: None):
                self.assertEqual(usage_sampler.main([]), rc)
            self.assertEqual(paused(), stops)
        testenv.unpause()
        with mock.patch.object(usage_sampler, "sample", return_value=[(claude_auth.SUBJECT, "haiku")]), \
                mock.patch.object(usage_sampler, "log", lambda m: None):
            self.assertEqual(usage_sampler.main([]), 0)         # the Haiku judgement's
        self.assertFalse(paused())

    def test_a_reading_during_a_run(self):
        expire()
        import run_metrics
        with mock.patch.object(run_metrics, "watch_sample", side_effect=failstop.Failed(claude_auth.SUBJECT, "x")):
            ka.watch_run_usage(SID, NIGHT)
        self.assertFalse(paused())
        self.assertEqual(len(self.told), 1)

    def outcome(self, name, login=None):
        return hostcheck.Outcome(name, True, "fail", "not logged in", "", 1, None, login)

    def test_the_host_check(self):
        conn = store.connect()
        self.addCleanup(conn.close)
        for bad, waits in (([self.outcome("logged_in", claude_auth.OWN)], True),
                           ([self.outcome("logged_in", claude_auth.OWN), self.outcome("tmux")], False),
                           ([self.outcome("logged_in")], False)):         # no answer: not an expired login
            sign_in()
            testenv.unpause()
            with mock.patch.object(hostcheck, "run_checks", return_value=bad), \
                    mock.patch.object(hostcheck, "record", return_value={}):
                why = hostcheck.run_pre_start(conn)
            self.assertEqual((why == claude_auth.WAITS, paused()), (waits, not waits))

    def test_a_review_waits_instead_of_failing(self):
        with mock.patch.object(ka, "fresh_usage", side_effect=AssertionError("no call while expired")):
            expire()
            q = usage_review.quota_check(NIGHT, "one-off usage")
        self.assertEqual((q["why"], q["until"]), (claude_auth.WAITS, NIGHT + usage_review.LOGIN_POSTPONE))

        def found(now, force=False):
            expire()
            ka.LAST_REFRESH.update(auth=FOUND)
        sign_in()
        with mock.patch.object(ka, "fresh_usage", found):
            self.assertEqual(usage_review.quota_check(NIGHT, "x")["why"], claude_auth.WAITS)
        sign_in()
        ka.LAST_REFRESH.clear()
        with mock.patch.object(ka, "fresh_usage", lambda now, force=False: None):
            with self.assertRaises(failstop.Failed):
                usage_review.quota_check(NIGHT, "x")

    def test_a_review_session_that_lost_the_login_is_started_again(self):
        now = NIGHT
        path = self.transcript(refusal(now - MIN5))
        with mock.patch.object(ka, "transcript_path", lambda sid: path), mock.patch.object(ka, "tmux_label", lambda sid: "t"), \
                mock.patch.object(usage_review, "finish_review", return_value={}), \
                mock.patch.object(usage_review, "retry_review") as retry:
            death = usage_review.review_death("r1", now)
            self.assertEqual(death["kind"], "login")
            usage_review.handle_death({}, now, {"review_id": "r1", "reviews": ["usage"]}, death)
        self.assertEqual(retry.call_args.args[2:4], (now + usage_review.LOGIN_POSTPONE, 1))      # no attempt used up
        self.assertEqual((self.told, paused()), ([claude_auth.SUBJECT], False))

    def test_the_model_check_asks_nobody(self):
        expire()
        conn = store.connect()
        self.addCleanup(conn.close)
        ask = mock.Mock(side_effect=AssertionError("asked"))
        self.assertIn(claude_auth.WAITS, models.check(conn, ask=ask, force=True))

    def test_the_dispatcher_continues_nothing(self):
        expire()
        conn = store.connect()
        self.addCleanup(conn.close)
        p = dispatcher.Pass(conn, dispatcher.load_config(), {"sessions": {}, "handled": {}, "alerted": {}}, NIGHT, True,
                            usage_getter=mock.Mock(side_effect=AssertionError("usage read")))
        with mock.patch.object(p, "stalled_candidates", lambda excluded: [({"session_id": SID}, "k")]):
            rep = p.run()
        self.assertTrue(any(claude_auth.WAITS in s for s in rep["skip"]), rep["skip"])

    def test_the_card_says_it_waits_and_no_pause_is_shown(self):
        expire()
        self.report = failstop.fail("sampler", claude_auth.SUBJECT, log=lambda m: None)
        card = qv.auth_block()
        self.assertEqual(card["owner"]["title"], "AFClaude waits for your Claude sign-in")
        self.assertIn("claude auth login", card["owner"]["text"])
        self.assertFalse(qv.automation_block()["paused"])
        self.assertNotIn("paused", owner_text.push_line(claude_auth.SUBJECT))


class DuringARun(Clean):
    """keepalive.watch_pass: the running session's turn was refused for its login."""

    def watch(self, entry, now):
        path = self.transcript(entry)
        with mock.patch.object(ka, "transcript_path", lambda sid: path), mock.patch.object(ka, "note_chat_run"):
            ka.watch_pass(SID, now, ka.load_state())

    def test_told_once_and_not_again_after_the_sign_in(self):
        now = ka._now()
        for _ in range(3):
            self.watch(refusal(now - MIN5), now)
        self.assertEqual((self.told, paused()), ([claude_auth.SUBJECT], False))
        self.assertTrue(claude_auth.is_expired(ka.USAGE_STATE_FILE, claude_auth.sessions_place()))
        sign_in()
        self.watch(refusal(now - MIN5), now)              # the old refusal is still the last message
        self.assertFalse(claude_auth.is_expired(ka.USAGE_STATE_FILE))

    def test_another_api_error_is_no_login_problem(self):
        now = ka._now()
        self.watch(refusal(now - MIN5, "API Error: 529 overloaded"), now)
        self.assertFalse(claude_auth.is_expired(ka.USAGE_STATE_FILE))


class WindowStart(twp.WindowPing):
    """A session-window start missed for the login is made up by the postponed start, with every check."""

    def setUp(self):
        super().setUp()
        ka.USAGE_STATE_FILE = runner_state.live_path("keepalive.usage_refresh")
        sign_in()
        self.addCleanup(sign_in)
        self.addCleanup(ka.LAST_REFRESH.clear)
        self.reads, self.checks = [], []
        ka.fresh_usage = lambda now, force=False: self.reads.append(now) or self.usage
        self.key = schedule.start_key(NIGHT)
        p = mock.patch.object(hostcheck, "pre_start", lambda conn: self.checks.append(1))
        p.start()
        self.addCleanup(p.stop)

    def recheck(self, at):
        st = ka.load_state()
        return ka.deferred_window_start_pass(SID, at, st, twp.armed())

    def test_expired_before_the_start_then_made_up_after_the_sign_in(self):
        self.decision["last_mile"] = True
        at = NIGHT + timedelta(seconds=5)
        expire()
        d = self.start(at)
        self.assertEqual((d["go"], d["postpone"], d["recheck_at"]), (False, True, at + MIN5))
        self.assertIn(claude_auth.WAITS, d["reason"])
        for n in range(1, 4):
            self.assertEqual(self.recheck(at + n * MIN5), at + (n + 1) * MIN5)
        self.assertEqual((self.reads, self.checks, self.calls, self.fired), ([], [], [], []))     # nothing was tried
        sign_in()
        with mock.patch.object(ka, "run_timing", lambda *a: None), mock.patch.object(ka, "_timing_row", lambda *a: ("GO", "t")), \
                mock.patch.object(ka, "_timing_why", lambda t: ""):
            self.assertIsNone(self.recheck(at + 4 * MIN5))
        self.assertEqual((len(self.fired), len(self.checks), len(self.reads)), (1, 1, 1))
        self.assertEqual(self.fired[0][0]["uuid"], self.key)
        self.assertEqual((self.alerts, paused()), ([], False))

    def test_the_week_is_still_checked(self):
        at = NIGHT + timedelta(seconds=5)
        expire()
        self.start(at)
        sign_in()
        self.decision.update(go=False, reason="HOLD: the week is full")
        self.assertIsNone(self.recheck(at + MIN5))
        self.assertEqual(self.fired, [])

    def test_never_past_the_next_start(self):
        at = NIGHT + timedelta(seconds=5)
        expire()
        self.start(at)
        self.assertIsNone(self.recheck(S2 - timedelta(minutes=2)))
        self.assertEqual(ka.load_deferred(), {})

    def test_found_by_the_checks_or_the_usage_read(self):
        at = NIGHT + timedelta(seconds=5)
        with mock.patch.object(hostcheck, "pre_start", lambda conn: claude_auth.WAITS):
            self.assertTrue(self.start(at)["postpone"])

        def found(now, force=False):
            expire()
            ka.LAST_REFRESH.update(auth=FOUND)
        ka.fresh_usage = found
        self.assertTrue(self.start(at)["postpone"])
        sign_in()
        self.assertEqual(self.recheck(at + MIN5), at + 2 * MIN5)
        self.assertFalse(paused())
        ka.LAST_REFRESH.clear()
        sign_in()
        ka.fresh_usage = lambda now, force=False: None          # any other failed reading drops it as before
        self.assertIsNone(self.recheck(at + 2 * MIN5))
        self.assertEqual(ka.load_deferred(), {})

    def test_the_ping_that_finds_it_pauses_nothing(self):
        self.reply = subprocess.CompletedProcess([], 1, json.dumps({"type": "result", "is_error": True, "result": FOUND}), "")
        self.start()                                            # planned late: the ping goes out
        self.assertTrue(claude_auth.is_expired(ka.USAGE_STATE_FILE))
        self.assertFalse(paused())


# the inherited ping tests run in test_window_ping
for _n in [n for n in dir(twp.WindowPing) if n.startswith("test_")]:
    setattr(WindowStart, _n, None)


class Start(Clean):
    """handle_fire / _fire_start."""

    def test_the_gate_holds_a_start_without_marking_it_handled(self):
        expire()
        st = ka.load_state()
        r = ka.handle_fire(SID, {"uuid": "k1", "timestamp": NIGHT}, "r", st, twp.armed())
        self.assertEqual(r, ka.LOGIN_WAITS)
        self.assertNotIn("k1", st["handled"])
        self.assertEqual(ka.start_retry(r), MIN5)

    def fire(self, entry):
        path, real = self.transcript(entry), ka.verify_reply
        st = {"handled": {}, "fires": {}}
        empty = {"inbox_held": (None, []), "inbox_notes": (None, []), "start_insert_line": (None, []), "project_of": None,
                 "launch_cwd": "", "run_pace_text": "", "_fire_usage": {}, "nightly_tasks_due": (None, []),
                 "fire": (0, "", ""), "usage_cache_checked": {}, "agent_entries": [], "transcript_path": path,
                 "file_size": 0, "adopted_hint": ""}
        with mock.patch.multiple(ka, save_state=mock.DEFAULT, progress_note=mock.DEFAULT, _sleep=mock.DEFAULT,
                                 **{k: mock.Mock(return_value=v) for k, v in empty.items()}), \
                mock.patch.object(ka, "verify_reply", lambda p, since: real(p, since, timedelta(seconds=0.05))), \
                mock.patch.object(ka.time, "sleep"):
            r = ka._fire_start(SID, {"uuid": "k", "budget": "b"}, "r", st, twp.armed(), "k", "n", "send-keys")
        return r, st

    def test_a_session_refused_for_the_login_is_started_again_later(self):
        r, st = self.fire(refusal(ka._now() + MIN5))
        self.assertEqual((r, st), (ka.LOGIN_WAITS, {"handled": {}, "fires": {"n": 0}}))
        self.assertEqual((self.told, paused()), ([claude_auth.SUBJECT], False))

    def test_any_other_missing_reply_is_a_failure(self):
        r, st = self.fire(refusal(ka._now() + MIN5, "API Error: 500"))
        self.assertIsNone(r)
        self.assertEqual(st["handled"]["k"]["result"], "no-reply-within-timeout")
        self.assertTrue(paused())


class Messages(Clean):
    """A "now" message while the sessions' login is expired."""

    def test_held_without_a_deadline_then_counted_from_the_sign_in(self):
        m = {"session_id": SID}
        self.assertEqual(inbox.held_deadline(m, NIGHT - timedelta(days=3), NIGHT)[0], True)
        expire(claude_auth.sessions_place())
        self.assertEqual(iw.delivery_hold(SID, "/nowhere", NIGHT), (iw.HOLD_SIGNIN, ""))
        self.assertEqual(inbox.held_deadline(m, NIGHT - timedelta(days=3), NIGHT), (False, None))
        claude_auth.record_ok("test", ka.USAGE_STATE_FILE, NIGHT, place=claude_auth.sessions_place())
        self.assertGreaterEqual(inbox.held_deadline(m, NIGHT - timedelta(days=3), NIGHT)[1], NIGHT)


    def test_a_message_whose_turn_was_refused_goes_in_again(self):
        now = ka._now()
        conn = store.connect()
        self.addCleanup(conn.close)
        act = lambda name, actor="runner:inbox", via="runner", **p: actions.perform(conn, name, p, actor=actor, via=via)   # noqa: E731
        m = act("inbox.post", "cli", "cli", text="hi", session_id=SID)
        act("inbox.triage", message_id=m["id"], verdict="now", reason="r", cost_usd=None, usage=None)
        user = {"type": "user", "timestamp": now.isoformat(), "message": {"role": "user", "content": inbox.marker(m["id"])}}
        for entries, want, status in (([user], "pending", "delivered"), ([user, refusal(now + timedelta(seconds=9))], "held", "pending")):
            if store.get_inbox(conn, m["id"])["status"] == "pending":
                act("inbox.deliver", message_id=m["id"], plan="send-keys")
            path = self.transcript(*entries)
            entry = {"msg": m["id"], "path": path, "offset": 0, "at": store.iso(now), "deadline": store.iso(now + MIN5)}
            with mock.patch.object(ka, "transcript_path", lambda sid: path):
                self.assertEqual(iw.check_verify(conn, entry, now + timedelta(seconds=20)), want)
            self.assertEqual(store.get_inbox(conn, m["id"])["status"], status)
        self.assertEqual((self.told, paused()), ([claude_auth.SUBJECT], False))
        self.assertEqual(iw.after_seen(conn, dict(entry, at=None), now), "seen")      # an entry from before


class RunNow(trn.Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(ka, "USAGE_STATE_FILE", runner_state.live_path("keepalive.usage_refresh"))
        p.start()
        self.addCleanup(p.stop)

    def test_the_request_stays_open_and_starts_after_the_sign_in(self):
        expire()
        r = self.request("work_on_now", "alpha")
        row, note = self.decide(r)
        self.assertEqual((row["status"], note, self.fired, self.alerts), ("open", run_now.WAITS, [], []))
        sign_in()
        self.assertEqual(self.decide(r)[0]["status"], "started")

    def test_found_by_the_start_itself(self):
        r = self.request("work_on_now", "alpha")
        with mock.patch.object(ka, "_fire_start", lambda *a: ka.LOGIN_WAITS):
            self.assertEqual(self.decide(r)[0]["status"], "open")
        self.assertEqual(self.decide(r)[0]["status"], "started")


class Requests(trn.RunnerJob):
    """The runner holds them, and runs one that waited again."""

    async def test_held_while_expired_and_run_again_after_it(self):
        line = json.dumps({"status": runner_jobs.WAITS_LOGIN, "note": run_now.WAITS}) + "\n"
        r = self.runner(lambda: runner.ChildOutcome(0, line, "", False))
        a, stop = self.add(), self.add("sprint_stop")
        r._login_expired = lambda: True
        self.assertEqual([d.key for d in r.plan(self.now)], [str(stop["id"])])        # it needs no Claude
        r._login_expired = lambda: False
        for n in range(1, 3):                                        # found expired by its run, twice
            due = next(d for d in r.plan(self.now) if d.key == str(a["id"]))
            r.start(due, self.now)
            await r.tasks[f"request {a['id']}"]
            self.assertEqual(store.get_request(self.conn, a["id"])["status"], "open")
            self.assertEqual([x["status"] for x in store.key_runs(self.conn, "request", str(a["id"]))], ["interrupted"] * n)
        self.assertEqual(self.fails, [])


for _n in [n for n in dir(trn.RunnerJob) if n.startswith("test_")]:
    setattr(Requests, _n, None)


class Probe(Clean):
    """keepalive.login_probe_tick: the sign-in is noticed by a real call in each folder."""

    def tick(self, now):
        with mock.patch.object(runner, "wake") as wake:
            return ka.login_probe_tick(now, None), wake.called

    def test_nothing_while_the_login_works(self):
        with mock.patch.object(ka, "poke_auth", side_effect=AssertionError("asked")):
            self.assertEqual(self.tick(NIGHT), ({"note": ""}, False))

    def test_the_default_folder_every_five_minutes(self):
        expire(now=NIGHT)
        bad = subprocess.CompletedProcess([], 1, json.dumps({"type": "result", "is_error": True, "result": FOUND}), "")
        good = subprocess.CompletedProcess([], 0, twp.OK_JSON, "")
        calls = []
        with mock.patch.object(ka.host, "run_on_host", lambda *a, **kw: calls.append(1) or answers.pop(0)):
            answers = [bad, bad, good]
            self.assertEqual(self.tick(NIGHT + MIN5), ({"note": claude_auth.WAITS}, False))
            self.assertEqual(self.tick(NIGHT + 2 * MIN5 - timedelta(seconds=5))[1], False)
            self.assertEqual(self.tick(NIGHT + 3 * MIN5), ({"note": "the Claude login works again"}, True))
        self.assertEqual((len(calls), self.told, paused()), (3, [claude_auth.SUBJECT], False))
        self.assertFalse(claude_auth.is_expired(ka.USAGE_STATE_FILE))

    def test_afclaudes_own_folder_every_quarter_of_an_hour(self):
        expire(claude_auth.OWN, NIGHT)
        seen = []
        with mock.patch.object(hostcheck, "own_login_works", lambda: seen.append(1) or answers.pop(0)):
            answers = [(False, "no reply"), (True, "replied")]
            self.tick(NIGHT + MIN5)
            self.assertEqual(seen, [])
            self.tick(NIGHT + 3 * MIN5)
            self.tick(NIGHT + 4 * MIN5)
            self.assertEqual(len(seen), 1)
            self.assertTrue(self.tick(NIGHT + 6 * MIN5)[1])
        self.assertFalse(claude_auth.is_expired(ka.USAGE_STATE_FILE))

    def test_own_login_works_by_a_real_turn_only(self):
        for place, res, want in ((types.SimpleNamespace(cwd="/w", config_arg="/w/c"), "ok", True),
                                 (types.SimpleNamespace(cwd="/w", config_arg="/w/c"), "fail", False),
                                 (types.SimpleNamespace(cwd="/w", config_arg=None), None, True)):
            with mock.patch.object(hostcheck.actions, "launch_plan", lambda *a: place), \
                    mock.patch.object(hostcheck, "haiku_turn", lambda *a, **kw: hostcheck.Result(res)):
                self.assertEqual(hostcheck.own_login_works()[0], want)

    def test_a_cache_from_before_the_expiry_proves_nothing(self):
        u = {"fetched_at": NIGHT - timedelta(seconds=20), "session": {"percent": 1.0}}
        expire(now=NIGHT - timedelta(seconds=5))
        with mock.patch.object(ka, "read_usage_cache", lambda: u), mock.patch.object(ka, "refresh_usage", lambda cwd=None: (0, "")):
            ka.refresh_usage_checked(now=NIGHT)
            self.assertTrue(claude_auth.is_expired(ka.USAGE_STATE_FILE))
            u["fetched_at"] = NIGHT
            ka.refresh_usage_checked(now=NIGHT)
        self.assertFalse(claude_auth.is_expired(ka.USAGE_STATE_FILE))


if __name__ == "__main__":
    unittest.main()
