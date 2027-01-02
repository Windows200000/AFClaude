#!/usr/bin/env python3
"""Offline tests for sprint mode S2 (docs/sprint_plan.md §3.2, §3.9; D-309, D-402, D-403, D-412): the pure plan
(sprint.observe / next_act / next_try) and the job itself (keepalive.plan_sprint_act in the watch tick, _act_sprint)
as the runner calls them, against a fake session (World): a transcript file, a usage meter and a clock of its own; what
is typed lands in the transcript and is answered, or not. No claude, no tmux, no live DB."""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402  (hermetic DB / data dir)
import actions  # noqa: E402
import failstop  # noqa: E402
import keepalive as ka  # noqa: E402
import run_metrics  # noqa: E402
import runner  # noqa: E402
import runner_state  # noqa: E402
import sprint  # noqa: E402
import store  # noqa: E402
import test_runner  # noqa: E402  (its fake outcome and schedule)

UTC = timezone.utc
SID = "5b5b5b5b-0000-4000-8000-000000000001"
NEW = "5b5b5b5b-1111-4000-8000-000000000002"          # the session after a hand-off + /clear
T0 = datetime(2026, 12, 22, 4, 0, tzinfo=UTC)         # 05:00 Berlin
RESET = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)      # 09:00 Berlin, as on 22.12.
WEEK = T0 + timedelta(days=4)
MIN = timedelta(minutes=1)
WARM = 50 * MIN
GRACE = timedelta(seconds=90)
OPEN = sprint.Record(started=True)


def at(minutes):
    return T0 + minutes * MIN


class Plan(unittest.TestCase):
    """sprint.py's pure plan."""

    def act(self, rec, seen, now, status="open"):
        rec = sprint.observe(rec, seen, now)
        a = sprint.next_act(7, status, T0, rec, seen, now, keepwarm=WARM, grace=GRACE)
        return a and (a.kind, a.at)

    def test_the_start_waits_for_an_idle_session_and_for_a_limit(self):
        new = sprint.Record()
        self.assertEqual(self.act(new, sprint.Seen(), at(0)), ("start", at(0)))
        self.assertIsNone(self.act(new, sprint.Seen(at(0), running=True), at(1)))
        limited = sprint.Seen(at(0), notice_at=at(1), notice_reset=RESET)
        self.assertEqual(self.act(new, limited, at(2)), ("start", RESET + GRACE))

    def test_a_ping_is_due_after_the_silence_only(self):
        seen = sprint.Seen(at(10), cached_reset=RESET)
        self.assertEqual(self.act(OPEN, seen, at(20)), ("ping", at(60)))
        self.assertIsNone(self.act(OPEN, sprint.Seen(at(10), running=True, cached_reset=RESET), at(20)))
        self.assertEqual(self.act(OPEN, sprint.Seen(at(55), cached_reset=RESET), at(60)), ("ping", at(105)))

    def test_the_resume_is_the_keep_warm_when_it_comes_soon(self):
        seen = sprint.Seen(RESET - 20 * MIN, cached_reset=RESET)
        self.assertEqual(self.act(OPEN, seen, RESET - 10 * MIN), ("resume", RESET + GRACE))
        seen = sprint.Seen(RESET - 53 * MIN, cached_reset=RESET)          # 54.5 min: no ping 4 min before it
        self.assertEqual(self.act(OPEN, seen, RESET - 10 * MIN), ("resume", RESET + GRACE))
        seen = sprint.Seen(RESET - 58 * MIN, cached_reset=RESET)          # 59.5 min: too close to the cache's end
        self.assertEqual(self.act(OPEN, seen, RESET - 10 * MIN), ("ping", RESET - 8 * MIN))

    def test_a_limit_holds_everything_until_its_reset(self):
        seen = sprint.Seen(at(10), notice_at=at(15), notice_reset=RESET, cached_reset=RESET)
        for now in (at(100), RESET, RESET + MIN, RESET + 5 * MIN):         # also in the grace after it: no overdue ping
            self.assertEqual(self.act(OPEN, seen, now), ("resume", RESET + GRACE))
        self.assertEqual(self.act(sprint.Record(), seen, RESET + MIN), ("start", RESET + GRACE))

    def test_a_passed_reset_stays_due_until_a_sprint_message_was_answered(self):
        rec = sprint.Record(window=RESET, started=True)
        later = RESET + timedelta(hours=5)
        seen = sprint.Seen(RESET - 30 * MIN, cached_reset=later)           # another session opened the next window
        self.assertEqual(self.act(rec, seen, RESET + 200 * MIN), ("resume", RESET + GRACE))
        for m in (0, 1, 3, 20):                    # the session's own requests don't settle it: it idles now
            seen = sprint.Seen(RESET + m * MIN, cached_reset=later)
            self.assertEqual(self.act(rec, seen, RESET + 30 * MIN), ("resume", RESET + GRACE))
            self.assertEqual(sprint.observe(rec, seen, RESET + 30 * MIN).window, RESET)
        seen = sprint.Seen(RESET + 20 * MIN, running=True, cached_reset=later)
        self.assertIsNone(self.act(rec, seen, RESET + 21 * MIN))            # it works by itself: only deferred
        seen = sprint.Seen(RESET + 2 * MIN, cached_reset=later)
        before = sprint.Record(window=RESET, started=True, sent=RESET - MIN)     # read before the reset: at the stop
        self.assertEqual(self.act(before, seen, RESET + 3 * MIN), ("resume", RESET + GRACE))
        sent = sprint.Record(window=RESET, started=True, sent=RESET + 2 * MIN)
        self.assertEqual(self.act(sent, seen, RESET + 3 * MIN), ("ping", RESET + 52 * MIN))
        self.assertEqual(sprint.observe(sent, seen, RESET + 3 * MIN).window, later)

    def test_a_request_after_the_notice_ends_the_limit(self):
        rec = sprint.Record(window=RESET, full_until=RESET, full_at=at(15), started=True)
        self.assertEqual(self.act(rec, sprint.Seen(at(40), cached_reset=RESET), at(50)), ("ping", at(90)))

    def test_only_an_open_sprint_is_driven(self):
        for status in ("ended", "failed"):
            self.assertIsNone(self.act(OPEN, sprint.Seen(at(0)), at(300), status))

    def test_waiting_for_the_extra_reset(self):
        """§3.6: the usage every 5 min, whatever the session does; the week-full message once, then the pings, both
        only while the session can answer and its cache is warm."""
        def act(rec, seen, now):
            a = sprint.next_act(7, "waiting_extra_reset", T0, rec, seen, now, keepwarm=WARM, grace=GRACE)
            return a.kind, a.at

        def rec(minute, week=99.0, session=60.0, **kw):
            return sprint.Record(started=True, last=sprint.Reading(at(minute), session, None, week, None), **kw)
        idle = sprint.Seen(at(8))
        self.assertEqual(act(OPEN, idle, at(10)), ("check", at(10)))
        self.assertEqual(act(rec(10), idle, at(11)), ("week_full", at(11)))
        self.assertEqual(act(rec(10), idle, at(15)), ("check", at(15)))
        self.assertEqual(act(rec(10, told=True), idle, at(11)), ("check", at(15)))
        self.assertEqual(act(rec(55, told=True), idle, at(56)), ("ping", at(58)))
        blank = sprint.Seen(at(8), cached=sprint.Reading(at(11), 60.0, None, None, None))       # no weekly %: no reading
        for r, seen in ((rec(10, week=100.0), idle), (rec(10, week=100.0), blank), (rec(10, session=100.0), idle), (rec(10), sprint.Seen(at(8), running=True)),
                        (rec(10), sprint.Seen(at(-51))), (rec(10), sprint.Seen()), (rec(10, full_until=RESET, full_at=at(9)), idle)):
            self.assertEqual(act(r, seen, at(11)), ("check", at(15)))
        self.assertEqual(act(rec(10), sprint.Seen(at(8), cached=sprint.Reading(at(11), 60.0, None, 100.0, None)), at(12)),
                         ("check", at(15)))
        keys = {sprint.next_act(7, "waiting_extra_reset", T0, rec(m), sprint.Seen(), at(m), keepwarm=WARM, grace=GRACE).key
                for m in (10, 15, 20)}
        self.assertEqual(len(keys), 3)

    def test_the_end_message_is_for_a_session_still_at_it(self):
        def end(seen, now, rec=OPEN, ended=at(0)):
            a, why = sprint.next_end(7, ended, rec, seen, now)
            return a.kind if a else why
        self.assertEqual(end(sprint.Seen(at(-3)), at(0)), "end")
        self.assertIsNone(end(sprint.Seen(at(0), running=True), at(120)))                 # it waits for the turn's end
        self.assertIn("quiet", end(sprint.Seen(at(-61)), at(0)))
        self.assertIn("quiet", end(sprint.Seen(at(299)), at(301)))
        self.assertIn("quiet", end(sprint.Seen(), at(0)))
        self.assertIn("limit", end(sprint.Seen(at(-3), notice_at=at(-2), notice_reset=RESET), at(0)))
        self.assertIn("limit", end(sprint.Seen(at(-3)), at(0), sprint.Record(started=True, full_until=RESET, full_at=at(-1))))
        self.assertIn("not started", end(sprint.Seen(at(-3)), at(0), sprint.Record()))

    def test_a_usage_reset_early_makes_the_resume_due(self):
        def rd(minute, session, week, reset=RESET):
            return sprint.Reading(at(minute), session, reset, week, WEEK)
        limited = sprint.Record(window=RESET, full_until=RESET, full_at=at(20), started=True, last=rd(19, 100.0, 60.0))
        notice = dict(notice_at=at(20), notice_reset=RESET)
        seen = sprint.Seen(at(18), cached_reset=RESET + 60 * MIN, cached=rd(30, 3.0, 5.0, RESET + 60 * MIN), **notice)
        got = sprint.observe(limited, seen, at(31))
        self.assertEqual((got.window, got.full_until, got.lifted), (at(30), None, at(30)))
        self.assertEqual(self.act(limited, seen, at(31)), ("resume", at(30) + GRACE))
        self.assertEqual(self.act(got, seen, at(32)), ("resume", at(30) + GRACE))         # the notice before it is void
        again = sprint.Seen(at(18), cached_reset=RESET, notice_at=at(40), notice_reset=RESET)
        self.assertEqual(self.act(got, again, at(41)), ("resume", RESET + GRACE))         # one after it is not
        # below a limit (it idles at the stop), with time left in its window
        idle = sprint.Record(window=RESET, started=True, last=rd(19, 93.0, 60.0))
        self.assertEqual(self.act(idle, sprint.Seen(at(18), cached=rd(30, 2.0, 60.0)), at(31)), ("resume", at(30) + GRACE))
        # no reset: a point less, an older reading, the scheduled reset itself
        for cached in (rd(30, 92.0, 60.0), rd(18, 2.0, 60.0), sprint.Reading(RESET - 2 * MIN, 0.0, RESET, 60.0, WEEK)):
            self.assertIsNone(sprint.observe(idle, sprint.Seen(at(18), cached=cached), RESET - 2 * MIN).lifted)

    def test_a_reset_that_moves_earlier_at_the_limit(self):
        limited = sprint.Record(window=RESET, full_until=RESET, full_at=at(20), started=True)
        cached = sprint.Reading(at(30), 100.0, at(90), 60.0, WEEK)
        self.assertEqual(self.act(limited, sprint.Seen(at(18), cached_reset=at(90), cached=cached), at(31)),
                         ("resume", at(90) + GRACE))

    def test_a_notice_just_after_its_reset_is_not_tomorrows(self):
        length = timedelta(hours=5)
        stale = sprint.notice_reset(RESET + MIN, RESET + timedelta(days=1), False, length)
        self.assertEqual(stale, RESET)
        self.assertEqual(sprint.notice_reset(at(0), RESET, False, length), RESET)
        self.assertEqual(sprint.notice_reset(at(0), WEEK, True, length), WEEK)

    def test_a_retry_waits_for_the_reply_of_the_attempt_before(self):
        wait = ka.VERIFY_TIMEOUT
        self.assertEqual(sprint.next_try(None, "k", False, wait), (0, None))
        self.assertEqual(sprint.next_try(sprint.Try("other", 2, at(0), True), "k", True, wait), (0, None))
        self.assertEqual(sprint.next_try(sprint.Try("k", 1, at(0), True), "k", True, wait), (1, at(0) + wait))
        self.assertEqual(sprint.next_try(sprint.Try("k", 1, at(0), True), "k", False, wait), (1, at(2)))
        self.assertEqual(sprint.next_try(sprint.Try("k", 1, at(0), False), "k", False, wait), (1, at(1)))
        slow = sprint.Try("k", 1, at(0), False, sprint.METER_RETRY)
        self.assertEqual(sprint.next_try(slow, "k", False, wait), (1, at(0) + sprint.METER_RETRY))
        self.assertGreaterEqual((sprint.TRIES - 1) * sprint.METER_RETRY, 15 * MIN)

    def test_a_reading_without_a_percentage_has_none(self):
        r = sprint.reading_from_usage({"session": {"percent": 0.0, "percent_missing": True, "resets_at": None},
                                       "weekly": {"percent": 0.0, "resets_at": None}}, T0)
        self.assertEqual((r.session_pct, r.week_pct), (None, 0.0))

    def test_the_job_keeps_the_constants_of_the_watcher(self):
        self.assertEqual(ka._round_reset(RESET + timedelta(milliseconds=700)), sprint._minute(RESET + timedelta(milliseconds=700)))
        self.assertLess(sprint.WARM_FOR, timedelta(hours=1))


