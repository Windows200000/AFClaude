#!/usr/bin/env python3
"""Tests for the pace watch (pace_watch.py and its part of keepalive.py; D-698, docs/pace_watch_plan.md). Temp DBs only.

    python3 -m unittest test_pace_watch
"""
import io
import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import failstop  # noqa: E402
import health_notice  # noqa: E402
import keepalive as ka  # noqa: E402
import pace_watch as pw  # noqa: E402
import run_metrics  # noqa: E402
import store  # noqa: E402
import test_compaction as tc  # noqa: E402
import test_delivery as td  # noqa: E402

UTC = timezone.utc
T0 = datetime(2027, 1, 1, 14, 0, tzinfo=UTC)
END = T0 + timedelta(hours=5)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def line(*pcts, every=5, last=60):
    """Readings `every` minutes apart, the last one at minute `last`."""
    return [pw.Reading(at(last - every * (len(pcts) - 1 - i)), p, END) for i, p in enumerate(pcts)]


def goal(target=95.0, **kw):
    return pw.Goal(target, kw.pop("limit", target), kw.pop("end", END), **kw)


def pace(readings, g=None, workers=0, per=3.0, **kw):
    return pw.assess(now=readings[-1].at, readings=readings, goal=g or goal(), workers=workers, per_worker=per, **kw)


class Rule(unittest.TestCase):
    def test_the_real_pace_against_the_needed_one(self):
        p = pace(line(30, 33, 36, 40, 43, 46, 50))                          # 40 %/h, 45% in 4 h needs 11
        self.assertEqual((p.state, round(p.rate), round(p.need)), ("early", 40, 11))
        self.assertEqual(pace(line(43, 44, 45, 46, 47, 48, 50)).state, "ok")          # 14 %/h
        p = pace(line(20, 20, 20, 21, 21, 21, 21))
        self.assertEqual((p.state, round(p.at_end)), ("short", 29))
        self.assertEqual(pace(line(85, 85, 85, 85, 85, 85, 85)).state, "short")
        self.assertEqual(pace(line(86, 86, 86, 86, 86, 86, 86)).state, "ok")            # a rest the fill-up takes

    def test_full_within_the_last_hour_is_no_early_and_the_last_minutes_are_no_short(self):
        self.assertEqual(pace(line(40, 45, 50, 55, 60, 65, 70, last=240)).state, "ok")     # full in the last hour
        self.assertEqual(pace(line(40, 40, 40, 40, 40, 40, 40, last=292)).state, "ok")

    def test_one_jump_or_an_earlier_window_is_no_pace(self):
        self.assertEqual(pace(line(20, 40)).state, "unknown")
        before = [pw.Reading(at(m), 90, T0) for m in (-30, -20, -10)]
        self.assertEqual(pace(before + line(1, 12, last=10)).state, "unknown")
        self.assertEqual(pace(line(20, 25, 30, 35, 40, 45, 50), since=at(50)).state, "unknown")    # the run is 10 min old

    def test_near_counts_what_running_workers_still_use(self):
        self.assertEqual(pace(line(84, 84, 84, 84, 84, 85, 85), workers=3).state, "ok")
        self.assertEqual(pace(line(84, 84, 84, 84, 84, 85, 86), workers=3).state, "near")
        self.assertEqual(pace(line(80, 80, 80, 80, 80, 80, 80), workers=9).carry, pw.CARRY_MAX)
        self.assertEqual(pace(line(95), workers=3).state, "reached")
        self.assertEqual(pace(line(93)).state, "near")                       # also before there is a pace

    def test_a_week_goal_behind_the_window_stops_at_its_limit_not_at_the_windows_share(self):
        g = goal(30.0, limit=80.0, week=(90.0, 99.0), ratio=0.16)
        self.assertEqual(pace(line(20, 21, 23, 25, 27, 28, 30), g).state, "ok")
        self.assertEqual(pace(line(74, 75, 76, 77, 78, 79, 80), g).state, "reached")
        self.assertEqual(pace(line(20, 20, 20, 20, 20, 20, 20), g).state, "short")       # 10% = 1.6 weekly %

    def test_the_fill_up_starts_by_the_measured_pace_within_40_minutes(self):
        def before(*a):
            return (END - pw.fill_from(END, *a)).total_seconds() / 60
        self.assertEqual(before(95, 30, 1.1), 15)
        self.assertAlmostEqual(before(89, 30, 1.1), 22, places=3)
        self.assertEqual(before(40, 30, 1.1), 40)
        self.assertEqual(before(89, 0, 1.1), 40)

    def test_what_a_worker_still_adds_is_measured(self):
        workers, readings = [], []
        for n in range(8):                                                   # two at a time, 8 % together
            t = n * 60
            workers += [(at(t), at(t + 20)), (at(t + 1), at(t + 15))]
            readings += [pw.Reading(at(t + 1), 10, END), pw.Reading(at(t + 21), 18, END)]
        self.assertEqual(pw.carry_per_worker(workers, readings), (4.0, 8))
        self.assertEqual(pw.carry_per_worker(workers[:6], readings), (pw.CARRY, 3))      # too few
        self.assertEqual(pw.carry_per_worker([(at(0), None)], readings)[1], 0)


class Steps(unittest.TestCase):
    def run_of(self, *states, every=5, g=None):
        """The kinds told for one state per reading."""
        rec, out = None, []
        for i, s in enumerate(states):
            p = pw.Pace(s, 50, g or goal(), 10, 10, 0, 0, None, None)
            rec, kind = pw.step(json.loads(json.dumps(rec)), p, at(i * every))
            if kind:
                out.append((i * every, kind))
        return out

    def test_told_once_when_it_held(self):
        self.assertEqual(self.run_of(*["early"] * 30), [(10, "early")])

    def test_no_flapping(self):
        self.assertEqual(self.run_of(*["early", "ok"] * 15), [])
        self.assertEqual(self.run_of(*(["early"] * 3 + ["ok"]) * 5), [(10, "early")])

    def test_again_only_after_a_change_that_held_and_45_minutes(self):
        self.assertEqual(self.run_of(*["early"] * 3 + ["ok"] * 3 + ["early"] * 20), [(10, "early"), (55, "early")])
        self.assertEqual(self.run_of(*["early"] * 3 + ["short"] * 20), [(10, "early"), (55, "short")])

    def test_near_and_reached_at_once_and_once_a_window(self):
        self.assertEqual(self.run_of("early", "early", "early", "near", "reached", "ok", "near", "reached"),
                         [(10, "early"), (15, "near"), (20, "reached")])

    def test_the_fill_up_only_where_the_run_was_held_back(self):
        self.assertEqual(self.run_of("ok", "ok", "fill", "fill"), [])
        self.assertEqual(self.run_of("near", "ok", "fill", "fill"), [(0, "near"), (10, "fill")])

    def test_a_missing_pace_changes_nothing(self):
        self.assertEqual(self.run_of("short", "unknown", "short", "unknown", "short"), [(10, "short")])

    def test_a_new_window_starts_anew(self):
        def near(end):
            return pw.Pace("near", 94, goal(end=end), 1, 1, 0, 0, None, None)
        rec, _ = pw.step(None, near(END), at(0))
        self.assertIsNone(pw.step(rec, near(END), at(5))[1])
        self.assertEqual(pw.step(rec, near(END + timedelta(hours=5)), at(300))[1], "near")