class World(unittest.TestCase):
    """The fake session and its host; run(until) is the runner: the watch tick each minute, then the act when due."""

    def setUp(self):
        testenv.steady_db(self)
        self.addCleanup(testenv.unpause)
        testenv.clear_watch()
        self.addCleanup(testenv.clear_watch)
        self.dir = tempfile.mkdtemp(prefix="afclaude-sprint-job-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        testenv.set_setting("sprint_keepwarm_min", 50)
        proj = os.path.join(self.dir, "alpha")
        os.makedirs(proj)
        testenv.managed_project("alpha", SID, path=proj)
        self.now, self.sid = T0, SID
        self.session, self.week = 20.0, 30.0
        self.reset, self.week_reset = RESET, WEEK
        self.mode = "reply"                 # what a typed message gets: reply | silent | lost | limit | die
        self.typed, self.alerts, self.reads, self.logs = [], [], [], []
        self.usage_ok, self.owner, self.locked, self.preflight = True, None, False, (True, [], "send-keys")
        self.write(SID, "assistant", T0 - 10 * MIN)
        p = {
            "PROJECTS_DIR": self.dir, "STATE_FILE": os.path.join(self.dir, "st.json"),
            "PROGRESS_FILE": os.path.join(self.dir, "P.md"),
            "read_usage_cache": lambda: self.usage(), "fresh_usage": self.fresh, "_fire_usage": lambda: None,
            "budget_eval": lambda u, now, display=False: {"go": False, "postpone": False, "recheck_at": None,
                                                         "reason": "HOLD: test", "text": ""},
            "last_mile_next_start": lambda now, usage=None: None,
            "fillup_decision": lambda sid, now, usage=None: {"status": "off", "reason": "off"},
            "log": self.logs.append, "alert": lambda subject, body="": self.alerts.append((self.now, subject, body)),
            "preflight": lambda sid: self.preflight, "owner_typing": lambda sid, now: self.owner,
            "session_lock": lambda sid, wait=None: None if self.locked else object(), "release_lock": lambda fh: None,
            "note_late_clear": lambda sid, now: [], "current_session": lambda sid: self.sid,
            "agent_entries": lambda sid: [], "launch_cwd": lambda a, sid, path: proj, "rules_hooked": lambda cwd: True,
            "fire": self.fire, "verify_reply": self.verify,
        }
        for name, value in p.items():
            m = mock.patch.object(ka, name, value)
            m.start()
            self.addCleanup(m.stop)
        m = mock.patch.object(actions, "SPRINT_READY", True)
        m.start()
        self.addCleanup(m.stop)

    # ---- the fake session

    def path(self, sid):
        return os.path.join(self.dir, "alpha", f"{sid}.jsonl")

    def write(self, sid, kind, t, text="ok"):
        """One transcript entry at `t`: assistant (a model request), user, limit (the notice), tool (mid-turn)."""
        ts = t.isoformat().replace("+00:00", "Z")
        n = len(self.logs) if hasattr(self, "logs") else 0
        e = {"timestamp": ts, "uuid": f"u-{t.timestamp()}-{kind}-{n}", "sessionId": sid, "isSidechain": False}
        if kind == "user":
            e.update(type="user", message={"role": "user", "content": text})
        else:
            model = "<synthetic>" if kind == "limit" else "claude-opus-5-6"
            e.update(type="assistant", requestId=f"r-{t.timestamp()}", isApiErrorMessage=kind == "limit", message={
                "id": f"m-{t.timestamp()}-{kind}", "role": "assistant", "model": model,
                "stop_reason": "tool_use" if kind == "tool" else "stop_sequence" if kind == "limit" else "end_turn",
                "content": [{"type": "text", "text": text}],
                "usage": {"input_tokens": 2, "output_tokens": 5, "cache_read_input_tokens": 90000,
                          "cache_creation_input_tokens": 100}})
            if kind == "limit":
                e["error"] = "rate_limit"
        with open(self.path(sid), "a") as f:
            f.write(json.dumps(e) + "\n")
        os.utime(self.path(sid), (t.timestamp(), t.timestamp()))

    def limit(self, t):
        self.session = 100.0
        self.write(self.sid, "limit", t, f"You've hit your session limit · resets {self.reset:%-I:%M%p} (UTC)".replace("AM", "am")
                   .replace("PM", "pm"))

    def usage(self):
        if self.now >= self.reset and self.session_resets:
            self.session, self.reset = 0.0, self.reset + timedelta(hours=5)
        return {"fetched_at": self.now, "session": {"percent": self.session, "resets_at": self.reset},
                "weekly": {"percent": self.week, "resets_at": self.week_reset}}

    session_resets = True

    def fresh(self, now, force=False, display=False):
        self.reads.append((self.now, display))
        if not self.usage_ok:
            if not display:
                ka.fail_stop("usage reading failed", "test")
            return None
        return self.usage()

    def cache_of_age(self, minutes, until):
        """The live reading leaves the cache as it was, `minutes` old, until `until`."""
        real = self.fresh

        def fresh(now, force=False, display=False):
            u = real(now, force, display)
            return dict(u, fetched_at=self.now - minutes * MIN) if self.now < until else u
        return mock.patch.object(ka, "fresh_usage", fresh)

    def fire(self, sid, cwd, msg, plan, driver="auto", prompt=None, **kw):
        self.typed.append((self.now, prompt, msg))
        if self.mode == "fail":
            return 1, "", "tmux says no"
        if self.mode != "lost":
            self.write(sid, "user", self.now + timedelta(seconds=1), msg)
        if self.mode == "die":
            raise KeyboardInterrupt            # the child is killed right after typing
        if self.mode == "reply":
            self.write(sid, "assistant", self.now + timedelta(seconds=5))
        elif self.mode == "limit":
            self.limit(self.now + timedelta(seconds=5))
        elif self.mode == "silent":            # its turn ends without a model reply
            self.write(sid, "user", self.now + timedelta(seconds=5), "<local-command-stdout></local-command-stdout>")
        return 0, "", ""

    def verify(self, path, since, timeout=None):
        for e in ka.iter_entries(path):
            if ka.is_real_reply(e) and ka.parse_ts(e["timestamp"]) > self.now:
                return e
        self.now += ka.VERIFY_TIMEOUT
        return None

    # ---- the runner

    def open(self, mode="week-full", started=True):
        conn = store.connect()
        try:
            r = actions.perform(conn, "sprint.start", {"project": "alpha", "mode": mode}, actor="owner", via="cli")
            store.update_sprint(conn, r["id"], started_at=T0.isoformat(), weekly_reset_at=WEEK.isoformat())
            conn.commit()
        finally:
            conn.close()
        if started:
            ka._sprint_note(r["id"], started=True)
        return r["id"]

    def row(self):
        conn = store.connect()
        try:
            return dict(conn.execute("SELECT * FROM sprints ORDER BY id DESC LIMIT 1").fetchone())
        finally:
            conn.close()

    def job(self, name, key=None):
        """One child of the runner; its clock is the world's (verify moves it)."""
        with mock.patch.object(testenv, "SID", self.sid):
            with mock.patch.object(ka, "registry_sessions", lambda: [{"session": self.sid, "name": "alpha"}]), \
                    mock.patch.object(ka, "_now", lambda: self.now):
                return ka.runner_pass(name, key)

    def act(self):
        return (ka.load_watch().get("acts") or {}).get(ka.act_name("sprint", self.sid))

    skip = 10 * MIN

    def run_until(self, t, act=True):
        while self.now < t:
            self.job("watch")
            a = self.act()
            if act and a and ka.parse_ts(a["at"]) <= self.now and not failstop.paused(session=self.sid)["paused"]:
                self.job("sprint", a["run"])
            # the watch ticks each minute; a stretch where nothing can come due is skipped over
            ahead = ka.parse_ts(a["at"]) - self.now if a else MIN if ka.driven_sprint(self.sid) else 5 * MIN
            self.now = max(self.now + MIN, min(self.now + self.skip, self.now + ahead // MIN * MIN, t))

    def kinds(self):
        return [(p, t) for t, p, _ in self.typed]


class Job(World):
    def test_without_an_open_sprint_nothing_happens(self):
        """No act, no typing, no usage reading, and the state gets no row, also with an ended sprint."""
        self.run_until(at(120))
        with mock.patch.object(ka, "_sprint_seen", side_effect=AssertionError("not without a sprint")):
            self.run_until(at(130))
        self.assertEqual((self.typed, self.reads, self.alerts), ([], [], []))
        self.assertFalse(ka.load_watch().get("sprint"))
        self.assertIsNone(self.act())

    def test_another_projects_sprint_leaves_this_session_alone(self):
        self.open()
        self.sid = NEW
        self.write(NEW, "assistant", T0)
        self.run_until(at(70))
        self.assertEqual(self.typed, [])

    def test_the_start_message_goes_out_once(self):
        self.open(started=False)
        self.run_until(at(30))
        self.assertEqual(self.kinds(), [("run_sprint", T0)])
        msg = self.typed[0][2]
        self.assertIn("[keep-alive] Sprint (D-403)", msg)
        self.assertIn("session 20% (stop 93% until 08:20, then 99%), resets 09:00; week 30% of 99%", msg)
        handled = ka.load_state()["handled"]
        self.assertEqual([run_metrics.fire_kind(k) for k in handled if k.startswith("sprint:")], ["sprint"])

    def test_a_keep_warm_goes_out_when_due_and_not_before(self):
        self.open()                                         # the last request: 10 min before T0
        self.run_until(at(40))
        self.assertEqual(self.typed, [])
        self.run_until(at(41))
        self.assertEqual(self.kinds(), [("sprint_ping", at(40))])
        self.run_until(at(91))
        self.assertEqual(self.kinds(), [("sprint_ping", at(40))])
        self.run_until(at(93))
        self.assertEqual(len(self.typed), 2)                # 50 min after the reply to the first one
        self.assertFalse(ka.load_state().get("handled"))     # a ping is no run start

    def test_the_sessions_own_requests_push_the_ping_back(self):
        self.open()
        self.run_until(at(35))
        self.write(SID, "assistant", at(35))
        self.run_until(at(85))
        self.assertEqual(self.typed, [])

    def test_a_busy_session_is_never_typed_into(self):
        self.open()
        self.run_until(at(39))
        self.write(SID, "tool", at(39))                     # a turn runs: its request also kept the cache warm
        for m in range(39, 95):                             # it goes on writing without a request of its own
            self.write(SID, "user", at(m), "tool output")
            self.run_until(at(m + 1))
        self.assertEqual(self.typed, [])
        self.write(SID, "assistant", at(95))
        self.run_until(at(140))
        self.assertEqual(self.typed, [])
        self.run_until(at(147))
        self.assertEqual(self.kinds(), [("sprint_ping", at(145))])

    def test_a_turn_that_hangs_is_reported_and_not_typed_into(self):
        self.open()
        self.write(SID, "tool", T0)                         # its process is gone: no more entries
        self.run_until(at(120))
        self.assertEqual(self.typed, [])
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("not kept warm yet", self.alerts[0][1])

    def test_a_dead_session_that_ended_mid_turn_is_kept_warm(self):
        """The same without a process: the plan is a resume, so nothing runs that the message could disturb."""
        self.open()
        self.preflight = (True, [], "resume")
        self.write(SID, "tool", T0)
        self.run_until(at(60))
        self.assertEqual((self.kinds(), self.alerts), ([("sprint_ping", at(50))], []))

    def test_a_dead_session_that_ended_mid_turn_is_resumed(self):
        self.open()
        self.preflight = (True, [], "resume")
        self.run_until(RESET - 20 * MIN)
        self.typed.clear()
        self.write(SID, "tool", RESET - 20 * MIN)
        self.run_until(RESET + 30 * MIN)
        self.assertEqual((self.kinds(), self.alerts), ([("sprint_resume", RESET + 2 * MIN)], []))

    def test_a_dead_session_that_ended_mid_turn_is_started(self):
        self.write(SID, "tool", T0)
        self.preflight = (True, [], "resume")
        self.open(started=False)
        self.run_until(at(30))
        self.assertEqual((self.kinds(), self.alerts), ([("run_sprint", T0 + ka.SPRINT_TURN_HUNG)], []))

    def test_a_turn_the_owner_broke_off_is_over(self):
        self.open()
        self.write(SID, "assistant", at(19))
        self.write(SID, "user", at(20), "[Request interrupted by user for tool use]")
        self.run_until(at(75))
        self.assertEqual((self.kinds(), self.alerts), ([("sprint_ping", at(69))], []))

    def test_the_owner_typing_still_holds_a_message_after_an_interrupt(self):
        self.open()
        self.write(SID, "user", at(0), "[Request interrupted by user]")
        self.owner = "the owner is typing"
        self.run_until(at(60))
        self.assertEqual(self.typed, [])

    def between(self, then, typed=()):
        """A ping is due at 40; `then` happens during its usage reading, once."""
        self.open()
        self.run_until(at(39))
        real, done = self.fresh, []

        def fresh(now, force=False, display=False):
            u = real(now, force, display)
            if not done:
                done.append(self.now)
                then()
            return u
        with mock.patch.object(ka, "fresh_usage", fresh):
            self.run_until(at(42))
        self.assertEqual(done, [at(40)])
        self.assertEqual(self.kinds(), list(typed))
        self.assertNotIn("try", ka._sprint_parts(self.row()["id"]))      # not an attempt

    def test_the_owner_starts_typing_during_the_usage_reading(self):
        self.between(lambda: setattr(self, "owner", "the owner is typing"))
        self.owner = None
        self.run_until(at(47))
        self.assertEqual((self.kinds(), self.alerts), ([("sprint_ping", at(45))], []))

    def test_a_turn_starts_during_the_usage_reading(self):
        self.between(lambda: self.write(SID, "user", self.now, "the owner's question"))
        self.write(SID, "assistant", at(43))
        self.run_until(at(95))
        self.assertEqual((self.kinds(), self.alerts), ([("sprint_ping", at(93))], []))

    def test_a_pause_during_the_usage_reading(self):
        self.between(lambda: ka.fail_stop("something else", "test", session=SID))

    def test_the_sprint_is_stopped_during_the_usage_reading(self):
        def stop():
            conn = store.connect()
            actions.perform(conn, "sprint.end", {"sprint_id": self.row()["id"], "reason": "owner stop"}, actor="owner",
                            via="cli")
            conn.close()
        self.between(stop, typed=[("sprint_end", at(41))])           # the end message, not the ping
        self.assertEqual((self.row()["status"], self.alerts), ("ended", []))

    def test_the_session_is_cleared_during_the_usage_reading(self):
        self.between(lambda: setattr(self, "sid", NEW))

    def test_a_dead_session_the_owner_opens_during_the_usage_reading(self):
        """S2 re-check B: planned as a resume of a dead session, which the owner opened elsewhere meanwhile."""
        self.preflight = (True, [], "resume")
        self.between(lambda: setattr(self, "preflight", (False, [ka.OTHER_HELD], None)))
        self.assertEqual(ka.parse_ts(self.act()["at"]), at(45))
        self.preflight = (True, [], "send-keys")
        self.run_until(at(47))
        self.assertEqual((self.kinds(), self.alerts), ([("sprint_ping", at(45))], []))

    def test_a_dead_session_that_comes_back_during_the_usage_reading(self):
        self.preflight = (True, [], "resume")
        self.between(lambda: setattr(self, "preflight", (True, [], "send-keys")), typed=[("sprint_ping", at(41))])
        self.assertEqual(self.alerts, [])

    def test_a_start_is_checked_again_too(self):
        real = self.fresh

        def fresh(now, force=False, display=False):
            self.owner = "the owner is typing" if self.now == T0 else None
            return real(now, force, display)
        self.open(started=False)
        with mock.patch.object(ka, "fresh_usage", fresh):
            self.run_until(at(1))
            self.owner = None
            self.run_until(at(10))
        self.assertEqual((self.kinds(), self.alerts), ([("run_sprint", at(5))], []))

    def test_an_open_row_is_not_driven_while_sprint_mode_is_off(self):
        self.open()
        with mock.patch.object(actions, "SPRINT_READY", False):
            self.run_until(at(120))
        self.assertEqual((self.typed, self.reads, self.alerts), ([], [], []))
        self.assertIsNone(self.act())

    def test_a_clear_that_landed_late_ends_the_sprint_with_its_follow_up_command(self):
        """note_late_clear reports it once: a retry would lose what to do about it."""
        self.open()
        found = [("compaction: its /clear landed late", "x" * 600 + ": " + ka.follow_by_hand(SID, NEW))]
        with mock.patch.object(ka, "note_late_clear", lambda sid, now: [found.pop()] if found else []):
            self.run_until(at(60))
        self.assertEqual((self.typed, self.row()["status"]), ([], "failed"))
        (when, _, body), = self.alerts
        self.assertEqual(when, at(40))
        self.assertIn(ka.follow_by_hand(SID, NEW), body)
        self.assertTrue(failstop.paused(session=SID)["paused"])

    def test_the_owner_typing_holds_the_message(self):
        self.open()
        self.owner = "the owner is typing"
        self.run_until(at(46))
        self.assertEqual(self.typed, [])
        self.owner = None
        self.run_until(at(52))
        self.assertEqual(self.kinds(), [("sprint_ping", at(50))])
        self.assertEqual(self.alerts, [])

    def test_no_alert_while_the_owner_is_typing(self):
        """S2 re-check E: keystrokes hold the message as long as they go on; a draft left behind is reported."""
        self.open()
        self.owner = f"{ka.OWNER_TYPES} attached to alpha 1 min ago"
        self.run_until(at(75))
        self.assertEqual((self.typed, self.alerts), ([], []))
        self.owner = "a draft in alpha's input box (12 characters)"
        self.run_until(at(88))
        self.assertEqual((self.typed, self.alerts), ([], []))            # held by the draft for 13 min only
        self.run_until(at(120))
        self.assertEqual((self.typed, len(self.alerts)), ([], 1))
        self.assertIn("a draft", self.alerts[0][2])

    def test_a_wait_that_ended_does_not_count_for_the_next_one(self):
        """S2 re-check D: a held resume is dropped while a turn runs for half an hour, then held again for a while."""
        self.open()
        self.session = 95.0
        self.run_until(RESET + MIN)
        self.typed.clear()
        self.locked = True
        self.run_until(RESET + 5 * MIN)
        for m in range(5, 40, 2):                           # its key stays the same: one per session reset
            self.write(SID, "tool", RESET + m * MIN)
            self.run_until(RESET + (m + 2) * MIN)
        self.write(SID, "assistant", RESET + 41 * MIN)
        self.run_until(RESET + 50 * MIN)
        self.assertEqual((self.typed, self.alerts), ([], []))

    def test_the_limit_hit_early_holds_the_pings_and_resumes_at_the_reset(self):
        """22.12.: 100% at 08:15, the reset at 09:00; no turn of the session is needed."""
        self.open()
        t = RESET - 45 * MIN
        self.run_until(t - 5 * MIN)
        self.write(SID, "assistant", t - 5 * MIN)
        self.run_until(t)
        self.typed.clear()
        self.limit(t)
        self.run_until(RESET + 2 * MIN)
        self.assertEqual(self.typed, [])
        self.run_until(RESET + 4 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 2 * MIN)])
        self.assertIn("the session window was reset at", self.typed[0][2])
        self.run_until(RESET + 30 * MIN)
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(self.alerts, [])

    def test_a_limit_hit_hours_early_sends_nothing_into_the_limit(self):
        self.open()
        self.limit(at(20))
        self.run_until(RESET + 10 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 2 * MIN)])

    def test_the_stop_at_93_is_resumed_at_the_reset_too(self):
        """No limit notice at all: the session idles at the sprint stop, kept warm, and goes on at the reset (D-402)."""
        self.open()
        self.session = 93.0
        self.run_until(RESET + 10 * MIN)
        kinds = self.kinds()
        self.assertEqual({k for k, _ in kinds[:-1]}, {"sprint_ping"})
        self.assertEqual(kinds[-1], ("sprint_resume", RESET + 2 * MIN))
        times = [T0 - 10 * MIN] + [t for _, t in kinds]
        self.assertLess(max(b - a for a, b in zip(times, times[1:])), timedelta(hours=1))
        self.assertIn("at the sprint stop: start no new load", self.typed[0][2])

    def test_the_last_40_minutes_have_the_higher_stop(self):
        self.open()
        self.session = 95.0
        self.run_until(RESET - 90 * MIN, act=False)
        self.write(SID, "assistant", RESET - 91 * MIN)
        self.run_until(RESET - 39 * MIN)
        t, _, msg = self.typed[0]
        self.assertEqual(t, RESET - 41 * MIN)
        self.assertIn("at the sprint stop", msg)            # 41 min before the reset: still 93%
        self.typed.clear()
        self.write(SID, "assistant", RESET - 80 * MIN)
        ka._sprint_note(self.row()["id"], window=None)
        r = sprint.reading_from_usage(self.usage(), self.now)
        line = ka._sprint_line(self.row(), r, RESET - 40 * MIN)
        self.assertNotIn("at the sprint stop", line)
        self.assertIn("stop 99% in the last 40 min", line)

    def test_a_reset_passed_while_the_runner_was_down(self):
        self.open()
        self.run_until(RESET - 60 * MIN)
        self.typed.clear()
        self.now = RESET + 200 * MIN                         # no tick in between; the window after it is open already
        self.session, self.reset = 40.0, RESET + timedelta(hours=5)
        self.run_until(RESET + 203 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 200 * MIN)])
        self.run_until(RESET + 230 * MIN)
        self.assertEqual(len(self.typed), 1)

    def after_own_request(self, t, sid=SID):
        """The session idles at the stop; its only request after the reset is one of its own at `t`."""
        self.open()
        self.session = 93.0
        self.run_until(min(t, RESET))
        self.typed.clear()
        self.now = max(self.now, t)
        self.write(sid, "assistant", t, "at the stop")

    def test_a_request_in_flight_at_the_reset_does_not_cancel_the_resume(self):
        self.after_own_request(RESET + timedelta(seconds=5))
        self.now = RESET + MIN
        self.run_until(RESET + 40 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 2 * MIN)])

    def test_a_workers_notice_taken_after_the_reset_does_not_cancel_the_resume(self):
        self.after_own_request(RESET + 4 * MIN)
        self.run_until(RESET + 40 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 5 * MIN)])

    def test_a_hand_off_and_clear_over_the_reset_does_not_cancel_the_resume(self):
        self.open()
        self.session = 93.0
        self.run_until(RESET - 3 * MIN)
        self.typed.clear()
        self.locked = True
        self.run_until(RESET + 4 * MIN)
        self.locked, self.sid = False, NEW
        self.write(NEW, "assistant", RESET + 3 * MIN)
        conn = store.connect()
        store.update_project(conn, "alpha", manager_session=NEW)
        conn.close()
        self.run_until(RESET + 40 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 4 * MIN)])

    def test_a_session_that_works_through_the_reset_gets_the_resume_once_it_idles(self):
        self.open()
        self.run_until(RESET - 5 * MIN)
        self.typed.clear()
        for m in range(-5, 30):
            self.write(SID, "tool", RESET + m * MIN)
            self.run_until(RESET + (m + 1) * MIN)
        self.assertEqual((self.typed, self.alerts), ([], []))
        self.write(SID, "assistant", RESET + 30 * MIN)
        self.run_until(RESET + 75 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 31 * MIN)])

    def test_a_down_runner_that_never_saw_the_limit_resumes_from_the_notice(self):
        self.open()
        self.limit(at(20))
        self.now = RESET + 90 * MIN
        self.run_until(RESET + 93 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 90 * MIN)])

    def test_a_resume_without_a_reply_is_retried_then_fails_loudly(self):
        self.open()
        self.limit(RESET - 45 * MIN)
        self.mode = "silent"
        self.run_until(RESET + 120 * MIN)
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"] * sprint.TRIES)
        self.assertEqual(self.row()["status"], "failed")
        self.assertIn("no-reply", self.row()["end_reason"])
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("resume given up after 3 attempts", self.alerts[0][1])
        self.assertTrue(failstop.paused(session=SID)["paused"])
        self.assertFalse(failstop.paused()["paused"])        # its project only

    def test_a_resume_answered_at_the_second_try_goes_on(self):
        self.open()
        self.limit(RESET - 45 * MIN)
        self.mode = "silent"
        self.run_until(RESET + 3 * MIN)
        self.mode = "reply"
        self.run_until(RESET + 40 * MIN)
        self.assertEqual(len(self.typed), 2)
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))

    def test_a_ping_the_launcher_refuses_fails_after_its_tries(self):
        self.open()
        self.mode = "fail"
        self.run_until(at(60))
        self.assertEqual(len(self.typed), sprint.TRIES)
        self.assertEqual(self.row()["status"], "failed")
        self.assertIn("tmux says no", self.row()["end_reason"])

    def test_a_ping_that_runs_into_the_limit_is_no_failure(self):
        self.open()
        self.mode = "limit"
        self.run_until(at(60))
        self.mode = "reply"
        self.run_until(RESET + 5 * MIN)
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_ping", "sprint_resume"])
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))

    def test_an_unread_usage_is_retried_then_fails(self):
        self.open()
        self.usage_ok = False
        self.run_until(at(60))
        self.assertEqual(self.typed, [])                     # never blind
        self.assertEqual([d for _, d in self.reads], [True, True, False])
        self.assertEqual(self.row()["status"], "failed")
        self.assertTrue(self.alerts)

    def test_an_old_cache_is_no_live_reading(self):
        """fresh_usage takes a cache of up to 10 min when the refresh failed: refused, a counted attempt."""
        self.open()
        with self.cache_of_age(9, at(300)):
            self.run_until(at(60))
        self.assertEqual((self.typed, len(self.reads), self.row()["status"], len(self.alerts)), ([], 3, "failed", 1))
        self.assertIn("could not be read", self.row()["end_reason"])

    def test_a_cache_too_young_to_be_renewed_is_waited_for(self):
        """The sampler was just here (claude keeps a cache under a minute old): again a minute later, no attempt."""
        self.open()
        with self.cache_of_age(0.5, at(43)):
            self.run_until(at(43))
            self.assertEqual((self.typed, len(self.reads)), ([], 3))
            self.assertNotIn("try", ka._sprint_parts(self.row()["id"]))
            self.run_until(at(50))
        self.assertEqual((self.kinds(), self.row()["status"], self.alerts), ([("sprint_ping", at(43))], "open", []))

    def test_a_reset_that_slips_is_waited_for(self):
        self.open()
        self.session_resets = False
        self.limit(RESET - 45 * MIN)
        self.run_until(RESET + 8 * MIN)
        self.assertEqual(self.typed, [])
        self.session_resets = True
        self.run_until(RESET + 10 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 8 * MIN)])

    def test_a_reset_that_never_shows_fails_the_sprint(self):
        self.open()
        self.session_resets = False
        self.limit(RESET - 45 * MIN)
        self.run_until(RESET + 60 * MIN)
        self.assertEqual((self.typed, self.row()["status"]), ([], "failed"))
        self.assertEqual(len(self.alerts), 1)

    def test_a_reset_that_slips_at_the_stop_is_waited_for_too(self):
        """Below 100%: sent into the old window the resume would only say "start no new load", and be used up."""
        self.open()
        self.session, self.session_resets = 95.0, False
        self.run_until(RESET + 6 * MIN)
        self.assertNotIn("sprint_resume", [k for k, _ in self.kinds()])
        self.typed.clear()
        self.session_resets = True
        self.run_until(RESET + 30 * MIN)
        self.assertEqual((self.kinds(), self.alerts), ([("sprint_resume", RESET + 6 * MIN)], []))
        self.assertNotIn("at the sprint stop", self.typed[0][2])

    def test_a_slow_meter_below_the_limit_ends_no_sprint(self):
        """S2 re-check A: still at the stop after the wait: the resume goes out (it says "start no new load"), logged."""
        self.open()
        self.session, self.session_resets = 95.0, False
        self.run_until(RESET + 14 * MIN)
        sent = [t for k, t in self.kinds() if k == "sprint_resume"]
        self.assertEqual(sent, [RESET + 12 * MIN])
        self.assertIn("at the sprint stop", self.typed[-1][2])
        self.assertTrue([x for x in self.logs if "sent all the same" in x])
        self.session_resets = True
        self.run_until(RESET + 60 * MIN)
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))
        self.assertNotIn("slip", ka._sprint_parts(self.row()["id"]))

    def test_a_reset_that_shows_a_minute_later_time_has_slipped_too(self):
        """S2 re-check C: any reset time that has passed names the old window, not only the one waited for."""
        self.open()
        self.session = 95.0
        self.run_until(RESET + MIN)
        self.typed.clear()
        self.session, self.session_resets, self.reset = 95.0, False, RESET + MIN
        self.run_until(RESET + 5 * MIN)
        self.assertEqual(self.typed, [])
        self.session_resets = True
        self.run_until(RESET + 8 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 5 * MIN)])

    def test_below_the_stop_a_slipped_reset_holds_nothing(self):
        self.open()
        self.session, self.session_resets = 60.0, False
        self.run_until(RESET + 6 * MIN)
        self.assertEqual(self.kinds()[-1], ("sprint_resume", RESET + 2 * MIN))

    def without_a_session_meter(self, back):
        """At the limit; from the reset on the usage has no session meter, until `back`."""
        self.open()
        self.limit(RESET - 45 * MIN)
        real = self.usage

        def usage():
            u = real()
            if RESET <= self.now < back:
                u.pop("session")
            return u
        with mock.patch.object(self, "usage", usage):
            self.run_until(RESET + 40 * MIN)
        self.assertEqual([t for t, _ in self.reads], [RESET + m * MIN for m in (2, 10, 18)])

    def test_a_session_meter_missing_after_the_reset_is_waited_for(self):
        self.without_a_session_meter(RESET + 12 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 18 * MIN)])
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))

    def test_a_session_meter_that_never_comes_fails_the_sprint(self):
        self.without_a_session_meter(RESET + 90 * MIN)
        self.assertEqual((self.typed, self.row()["status"], len(self.alerts)), ([], "failed", 1))
        self.assertIn("lacks a meter", self.row()["end_reason"])

    def test_a_meter_at_0_without_a_reset_time_is_fine(self):
        self.open()
        self.limit(RESET - 45 * MIN)
        real = self.usage

        def usage():
            u = real()
            if self.now >= RESET and not self.typed:          # no window is open yet
                u["session"] = {"percent": 0.0, "resets_at": None}
            return u
        with mock.patch.object(self, "usage", usage):
            self.run_until(RESET + 5 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 2 * MIN)])

    def test_nothing_is_typed_without_its_attempt_on_record(self):
        self.open()
        self.run_until(at(41), act=False)
        run = self.act()["run"]
        with mock.patch.object(runner_state, "save", lambda *a, **k: False):
            with self.assertRaisesRegex(RuntimeError, "could not be saved"):     # the runner: alert + pause
                self.job("sprint", run)
        self.assertEqual(self.typed, [])

    def test_the_runners_own_loop_drives_it_across_a_restart(self):
        """runner.Runner plans and starts the children (watch, sprint) itself: a ping, the resume at the reset's
        second, each once, also with a new runner in between."""
        world = self

        class Children:
            async def run(self, argv, timeout_s, on_pid):
                name, key = argv[3], argv[5] if "--key" in argv else None
                world.job(name, key)
                return test_runner.ok()

        conn = store.connect()
        self.addCleanup(conn.close)
        fails = []

        def boot():
            r = runner.Runner(conn, owns=frozenset({"watch", "sprint"}), clock=lambda: self.now, log_fn=self.logs.append,
                              fail=lambda *a, **k: fails.append(a), schedule_cfg=test_runner.CFG, supervise={},
                              spawner=Children(), sock=os.path.join(self.dir, "r.sock"))
            r.boot()
            return r

        async def drive(r, until):
            while self.now < until:
                for due in r.plan(self.now):
                    r.start(due, self.now)
                    while r.tasks:
                        await asyncio.gather(*r.tasks.values())
                self.now += timedelta(seconds=30)

        async def go():
            r = boot()
            await drive(r, at(60))
            self.assertEqual([k for k, _ in self.kinds()], ["sprint_ping"])
            self.limit(self.now)
            self.typed.clear()
            await drive(r, RESET - 2 * MIN)
            self.assertEqual(self.typed, [])
            actions.runner_state_put(conn, {"clean_exit": True}, actor="runner", via="runner")      # a deploy's restart
            r = boot()
            await drive(r, RESET + 45 * MIN)
        self.open()
        with mock.patch.object(runner, "_signal_group", side_effect=AssertionError("no signals")):
            asyncio.run(go())
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + GRACE)])
        self.assertEqual((fails, self.alerts, self.row()["status"]), ([], [], "open"))

    def test_paused_nothing_is_sent_and_the_resume_waits_for_the_pause(self):
        self.open()
        self.limit(RESET - 45 * MIN)
        self.run_until(RESET - 5 * MIN)
        ka.fail_stop("something else", "test", session=SID)
        self.alerts.clear()
        self.run_until(RESET + 30 * MIN)
        self.assertIsNone(self.act())
        self.assertEqual((self.typed, self.reads), ([], []))
        conn = store.connect()
        actions.perform(conn, "automation.set_project", {"project": "alpha", "paused": False}, actor="owner", via="cli")
        conn.close()
        self.run_until(RESET + 33 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", RESET + 30 * MIN)])

    def test_a_pause_between_plan_and_act(self):
        self.open()
        self.run_until(at(41), act=False)
        run = self.act()["run"]
        ka.fail_stop("something else", "test", session=SID)
        self.job("sprint", run)
        self.assertEqual(self.typed, [])

    def test_a_hand_off_and_clear_in_progress(self):
        """The /clear holds the session's lock: nothing is typed; the sprint goes on with the new session."""
        self.open()
        self.locked = True
        self.run_until(at(48))
        self.assertEqual(self.typed, [])
        self.locked = False
        self.sid = NEW                                       # cleared, the registry follows at the next tick
        self.write(NEW, "assistant", at(48))
        conn = store.connect()
        store.update_project(conn, "alpha", manager_session=NEW)
        conn.close()
        self.run_until(at(97))
        self.assertEqual(self.typed, [])
        self.run_until(at(100))
        self.assertEqual(self.kinds(), [("sprint_ping", at(98))])

    def test_an_id_the_session_was_cleared_from_is_not_typed_into(self):
        self.open()
        self.run_until(at(41), act=False)
        run = self.act()["run"]
        with mock.patch.object(ka, "current_session", lambda sid: NEW):
            self.job("sprint", run)
        self.assertEqual(self.typed, [])

    def die_while_typing(self, landed):
        """The act's child is killed between typing and the reply, as a crash does; a new runner takes over (the
        runner's own alert + pause for the cut-off run, D-257, cleared by then)."""
        self.open()
        self.limit(RESET - 45 * MIN)
        self.run_until(RESET + 2 * MIN)
        self.job("watch")
        self.mode = "die"
        with self.assertRaises(KeyboardInterrupt):
            self.job("sprint", self.act()["run"])
        if not landed:
            lines = open(self.path(SID)).read().splitlines(True)[:-1]
            open(self.path(SID), "w").writelines(lines)
            t = (RESET - 45 * MIN).timestamp()
            os.utime(self.path(SID), (t, t))
        self.mode = "reply"
        self.typed.clear()
        self.now += MIN

    def test_a_restart_after_typing_does_not_type_twice(self):
        self.die_while_typing(landed=True)
        self.write(SID, "assistant", self.now)               # the session answers on its own
        self.run_until(self.now + 30 * MIN)
        self.assertEqual((self.typed, self.alerts), ([], []))

    def test_a_restart_before_the_message_landed_sends_it_once_more(self):
        t = RESET + 2 * MIN
        self.die_while_typing(landed=False)
        self.run_until(self.now + 30 * MIN)
        self.assertEqual(self.kinds(), [("sprint_resume", t + sprint.LANDED_AFTER)])

    def test_another_keep_alive_message_does_not_answer_the_lost_one(self):
        """S4 review 6: a hand-off's message and its answer right after the restart don't settle the resume."""
        self.die_while_typing(landed=False)
        self.write(SID, "user", self.now - 50 * timedelta(seconds=1), "[keep-alive] Hand-off #1: go on")
        self.write(SID, "assistant", self.now - 40 * timedelta(seconds=1))
        self.run_until(self.now + 30 * MIN)
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"])

    def test_a_restart_with_an_unanswered_message_retries_after_the_reply_wait(self):
        t = RESET + 2 * MIN
        self.die_while_typing(landed=True)
        self.write(SID, "user", self.now, "<local-command-stdout></local-command-stdout>")
        self.run_until(t + 9 * MIN)
        self.assertEqual(self.typed, [])
        self.run_until(t + 13 * MIN)
        self.assertEqual(len(self.typed), 1)

    def test_a_start_cut_off_after_typing_counts_once_it_was_answered(self):
        self.open(started=False)
        self.job("watch")
        self.mode = "die"
        with self.assertRaises(KeyboardInterrupt):
            self.job("sprint", self.act()["run"])
        self.mode = "reply"
        self.write(SID, "assistant", self.now + timedelta(seconds=20))
        self.now += MIN
        self.run_until(at(40))
        self.assertEqual([k for k, _ in self.kinds()], ["run_sprint"])

    def test_a_tick_during_a_running_act_plans_nothing_twice(self):
        self.open()
        self.run_until(at(41), act=False)
        a = self.act()
        self.job("watch")
        self.assertEqual(self.act(), a)

    def test_the_record_of_an_older_sprint_goes(self):
        first = self.open()
        self.run_until(at(2))
        self.assertTrue(any(k.startswith(f"{first}:") for k in ka.load_watch()["sprint"]))
        conn = store.connect()
        actions.perform(conn, "sprint.end", {"sprint_id": first, "reason": "test"}, actor="owner", via="cli")
        conn.close()
        second = self.open()
        self.run_until(at(4))
        self.assertEqual({k.split(":")[0] for k in ka.load_watch()["sprint"]}, {str(second)})

    def test_a_plan_that_fails_pauses_the_project_only(self):
        self.open()
        with mock.patch.object(ka, "_sprint_seen", side_effect=OSError("disk")):
            self.job("watch")
        self.assertTrue(failstop.paused(session=SID)["paused"])
        self.assertEqual(len(self.alerts), 1)


class SprintAndChatRun(World):
    """A run started in chat (D-417, keepalive.note_chat_run) and a sprint never claim the same work."""

    def raw(self, t, **e):
        with open(self.path(SID), "a") as f:
            f.write(json.dumps(dict(e, timestamp=t.isoformat(), sessionId=SID)) + "\n")

    def worked(self, start):
        """The owner ordered work at `start`; its worker still runs 16 min later."""
        self.raw(at(start), type="user", origin={"kind": "human"}, message={"role": "user", "content": "build it"})
        self.raw(at(start + 1), type="user", toolUseResult={"status": "async_launched", "agentId": f"w{start}"},
                 message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "u1", "content": "ok"}]})
        self.write(SID, "assistant", at(start + 16))
        self.now = at(start + 17)
        self.job("watch")
        return [k for k, v in (ka.load_state().get("handled") or {}).items() if v.get("kind") == "chat"]

    def test_no_message_of_the_job_is_the_owners_chat(self):
        """Start, keep-warm, resume, week full and end as the job really types them, also as a paste: none is a sign
        of a chat run and none starts the 10 min of quiet after the owner's last message (D-307)."""
        import compact_timing
        self.open("extra-reset", started=False)
        self.run_until(RESET + 60 * MIN)
        for week in (99.0, 2.0, 99.0):          # full, the owner's extra reset, full again
            self.week = week
            self.write(SID, "assistant", self.now)
            self.run_until(self.now + 90 * MIN)
        self.assertEqual({p for _, p, _ in self.typed},
                         {"run_sprint", "sprint_ping", "sprint_resume", "sprint_week_full", "sprint_end"})
        for _, prompt, msg in self.typed:
            for text in (msg, f"  <pasted_content id=\"5ef3\">\n{msg}\n</pasted_content>\n"):
                e = {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}
                self.assertEqual(compact_timing.prompt_kind(e, text), "keepalive", prompt)
        turns = run_metrics.main_work(ka.iter_entries(self.path(SID)), T0, self.now)["turns"]
        self.assertEqual({k for _, k in turns}, {"keepalive"})
        self.assertEqual(len(turns), len(self.typed))
        self.assertFalse([k for k, v in ka.load_state()["handled"].items() if v.get("kind") == "chat"])

    def test_a_running_sprint_keeps_its_work(self):
        """Also past the 5 h of its start's record, when no run is open any more."""
        self.open()
        self.assertEqual(self.worked(10), [])
        self.assertEqual(self.worked(400), [])

    def test_a_chat_run_goes_on_until_the_sprint_has_started(self):
        self.assertEqual(len(self.worked(10)), 1)                       # no sprint: the control
        self.open(started=False)
        self.assertEqual(len(self.worked(400)), 2)                      # its start still waits for an idle session
        self.run_until(at(425))
        self.assertEqual([p for _, p, _ in self.typed], ["run_sprint"])
        runs = {k: ka.parse_ts(v["at"]) for k, v in ka.load_state()["handled"].items()}
        self.assertEqual(len(runs), 3)
        self.assertTrue(max(runs, key=runs.get).startswith("sprint:"), runs)     # the newest record is the run