class Watch(tc.Env):
    """The keep-alive's side: a run of 60 min, its window ends in 3 h."""
    NAMES = tc.Env.NAMES + ("_fillup_ratio", "_fillup_rows")

    def setUp(self):
        super().setUp()
        self.reset = (self.now + timedelta(hours=3)).replace(microsecond=0)
        self.usage["session"] = {"percent": 50.0, "resets_at": self.reset}
        self.usage["fetched_at"] = self.now
        ka._fillup_ratio, ka._fillup_rows = lambda: 0.16, lambda: []
        self.readings = []
        p = mock.patch.object(run_metrics, "load_readings", lambda lo, hi: self.readings)
        p.start()
        self.addCleanup(p.stop)
        ka.save_watch({})
        self.start()
        self.write([tc.owner(self.ago(61)), tc.assistant(self.ago(3), ctx=100_000)])

    def ago(self, minutes):
        return self.now - timedelta(minutes=minutes)

    def start(self, **rec):
        ka.save_state({"handled": {"window-start-x": {"at": self.ago(60).isoformat(), "result": "continued-in-place",
                                                      "session": tc.SID, "prompt": "continue", **rec}}, "fires": {}})

    def worker(self, agent):
        """A subagent at work: its open run and a transcript written just now."""
        conn = store.connect()
        try:
            actions.perform(conn, "run.open", {"session": tc.SID, "agent_id": agent}, actor="runner:hook", via="runner")
        finally:
            conn.close()
        sub = os.path.join(self.path[:-len(".jsonl")], "subagents")
        os.makedirs(sub, exist_ok=True)
        open(os.path.join(sub, f"agent-{agent}.jsonl"), "w").close()
        self.addCleanup(self.end_workers)

    def end_workers(self):
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("DELETE FROM agent_runs")
        finally:
            conn.close()

    def tick(self, minutes=0, rate=None):
        """A reading `minutes` from now; rate: the readings before it rose at so many %/h."""
        now = self.now + timedelta(minutes=minutes)
        self.usage["fetched_at"] = now
        if rate is not None:
            self.readings = [{"t": now - timedelta(minutes=b), "session": self.usage["session"]["percent"] - rate * b / 60,
                              "session_resets_at": self.reset, "stale": False} for b in range(35, 0, -5)]
        return ka.pace_watch_tick(tc.SID, now)

    def held(self, rate):
        """Three readings of the same pace: 10 minutes."""
        for m in (0, 5, 10):
            self.tick(m, rate)

    def waiting(self):
        return (ka.load_state().get("pace_lines") or {}).get(tc.SID)

    def act(self):
        return (ka.load_watch().get("acts") or {}).get(ka.act_name("pace", tc.SID))

    def test_a_line_waits_for_the_session_and_nothing_is_typed(self):
        self.held(40)
        w = self.waiting()
        self.assertEqual((w["kind"], w["until"]), ("early", self.reset.isoformat()))
        self.assertRegex(w["text"], r"^AFClaude pace: session 50% of 95%, until \d\d:\d\d; needs 16 session %/h, runs at 40 "
                                    r"\(full about \d\d:\d\d\)\. On track to fill too early")
        self.tick(14, 40)
        self.assertEqual((self.sent, self.act()), ([], None))

    def test_a_run_started_in_chat_is_watched_the_same(self):
        self.start(kind="chat", prompt="chat")
        self.held(40)
        self.assertEqual(self.waiting()["kind"], "early")

    def test_nothing_without_a_run_or_in_a_fill_up_run(self):
        ka.save_state({"handled": {}, "fires": {}})
        self.held(40)
        self.assertIsNone(self.waiting())
        self.start(prompt="fillup")
        self.held(40)
        self.assertIsNone(self.waiting())

    def test_nothing_in_a_sprint(self):
        with mock.patch.object(ka, "sprint_of", lambda sid: {"id": 1, "status": "running"}):
            self.held(40)
        self.assertIsNone(self.waiting())

    def test_an_old_reading_says_nothing_and_pauses_nothing(self):
        self.usage["fetched_at"] = self.ago(25)
        self.assertEqual(ka.pace_watch_tick(tc.SID, self.now), "")
        self.assertIsNone((ka.load_state().get("pace_watch") or {}).get(tc.SID))
        self.assertFalse(self.paused()["paused"])

    def test_a_line_that_is_over_goes(self):
        self.held(40)
        self.tick(14, 16)
        self.assertIsNone(self.waiting())

    def test_running_workers_count_near_the_target(self):
        self.usage["session"]["percent"] = 87.0
        for a in ("a1", "a2", "a3"):
            self.worker(a)
        self.tick(0, 5)
        w = self.waiting()
        self.assertEqual(w["kind"], "near")
        self.assertIn("3 running workers will add about 9%", w["text"])
        self.assertIn("the fill-up to 99% begins", w["text"])

    def test_after_the_target_the_fill_up_by_the_measured_pace_not_at_40_minutes(self):
        self.usage["session"] = {"percent": 95.0, "resets_at": (self.now + timedelta(minutes=28)).replace(microsecond=0)}
        self.tick()
        self.assertEqual(self.waiting()["kind"], "reached")
        ka.save_state({**ka.load_state(), "pace_lines": {}})
        self.tick(8)                                           # 20 min before the reset
        self.assertIsNone(self.waiting())
        self.tick(14)                                          # 14 min before it
        self.assertEqual(self.waiting()["kind"], "fill")
        self.assertIn("up to 99%", self.waiting()["text"])

    def test_the_last_stretch_counts_the_week_by_the_same_numbers(self):
        self.usage["weekly"] = {"percent": 95.0, "resets_at": self.now + timedelta(hours=3)}
        self.held(1)
        self.assertEqual(self.waiting()["kind"], "short")
        self.assertIn("week 95% of 99%", self.waiting()["text"])
        g = ka.pace_goal(self.now, self.usage)
        said = ka.last_stretch_pace_text(self.now, self.usage)
        weekly = float(re.search(r"= ([\d.]+) weekly %/h", said).group(1))
        hours = (g.end - self.now).total_seconds() / 3600
        self.assertAlmostEqual((g.target - 50) * 0.16 / hours, weekly, delta=0.06)

    def test_the_weeks_top_comes_before_the_session_stop(self):
        self.usage["weekly"]["percent"] = 97.0
        with mock.patch.object(ka, "in_last_mile", lambda *a: False):
            g = ka.pace_goal(self.now, self.usage)
        self.assertEqual((round(g.limit, 1), g.week), (62.5, (97.0, 99.0)))

    def test_the_report_shows_the_same_numbers(self):
        self.held(40)
        said = ka.pace_report(tc.SID, self.now + timedelta(minutes=10), self.usage)
        self.assertIn(self.waiting()["text"][len(pw.PREFIX):].split(". On track")[0], said)
        self.assertIn("on track to fill too early", said)
        self.assertIn("no usage reading", ka.pace_report(tc.SID, self.now, None))

    def test_a_clean_stop_ends_it(self):
        self.held(40)
        ka.mark_run_stopped(tc.SID, self.now + timedelta(minutes=10))
        st = ka.load_state()
        self.assertFalse(st.get("pace_lines") or st.get("pace_watch"))

    def test_a_cleared_session_is_not_told_again(self):
        self.held(40)
        st = ka.load_state()
        st["cleared"] = {tc.SID: {"to": tc.NEW}}
        ka.save_state(st)
        self.assertEqual(ka._pace_told(tc.NEW, ka.load_state())["held"], "early")

    # ---- waking an idle session
    def short(self):
        self.held(2)
        self.assertEqual((self.waiting()["kind"], self.act()), ("short", None))      # a hook may take it first
        self.tick(14, 2)
        return self.act()["key"]

    def go(self, key):
        return ka._act_pace(tc.SID, ka._now(), tc.Armed(), key)

    def test_an_idle_session_is_woken_when_it_does_not_fill(self):
        key = self.short()
        self.make_old()
        self.assertIsNone(self.go(key)[0])
        (_, text), = self.sent
        self.assertTrue(text.startswith("[keep-alive] AFClaude pace: session 50%"), text)
        self.assertEqual(self.fire_kw[-1]["prompt"], "pace")
        self.assertIsNone(self.waiting())
        self.assertIn("told meanwhile", self.go(key)[1])
        self.assertEqual(len(self.sent), 1)

    def test_not_in_a_turn_and_not_over_the_owner(self):
        key = self.short()
        self.assertIn("a turn is running", self.go(key)[1])
        self.make_old()
        self.typing = "a draft in the input box"
        when, note = self.go(key)
        self.assertIn("a draft", note)
        self.assertIsNotNone(when)
        self.assertEqual(self.sent, [])

    def test_not_with_a_cold_cache_and_not_when_closed(self):
        key = self.short()
        self.write([tc.owner(self.ago(90)), tc.assistant(self.ago(70), ctx=100_000)])
        self.make_old()
        self.assertIn("cache has expired", self.go(key)[1])
        ka.preflight = lambda sid: (True, [], "resume")
        self.assertIn("closed", self.go(key)[1])
        self.assertEqual(self.sent, [])

    def test_early_and_near_wake_nobody_and_reached_only_with_workers(self):
        for kind, workers, wakes in (("early", 2, False), ("near", 2, False), ("reached", 0, False), ("reached", 1, True),
                                     ("short", 0, True)):
            row = {"kind": kind, "workers": workers, "at": self.ago(5).isoformat()}
            self.assertEqual(bool(ka._pace_wakes(tc.SID, row, True, self.now)), wakes, (kind, workers))

    def test_the_fill_up_wakes_at_once_unless_the_keep_alives_own_run_does_it(self):
        fill = {"kind": "fill", "workers": 0, "at": self.now.isoformat()}
        self.assertTrue(ka._pace_wakes(tc.SID, fill, False, self.now))
        ka.save_fillup({"plans": {tc.SID: {"status": "wait"}}})
        self.assertFalse(ka._pace_wakes(tc.SID, fill, False, self.now))
        self.assertTrue(ka._pace_wakes(tc.SID, fill, True, self.now))

    def test_a_failed_send_is_an_error_and_the_line_stays(self):
        key = self.short()
        self.make_old()
        with mock.patch.object(ka, "fire", lambda *a, **k: (1, "", "no tmux")), self.assertRaises(failstop.Failed):
            self.go(key)
        self.assertIsNotNone(self.waiting())