class EndModesWorld(World):
    """The end modes and the extra reset (docs/sprint_plan.md §3.6, D-404)."""
    skip = MIN                      # an end can come due any minute, not only when the stored act does

    def setUp(self):
        super().setUp()
        self.cache = None
        self.patched("read_usage_cache", self.cached)

    def patched(self, name, value):
        m = mock.patch.object(ka, name, value)
        m.start()
        self.addCleanup(m.stop)

    def cached(self):
        """The usage cache: the sampler's reading every 15 min and the job's own."""
        if self.cache is None or (self.usage_ok and self.now - self.cache["fetched_at"] >= 15 * MIN):
            self.cache = self.usage()
        return self.cache

    def fresh(self, now, force=False, display=False):
        u = super().fresh(now, force, display)
        self.cache = u or self.cache
        return u

    def notices(self):
        conn = store.connect()
        try:
            got = store.list_notices(conn, include_dismissed=True)
        finally:
            conn.close()
        for n in got:
            self.assertEqual(actions.notice_unreadable(n["title"], n["text"]), [], n)      # D-345: as it is, not replaced
        return [n["title"] for n in got]

    def fill(self, mode, t=at(30), **kw):
        """A sprint whose week is full from `t` on; the session worked until then."""
        self.open(mode, **kw)
        self.run_until(t)
        self.write(SID, "assistant", t)
        self.week = 99.0

    FULL = ["Week full: use your extra reset to continue the sprint"]