class Hooks(td.PromptHook):
    """The two hooks hand the line over, once."""
    def setUp(self):
        super().setUp()
        until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        actions.state_save(self.conn, "keepalive", {
            "pace_lines": {self.tm_session: {"text": "AFClaude pace: near", "until": until}},
            "pace_notes": {self.tm_session: {"text": "this chat counts as a run", "until": until}}},
            mode="file", actor="runner:keepalive", via="runner")

    def tool_call(self, **payload):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"session_id": self.tm_session, **payload}))), \
                mock.patch("sys.stdout", out), mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}):
            health_notice.main()
        return json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"] if out.getvalue() else ""

    def test_the_next_prompt_carries_it_once(self):
        self.assertIn("\nAFClaude pace: near", self.prompt()[0])
        self.assertNotIn("AFClaude pace", self.prompt()[0])

    def test_a_tool_call_carries_it_once_not_a_subagents(self):
        self.assertEqual(self.tool_call(agent_id="a1"), "")
        self.assertEqual(self.tool_call(session_id=self.sess["B"]), "")
        self.assertEqual(self.tool_call(), "AFClaude pace: near")
        self.assertEqual(self.tool_call(), "")

    def test_the_wakes_own_message_takes_it_and_leaves_the_runs_note(self):
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}):
            self.assertEqual(td.reminder.pace_line(self.tm_session, "[keep-alive] AFClaude pace: near"), "")
            self.assertEqual(td.reminder.pace_notice(self.tm_session, "[keep-alive] AFClaude pace: near"), "")
            self.assertEqual(self.tool_call(), "")
            self.assertEqual(td.reminder.pace_notice(self.tm_session, "hi"), "this chat counts as a run")

    def test_a_local_command_leaves_it_and_a_busy_database_too(self):
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}):
            self.assertEqual(td.reminder.pace_line(self.tm_session, "/usage"), "")
        with mock.patch.object(pw, "take", side_effect=store.DBError("busy")):
            self.assertEqual(self.tool_call(), "")
        self.assertEqual(self.tool_call(), "AFClaude pace: near")


for _n in [n for n in dir(td.PromptHook) if n.startswith("test_")]:
    setattr(Hooks, _n, None)

if __name__ == "__main__":
    unittest.main()