class EndModes(EndModesWorld):
    def test_week_full_mode_ends_at_the_target_with_one_message(self):
        self.fill("week-full")
        self.run_until(at(240))
        self.assertEqual(self.kinds(), [("sprint_end", at(31))])
        self.assertIn("the sprint is over (week full)", self.typed[0][2])
        self.assertEqual((self.row()["status"], self.row()["end_reason"], self.alerts, self.notices()),
                         ("ended", "week full", [], []))
        self.assertFalse(ka.load_watch().get("sprint"))
        # nothing of the sprint is left: no reading, no row read
        reads = len(self.reads)
        with mock.patch.object(ka, "_sprint_seen", side_effect=AssertionError("over")):
            self.run_until(at(400))
        self.assertEqual((len(self.reads), len(self.typed)), (reads, 1))

    def test_extra_reset_mode_waits_goes_on_after_the_reset_and_ends_when_full_again(self):
        self.fill("extra-reset")
        self.run_until(at(90))
        self.assertEqual(self.kinds(), [("sprint_week_full", at(31)), ("sprint_ping", at(82))])
        self.assertIn("waiting for the owner's extra reset: start no new load", self.typed[1][2])
        self.assertEqual((self.row()["status"], self.notices()), ("waiting_extra_reset", self.FULL))
        checks = [t for t, _ in self.reads]
        self.assertLessEqual(max(b - a for a, b in zip(checks[1:], checks[2:])), 5 * MIN)
        self.typed.clear()
        self.week = 2.0                                     # the extra reset; the session's window goes on
        self.run_until(at(100))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"])
        self.assertLessEqual(self.kinds()[0][1], at(98))
        self.assertIn("the owner's extra reset", self.typed[0][2])
        row = self.row()
        self.assertEqual(row["status"], "open")
        self.assertLessEqual(ka.parse_ts(row["extra_reset_at"]), at(95))
        self.typed.clear()
        self.write(SID, "assistant", at(120))
        self.run_until(at(120))
        self.week = 99.0                                    # full again: no second wait
        self.run_until(at(200))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_end"])
        self.assertLessEqual(self.kinds()[0][1], at(136))   # with the sampler's next reading at the latest
        self.assertEqual((self.row()["status"], self.row()["end_reason"]), ("ended", "week full after the extra reset"))
        self.assertEqual((self.alerts, self.notices()), ([], self.FULL))

    def test_the_extra_reset_at_the_limit(self):
        """The usual case: week and session at 100%, the session stopped on its notice. Nothing is typed into the
        limit; the reset (the session's window too, its time moves, the week's as well) is seen and resumes it."""
        self.fill("extra-reset")
        self.week = 100.0
        self.limit(at(30))
        self.run_until(at(100))
        self.assertEqual((self.typed, self.notices()), ([], self.FULL))
        self.week, self.session, self.reset = 0.0, 0.0, at(100 + 300)
        self.week_reset = WEEK + timedelta(days=3)
        self.run_until(at(110))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"])
        self.assertLessEqual(self.kinds()[0][1], at(107))
        self.assertIn("reset before its time", self.typed[0][2])
        self.assertEqual(ka.parse_ts(self.row()["weekly_reset_at"]), self.week_reset)
        self.run_until(RESET + 30 * MIN)                    # the old window's reset is no reset any more
        self.assertEqual([k for k, _ in self.kinds()][1:], ["sprint_ping"] * (len(self.typed) - 1))
        self.assertEqual(self.alerts, [])

    def test_the_normal_weekly_reset_comes_first(self):
        self.week_reset = at(120)
        self.fill("extra-reset")
        self.run_until(at(119))
        self.typed.clear()
        real = self.usage

        def usage():
            if self.now >= at(120):
                self.week, self.week_reset = 0.0, at(120) + timedelta(days=7)
            return real()
        with mock.patch.object(self, "usage", usage):
            self.run_until(at(150))
        self.assertEqual((self.row()["status"], self.row()["end_reason"]), ("ended", "weekly reset, no extra reset used"))
        self.assertEqual(self.notices(), self.FULL + ["The sprint ended at the weekly reset"])
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_end"])
        self.assertEqual(self.alerts, [])

    def test_the_normal_weekly_reset_ends_an_open_sprint_of_either_mode(self):
        for mode in ("week-full", "extra-reset"):
            with self.subTest(mode):
                self.setUp()
                self.week_reset = at(120)
                self.open(mode)
                self.write(SID, "tool", at(1))
                self.run_until(at(1))
                for m in range(2, 125, 3):                  # it works through it: no message, no reading of its own
                    self.write(SID, "tool", at(m))
                    self.run_until(at(m + 3))
                self.assertEqual((self.row()["status"], self.row()["end_reason"], self.typed), ("ended", "weekly reset", []))
                self.write(SID, "assistant", self.now)
                self.run_until(self.now + 3 * MIN)
                self.assertEqual([k for k, _ in self.kinds()], ["sprint_end"])

    def test_a_full_week_is_seen_while_the_session_works(self):
        self.open("extra-reset")
        self.week = 99.0
        for m in range(0, 20):
            self.write(SID, "tool", at(m))
            self.run_until(at(m + 1))
        self.assertEqual((self.row()["status"], self.typed), ("waiting_extra_reset", []))
        self.assertGreaterEqual(len(self.reads), 4)
        self.write(SID, "assistant", at(20))
        self.run_until(at(23))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_week_full"])

    def test_at_100_percent_the_checks_go_on_without_pings(self):
        self.fill("extra-reset")
        self.run_until(at(40))
        self.week = 100.0
        self.typed.clear()
        n = len(self.reads)
        self.run_until(at(200))
        self.assertEqual((self.typed, self.alerts), ([], []))
        self.assertGreaterEqual(len(self.reads) - n, 28)

    def test_the_usage_cache_alone_does_not_decide(self):
        """The cache (the sampler's, an older reading) only asks for a live reading."""
        self.open("extra-reset")
        self.run_until(at(5))
        real = self.usage
        with mock.patch.object(ka, "read_usage_cache", lambda: {**real(), "weekly": {"percent": 99.0, "resets_at": WEEK}}):
            self.run_until(at(20))
        self.assertEqual((self.row()["status"], self.typed), ("open", []))
        self.assertGreater(len(self.reads), 0)

    def test_the_owner_stops_a_sprint(self):
        """Its session is told once; one that is limited, cold or not running is left alone."""
        def stop():
            conn = store.connect()
            actions.perform(conn, "sprint.end", {"sprint_id": self.row()["id"], "reason": "the owner stopped it"},
                            actor="owner", via="cli")
            conn.close()
        for name, before, want in (
                ("idle", lambda: None, ["sprint_end"]),
                ("limited", lambda: self.limit(at(20)), []),
                ("dead", lambda: setattr(self, "preflight", (True, [], "resume")), []),
                ("at its limit by the meter", lambda: setattr(self, "week", 100.0), []),
                ("cold", lambda: setattr(self, "now", at(100)), [])):
            with self.subTest(name):
                self.setUp()
                self.open("extra-reset")
                self.write(SID, "assistant", at(10))
                self.run_until(at(20))
                before()
                stop()
                self.run_until(self.now + 60 * MIN)
                self.assertEqual([k for k, _ in self.kinds()], want)
                self.assertEqual((self.alerts, ka.load_watch().get("sprint") or {}), ([], {}))
                if want:
                    self.assertIn("(the owner stopped it)", self.typed[0][2])

    def test_an_end_message_that_fails_leaves_the_sprint_ended(self):
        self.fill("week-full")
        self.mode = "fail"
        self.run_until(at(60))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_end"] * sprint.TRIES)
        self.assertEqual((self.row()["status"], self.row()["end_reason"], len(self.alerts)), ("ended", "week full", 1))
        self.assertIn("ended, but its end message failed", self.alerts[0][1])
        self.assertTrue(failstop.paused(session=SID)["paused"])
        self.assertFalse(ka.load_watch().get("sprint"))

    def test_a_week_full_message_that_fails(self):
        self.fill("extra-reset")
        self.mode = "fail"
        self.run_until(at(33))
        self.mode = "reply"
        self.run_until(at(60))
        self.assertEqual({k for k, _ in self.kinds()}, {"sprint_week_full"})
        self.assertLessEqual(len(self.typed), sprint.TRIES)
        self.assertEqual((self.row()["status"], self.alerts, self.notices()), ("waiting_extra_reset", [], self.FULL))
        n = len(self.typed)
        self.run_until(at(80))
        self.assertEqual(len(self.typed), n)                # answered: once is enough

    def test_a_week_full_message_that_is_never_answered_ends_no_sprint(self):
        """D-415 names the start, resume and keep-warm messages: this one is given up with an alert, and the checks go on."""
        for mode in ("silent", "fail", "lost"):
            with self.subTest(mode):
                self.setUp()
                self.fill("extra-reset")
                self.mode = mode
                self.run_until(at(75))
                self.assertEqual([k for k, _ in self.kinds()], ["sprint_week_full"] * sprint.TRIES)
                self.assertEqual((self.row()["status"], len(self.alerts)), ("waiting_extra_reset", 1))
                self.assertIn("was not told that the week is full", self.alerts[0][1])
                self.assertFalse(failstop.paused(session=SID)["paused"])
                self.mode = "reply"
                self.typed.clear()
                self.week = 2.0
                self.run_until(at(90))
                self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"])
                self.assertEqual((self.row()["status"], len(self.alerts)), ("open", 1))

    def test_an_unanswered_ping_of_the_wait_ends_no_sprint(self):
        """D-415: given up with one alert, for good until the session has worked again; the checks go on."""
        for mode in ("silent", "fail", "lost"):
            with self.subTest(mode):
                self.setUp()
                self.fill("extra-reset")
                self.run_until(at(60))
                self.assertEqual([k for k, _ in self.kinds()], ["sprint_week_full"])
                self.typed.clear()
                self.mode = mode
                n = len(self.reads)
                self.run_until(at(180))
                # a wait for a reply lasts until the cache is cold: no second attempt then
                self.assertEqual([k for k, _ in self.kinds()], ["sprint_ping"] * (sprint.TRIES if mode == "fail" else 1))
                self.assertEqual((self.row()["status"], len(self.alerts)), ("waiting_extra_reset", 1))
                self.assertIn("was not kept warm", self.alerts[0][1])
                self.assertFalse(failstop.paused(session=SID)["paused"])
                self.assertGreater(len(self.reads) - n, 15)
                self.mode, self.week = "reply", 2.0
                self.run_until(at(190))
                self.assertEqual((self.row()["status"], self.kinds()[-1][0]), ("open", "sprint_resume"))

    def test_the_wait_alerts_once_for_both_messages(self):
        self.fill("extra-reset")
        self.mode = "silent"
        self.run_until(at(75))
        self.assertEqual(len(self.alerts), 1)
        self.write(SID, "assistant", at(75))        # it works again by itself: the next ping counts anew
        self.typed.clear()
        self.run_until(at(180))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_ping"])
        self.assertEqual((self.row()["status"], len(self.alerts)), ("waiting_extra_reset", 1))
        self.assertIsNone(ka.load_watch()["sprint"].get(f"{self.row()['id']}:try"))

    def test_a_ping_outside_the_wait_still_fails_the_sprint(self):
        self.open()
        self.mode = "silent"
        self.run_until(at(100))
        self.assertEqual((self.row()["status"], len(self.kinds())), ("failed", sprint.TRIES))
        self.assertTrue(failstop.paused(session=SID)["paused"])

    def test_a_sprints_end_is_a_clean_stop_of_its_run(self):
        """What the session does after it is no run (D-224), nor one started in chat (D-417: chat_run.last reads this)."""
        def stops():
            return {k: v for k, v in (ka.load_state().get("run_stops") or {}).items()}
        self.fill("week-full")
        self.run_until(at(45))
        end = ka.parse_ts(self.row()["ended_at"]).isoformat()
        self.assertEqual(self.row()["status"], "ended")
        self.assertEqual(stops(), {end: SID})
        self.write(SID, "assistant", at(200))
        self.assertIsNone(ka.run_active(SID, at(201)))
        self.setUp()
        self.open()
        self.mode = "silent"
        self.run_until(at(100))
        self.assertEqual(list(stops()), [ka.parse_ts(self.row()["ended_at"]).isoformat()])      # a failed one too
        self.setUp()
        self.open(started=False)
        conn = store.connect()
        actions.perform(conn, "sprint.end", {"sprint_id": self.row()["id"], "reason": "x"}, actor="owner", via="cli")
        conn.close()
        self.run_until(at(5))
        self.assertEqual(stops(), {})                # it never ran

    def test_checks_that_fail_end_the_sprint_after_three_tries(self):
        """D-415: 8 min apart, then failed, alert and pause."""
        self.fill("extra-reset")
        self.run_until(at(40))
        self.typed.clear()
        self.usage_ok = False
        n = len(self.reads)
        self.run_until(at(70))
        self.assertEqual((self.row()["status"], len(self.reads) - n), ("failed", 3))
        self.assertTrue(failstop.paused(session=SID)["paused"])
        self.assertGreaterEqual(len(self.alerts), 1)

    def test_a_check_takes_no_reading_from_before_it(self):
        """Too young to be renewed: again a minute later, never counted. Older: the refresh failed, counted."""
        for age, status, reads in ((0.5, "waiting_extra_reset", 20), (9, "failed", 3)):
            with self.subTest(age):
                self.setUp()
                self.fill("extra-reset")
                self.run_until(at(40))
                self.reads.clear()
                with self.cache_of_age(age, at(300)), mock.patch.object(ka, "read_usage_cache", lambda: None):
                    self.run_until(at(65))
                self.assertEqual(self.row()["status"], status)
                (self.assertGreaterEqual if age < 1 else self.assertEqual)(len(self.reads), reads)
                self.assertEqual("look" in ka._sprint_parts(self.row()["id"]), age > 1)

    def test_one_failed_check_is_tried_again(self):
        self.fill("extra-reset")
        self.run_until(at(40))
        self.usage_ok = False
        n = len(self.reads)
        while len(self.reads) == n:
            self.run_until(self.now + MIN)
        self.usage_ok = True
        self.run_until(at(75))
        self.assertEqual((self.row()["status"], self.alerts), ("waiting_extra_reset", []))

    def without_a_week_meter(self, minutes):
        """The extra reset is used while the sprint waits; from then on the usage has no weekly % for `minutes`."""
        self.fill("extra-reset")
        self.run_until(at(41))
        self.typed.clear()
        self.reads.clear()
        self.session, self.week, back, real = 1.0, 1.0, self.now + minutes * MIN, self.usage

        def usage():
            u = real()
            if self.now < back:
                u["weekly"] = {"percent": 0.0, "resets_at": None, "percent_missing": True}
            return u
        with mock.patch.object(self, "usage", usage):
            self.run_until(at(110))

    def test_a_weekly_meter_missing_right_after_the_extra_reset_hides_nothing(self):
        self.without_a_week_meter(3)
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))
        self.assertTrue(self.row()["extra_reset_at"])
        self.assertEqual([k for k, _ in self.kinds()][:1], ["sprint_resume"])
        self.assertIn("the owner's extra reset", self.typed[0][2])
        self.assertLessEqual(self.typed[0][0], at(56))

    def test_a_weekly_meter_that_stays_missing_fails_the_sprint(self):
        """D-415: the checks count on, although the cache has a new reading (without the weekly %) after each."""
        self.without_a_week_meter(60)
        self.assertEqual((self.row()["status"], len(self.reads), len(self.alerts), self.typed), ("failed", 3, 1, []))
        self.assertIn("lacks a meter", self.row()["end_reason"])
        self.assertTrue(failstop.paused(session=SID)["paused"])

    def test_a_restart_between_the_decision_and_its_message(self):
        """The child dies right after the row was written: the message follows from the row, the notice is there once."""
        self.fill("extra-reset")
        real = ka._sprint_perform

        def perform(action, row, **kw):
            real(action, row, **kw)
            if action == "sprint.update" and kw.get("status"):
                raise KeyboardInterrupt
        with mock.patch.object(ka, "_sprint_perform", perform), self.assertRaises(KeyboardInterrupt):
            self.run_until(at(60))
        self.assertEqual((self.row()["status"], self.typed), ("waiting_extra_reset", []))
        self.now += MIN
        self.run_until(at(50))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_week_full"])
        self.typed.clear()
        self.week = 1.0
        with mock.patch.object(ka, "_sprint_perform", perform), self.assertRaises(KeyboardInterrupt):
            self.run_until(at(70))
        self.now += MIN
        self.run_until(at(75))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"])
        self.assertEqual((self.notices(), self.alerts), (self.FULL, []))

    def test_a_restart_between_the_notice_and_the_row(self):
        self.fill("extra-reset")
        real = ka._sprint_perform

        def perform(action, row, **kw):
            real(action, row, **kw)
            if action == "notice.post_once":
                raise KeyboardInterrupt
        with mock.patch.object(ka, "_sprint_perform", perform), self.assertRaises(KeyboardInterrupt):
            self.run_until(at(60))
        self.assertEqual(self.row()["status"], "open")
        self.now += MIN
        self.run_until(at(50))
        self.assertEqual((self.row()["status"], self.notices()), ("waiting_extra_reset", self.FULL))

    def test_a_session_cleared_while_it_waits(self):
        self.fill("extra-reset")
        self.run_until(at(40))
        self.sid = NEW
        self.write(NEW, "assistant", at(40))
        conn = store.connect()
        store.update_project(conn, "alpha", manager_session=NEW)
        conn.commit()
        conn.close()
        self.week = 1.0
        self.typed.clear()
        self.run_until(at(50))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"])

    def at_its_stop(self, t):
        """week-full mode: the session idles at its stop until `t`, then its window is reset; -> what is typed after."""
        self.open("week-full")
        self.session = 94.0
        self.run_until(t)
        self.typed.clear()
        self.session, self.reset = 0.0, t + timedelta(hours=5)
        self.cache = None                                   # the sampler reads it now
        self.run_until(RESET + 30 * MIN)
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))
        return self.kinds()

    def test_a_session_reset_a_few_minutes_early_is_resumed(self):
        """The sampler reads the new window before the old one's reset time: the resume stays due."""
        for early in (1, 4, 5):
            with self.subTest(early):
                self.setUp()
                self.assertEqual(self.at_its_stop(RESET - early * MIN), [("sprint_resume", RESET + 2 * MIN)])

    def test_a_session_meter_missing_over_an_early_reset_hides_nothing(self):
        real, t = self.usage, at(150)

        def usage():
            u = real()
            if t <= self.now < t + 20 * MIN:
                u.pop("session")
            return u
        with mock.patch.object(self, "usage", usage):
            kinds = self.at_its_stop(t)
        self.assertEqual(kinds[0][0], "sprint_resume")

    def test_a_limit_lifted_early_without_an_end_rule(self):
        """week-full mode, the session at its limit: an extra reset is more room, and the resume comes at once."""
        self.open("week-full")
        self.run_until(at(20))
        self.write(SID, "assistant", at(20))
        self.run_until(at(24))
        self.limit(at(24))
        self.run_until(at(60))
        self.session, self.week, self.reset = 0.0, 0.0, at(360)
        self.run_until(at(75))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_resume"])
        self.assertIn("reset before its time", self.typed[0][2])
        self.assertNotIn("extra reset)", self.typed[0][2])
        self.assertEqual((self.row()["status"], self.alerts), ("open", []))


class Recorded(EndModesWorld):
    """The usage samples around the one-off reset of 21./22.10. (UTC), one every 15 min."""
    D21, D22 = datetime(2026, 10, 21, tzinfo=UTC), datetime(2026, 10, 22, tzinfo=UTC)
    H = timedelta(hours=1)
    ROWS = [(D21 + 20.75 * H, 99, 85, D21 + 21 * H), (D21 + 21 * H, 0, 85, None), (D21 + 22.25 * H, 97, 100, D22 + 2.5 * H),
            (D21 + 22.5 * H, 48, 8, D22 + 3 * H + 10 * MIN), (D22 + 3 * H, 100, 17, D22 + 3 * H + 10 * MIN),
            (D22 + 3.25 * H, 26, 21, D22 + 8 * H + 10 * MIN), (D22 + 8 * H, 100, 34, D22 + 8 * H + 10 * MIN),
            (D22 + 8.25 * H, 24, 38, D22 + 13 * H + 10 * MIN), (D22 + 13 * H, 100, 50, D22 + 13 * H + 10 * MIN),
            (D22 + 13.25 * H, 20, 54, D22 + 18 * H + 10 * MIN), (D22 + 16 * H + 56 * MIN, 50, 58, D22 + 18 * H + 10 * MIN),
            (D22 + 17 * H, 51, 0, D22 + 18 * H + 10 * MIN)]

    def usage(self):
        t, session, week, reset = [r for r in self.ROWS if r[0] <= self.now][-1]
        end = self.D22 + 17 * self.H
        return {"fetched_at": self.now, "session": {"percent": float(session), "resets_at": reset},
                "weekly": {"percent": float(week), "resets_at": end if self.now < end else end + timedelta(days=7)}}

    def replay(self, mode):
        self.now = self.D21 + 21 * self.H
        os.remove(self.path(SID))
        self.write(SID, "assistant", self.now)
        i = self.open(mode)
        conn = store.connect()
        store.update_sprint(conn, i, started_at=self.now.isoformat(), weekly_reset_at=(self.D22 + 17 * self.H).isoformat())
        conn.commit()
        conn.close()
        for skip, until in ((MIN, self.D21 + 22.6 * self.H), (10 * MIN, self.D22 + 16.9 * self.H), (MIN, self.D22 + 17.2 * self.H)):
            self.skip = skip
            self.run_until(until)
        return [(k, f"{t:%d. %H:%M}") for k, t in self.kinds()]

    def test_week_full(self):
        """100% at 22:15: the end is in the row, no message goes into the full week."""
        self.assertEqual(self.replay("week-full"), [("sprint_ping", "21. 21:50")])
        self.assertEqual((self.row()["status"], self.row()["end_reason"], self.alerts), ("ended", "week full", []))

    def test_extra_reset(self):
        """The wait from 22:15, the reset between the samples of 22:15 and 22:30, then a resume at each session reset
        (the samples, 15 min apart, show it a few minutes late) and pings between them, until the normal weekly reset."""
        kinds = self.replay("extra-reset")
        self.assertEqual([k for k in kinds if k[0] != "sprint_ping"], [
            ("sprint_resume", "21. 22:32"), ("sprint_resume", "22. 03:15"), ("sprint_resume", "22. 08:15"),
            ("sprint_resume", "22. 13:15"), ("sprint_end", "22. 17:01")])
        sent = [t for _, t in self.kinds() if t > self.D21 + 22.5 * self.H]
        self.assertLessEqual(max(b - a for a, b in zip(sent, sent[1:])), sprint.WARM_FOR)
        row = self.row()
        self.assertEqual((row["status"], row["end_reason"], self.alerts), ("ended", "weekly reset", []))
        self.assertEqual(ka.parse_ts(row["extra_reset_at"]), self.D21 + 22.5 * self.H)
        self.assertEqual(self.notices(), self.FULL)


if __name__ == "__main__":
    unittest.main()
