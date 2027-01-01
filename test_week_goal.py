#!/usr/bin/env python3
"""The week full by a set date, with a reserve (docs/full_by_date_design.md; D-681, D-682, D-683): week_goal.py, its
actions, the CLI, and how a goal ends by itself. The cases of the design's §6 by number. Offline."""
import contextlib
import io
import json
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic DB / data dir)
import actions  # noqa: E402
import afclaude_config  # noqa: E402
import export_quickview as qv  # noqa: E402
import fillup  # noqa: E402
import keepalive as ka  # noqa: E402
import pacing  # noqa: E402
import prompts  # noqa: E402
import run_now  # noqa: E402
import schedule  # noqa: E402
import sprint  # noqa: E402
import stage_eta as se  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402
import usage_review  # noqa: E402
import week_goal as wg  # noqa: E402
from test_sprint_job import MIN, T0, WEEK, EndModesWorld, at  # noqa: E402

UTC = timezone.utc
TZ = ZoneInfo("Europe/Berlin")
# the design's base week: reset Thu 17:00, goal Sun 24:00, now Fri 22:00 (Berlin), a full session = 12%
RESET = datetime(2027, 1, 7, 17, 0, tzinfo=TZ).astimezone(UTC)
GOAL = datetime(2027, 1, 4, 0, 0, tzinfo=TZ).astimezone(UTC)
NOW = datetime(2027, 1, 1, 22, 0, tzinfo=TZ).astimezone(UTC)
H, D = timedelta(hours=1), timedelta(days=1)


def goal(**kw):
    return wg.Goal(**{"at": GOAL, "kind": "promo_ends", "reserve": 0.0, "unit": "pct", "cycle_reset": RESET,
                      "set_at": NOW - H, **kw})


def check(**kw):
    return wg.check(**{"at": GOAL.isoformat(), "kind": "full_by", "reserve": 0, "unit": "pct", "week_pct": 60,
                       "weekly_reset": RESET.isoformat(), "read_at": NOW, "ratio": None, "top": 99.0, "now": NOW, **kw})


class Days(unittest.TestCase):
    TODAY = date(2027, 1, 1)            # a Friday

    def test_the_forms_of_a_day(self):
        for text, want in (("Mon", date(2027, 1, 4)), ("monday", date(2027, 1, 4)), ("fri", self.TODAY),
                           ("today", self.TODAY), ("tomorrow", date(2027, 1, 2)), ("2027-01-04", date(2027, 1, 4)),
                           ("4.1.2027", date(2027, 1, 4)), ("4.1.", date(2027, 1, 4)), ("31.12.", date(2027, 12, 31))):
            self.assertEqual(wg.day(text, self.TODAY), want, text)
        for bad in ("soon", "2027-02-30", "30.2.", "4/1", ""):
            with self.assertRaises(ValueError, msg=bad):
                wg.day(bad, self.TODAY)

    def test_case_16_a_day_means_midnight_before_it_also_across_a_clock_change(self):
        self.assertEqual(wg.promo_ends("Mon", TZ, NOW), GOAL)
        before = datetime(2027, 3, 26, 12, 0, tzinfo=TZ)            # the clocks go forward on Sun 28.3.
        self.assertEqual(wg.promo_ends("Mon", TZ, before), datetime(2027, 3, 28, 22, 0, tzinfo=UTC))
        self.assertEqual(wg.promo_ends("Sun", TZ, before), datetime(2027, 3, 27, 23, 0, tzinfo=UTC))

    def test_a_day_with_a_time(self):
        self.assertEqual(wg.full_by("Sun 24:00", TZ, NOW), GOAL)
        self.assertEqual(wg.full_by("2027-01-03 20:30", TZ, NOW), datetime(2027, 1, 3, 19, 30, tzinfo=UTC))
        for bad in ("Sun", "Sun 24:30", "Sun 9", "2027-03-28 02:30"):    # the last: skipped by the clock change
            with self.assertRaises(ValueError, msg=bad):
                wg.full_by(bad, TZ, NOW)


class Check(unittest.TestCase):
    def refused(self, part, **kw):
        with self.assertRaises(ValueError) as e:
            check(**kw)
        self.assertIn(part, str(e.exception))

    def test_cases_1_and_2_only_a_time_ahead_in_the_running_week(self):
        self.refused("resets before", at=(GOAL + 7 * D).isoformat())
        self.refused("resets before", at=RESET.isoformat())
        self.refused("already passed", at=(NOW - 10 * H).isoformat())

    def test_never_set_blind(self):
        for k in ("week_pct", "weekly_reset", "read_at"):
            self.refused("needs both", **{k: None})
        self.refused("too old", read_at=NOW - 2 * H)
        self.refused("too old", weekly_reset=(NOW - H).isoformat(), at=(NOW + H).isoformat())

    def test_the_reserve(self):
        self.refused("below 0", reserve=-1)
        self.refused("less than the whole week", reserve=100)
        self.refused("less than the whole week", reserve=9, unit="sessions", ratio=0.12)
        self.refused("measured cost", reserve=1, unit="sessions")
        self.refused("number", reserve="ten")
        self.refused("unit", unit="hours")
        self.refused("kind", kind="soon")

    def test_cases_3_and_4_a_week_already_at_the_top_is_accepted_with_a_warning(self):
        self.assertEqual(check(reserve=10)[1], [])
        for pct, reserve, top in ((80, 30, "70%"), (92, 10, "90%"), (99, 0, "99%")):
            g, warn = check(week_pct=pct, reserve=reserve)
            self.assertEqual(g.reserve, reserve)
            self.assertIn(f"filled to {top} at most", warn[0])


class Resolve(unittest.TestCase):
    def aim(self, g, now=NOW, reset=RESET, ratio=0.12, top=99.0):
        return wg.resolve(g, reset, now, ratio, top)

    def test_no_goal_is_the_reset_and_the_setting(self):
        reset = RESET + timedelta(milliseconds=320)                     # as the meter gave it, not rounded
        a = self.aim(None, reset=reset, top=97)
        self.assertEqual((a.aim, a.top, a.quota, a.limit, a.phase, a.active), (reset, 97.0, 100.0, 100.0, "none", False))
        self.assertIs(a.after(), a)

    def test_before_and_after_the_goal(self):
        a = self.aim(goal())
        self.assertEqual((a.aim, a.top, a.phase, a.reset, a.name), (GOAL, 99.0, "before", RESET, "goal"))
        a = self.aim(goal(reserve=10.0), GOAL)
        self.assertEqual((a.aim, a.top, a.quota, a.phase, a.name), (RESET, 90.0, 90.0, "after", "weekly reset"))
        self.assertEqual(self.aim(goal(reserve=10.0)).after(), a)
        self.assertFalse(self.aim(goal(), RESET + H, RESET + 7 * D).active)

    def test_the_usual_target_stays_the_most(self):
        self.assertEqual(self.aim(goal(reserve=0.5)).top, 99.0)
        self.assertEqual(self.aim(goal(reserve=3.0), top=95.0).top, 95.0)

    def test_case_15_a_reserve_in_sessions_follows_the_measured_ratio(self):
        g = goal(reserve=1.0, unit="sessions")
        self.assertEqual([round(self.aim(g, ratio=r).top, 6) for r in (0.12, 0.10, lambda: 0.10)], [88.0, 90.0, 90.0])
        self.aim(goal(reserve=10.0), ratio=mock.Mock(side_effect=AssertionError("not needed")))


class FateOf(unittest.TestCase):
    def test_a_reading_that_changes_nothing(self):
        for reset in (None, RESET, RESET + timedelta(seconds=1), RESET + timedelta(minutes=4), NOW - H):
            self.assertEqual(wg.fate(goal(), reset, NOW), "keep", reset)

    def test_the_week_is_over(self):
        self.assertEqual(wg.fate(goal(), None, RESET), "ended")
        self.assertEqual(wg.fate(goal(), RESET + 7 * D, RESET - timedelta(minutes=1)), "ended")   # no move of the reset

    def test_cases_9_and_10_the_reset_moves(self):
        self.assertEqual(wg.fate(goal(), RESET - 5 * D, NOW), "past_reset")          # Sat
        self.assertEqual(wg.fate(goal(), RESET - D, NOW), "moved")                   # Wed
        self.assertEqual(wg.fate(goal(), RESET - D, GOAL + H), "moved")              # after the goal: still this week

    def test_an_early_reset(self):
        self.assertEqual(wg.fate(goal(), NOW + 7 * D, NOW), "moved")                 # before the goal: the new week is filled
        later = GOAL + D
        self.assertEqual(wg.fate(goal(), later + 7 * D, later), "ended")             # after it: the reserve did its job
        self.assertFalse(wg.resolve(goal(reserve=10.0), later + 7 * D, later, 0.12, 99.0).active)


class Stored(unittest.TestCase):
    """The row, its actions, the runner's tick and the CLI, on the real clock."""
    def setUp(self):
        testenv.fresh_db(self)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        self.now = datetime.now(UTC)
        self.reset = wg.reset_time(self.now + 5 * D)
        self.at = wg.reset_time(self.now + 2 * D)

    def set(self, actor="owner", **kw):
        return actions.perform(self.conn, "goal.set", {
            "at": self.at.isoformat(), "kind": "full_by", "weekly_reset": self.reset.isoformat(), "week_pct": 60,
            "read_at": self.now.isoformat(), "reserve": 10, **kw}, actor=actor, via="cli")

    def audits(self, action):
        return [r["action"] for r in self.conn.execute("SELECT action FROM audit_log WHERE action=?", (action,))]

    def tick(self, reset=None, fetched=None):
        u = {"fetched_at": fetched or datetime.now(UTC) + H, "weekly": {"percent": 60.0, "resets_at": reset or self.reset}}
        with mock.patch.object(ka, "usage_cache_checked", return_value=u), mock.patch.object(ka, "log"), \
                mock.patch.object(ka, "fail_stop", side_effect=AssertionError):
            return ka.week_goal_tick(datetime.now(UTC), None)

    def test_set_replace_and_clear(self):
        self.assertIsNone(afclaude_config.week_goal())
        r = self.set()
        self.assertEqual(r["warnings"], [])
        g = afclaude_config.week_goal()
        self.assertEqual((g.at, g.reserve, g.unit, g.cycle_reset), (self.at, 10.0, "pct", self.reset))
        self.set(reserve=1, unit="sessions", ratio=0.12)
        self.assertEqual(afclaude_config.week_goal().unit, "sessions")
        self.assertIsNotNone(actions.perform(self.conn, "goal.clear", {}, actor="owner", via="cli")["cleared"])
        self.assertIsNone(afclaude_config.week_goal())
        self.assertIsNone(actions.perform(self.conn, "goal.clear", {}, actor="owner", via="cli")["cleared"])
        self.assertEqual((len(self.audits("goal.set")), len(self.audits("goal.clear"))), (2, 1))

    def test_a_refused_goal_stores_nothing(self):
        with self.assertRaises(ValueError):
            self.set(at=(self.reset + D).isoformat())
        self.assertIsNone(afclaude_config.week_goal())

    def test_a_damaged_row_is_an_error_not_no_goal(self):
        store.put_setting(self.conn, actions.WEEK_GOAL_KEY, {"at": "soon"}, "test")
        self.conn.commit()
        with self.assertRaises(ValueError):
            afclaude_config.week_goal()
        with mock.patch.object(ka, "fail_stop") as stop:
            ka.week_goal_tick(self.now, None)
        self.assertEqual(stop.call_count, 1)

    def test_the_tick_leaves_a_running_goal(self):
        with mock.patch.object(ka, "usage_cache_checked", side_effect=AssertionError("no goal: nothing is read")):
            self.assertEqual(ka.week_goal_tick(self.now, None), {"note": ""})
        self.set()
        self.assertEqual(self.tick(), {"note": ""})
        self.assertEqual(self.tick(self.reset - D, fetched=self.now - H), {"note": ""})    # read before it was set

    def test_case_10_a_moved_reset_is_stored(self):
        self.set()
        self.tick(self.reset - D)
        self.assertEqual(afclaude_config.week_goal().cycle_reset, self.reset - D)
        self.assertEqual(self.audits("goal.moved"), ["goal.moved"])

    def test_case_9_a_reset_before_the_goal_clears_it_with_a_notice(self):
        self.set()
        self.tick(self.at - 3 * H)
        self.assertIsNone(afclaude_config.week_goal())
        n = self.conn.execute("SELECT * FROM notices").fetchall()
        self.assertEqual([x["title"] for x in n], ["The date for a full week no longer applies"])

    def test_the_week_s_end_clears_it_without_a_notice(self):
        self.set()
        with mock.patch.object(ka, "usage_cache_checked", return_value=None), mock.patch.object(ka, "log"):
            ka.week_goal_tick(self.reset, None)
        self.assertIsNone(afclaude_config.week_goal())
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0], 0)

    def test_the_runner_clears_only_the_goal_it_looked_at(self):
        self.set()
        r = actions.perform(self.conn, "goal.clear", {"set_at": "2020-01-01T00:00:00+00:00"}, actor="runner:keepalive",
                            via="runner")
        self.assertIsNone(r["cleared"])
        self.assertIsNotNone(afclaude_config.week_goal())

    def cli(self, *argv, pct=60.0):
        u = {"fetched_at": datetime.now(UTC), "weekly": {"percent": pct, "resets_at": self.reset}}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ka, "fresh_usage", return_value=u if pct is not None else None), \
                mock.patch.object(ka, "usage_cache_checked", return_value=u), \
                mock.patch.object(ka, "_fillup_ratio", return_value=0.12), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tasks.main(["goal", *argv])
        return rc or 0, out.getvalue(), err.getvalue()

    def test_the_cli(self):
        self.assertIn("no goal", self.cli("show")[1])
        day = (self.now + 2 * D).astimezone(TZ).date()
        rc, out, _ = self.cli("set", "--promo-ends", day.isoformat(), "--reserve", "10")
        self.assertEqual(rc, 0)
        self.assertIn("filled to 90%, 10% stay free", out)
        self.assertEqual(afclaude_config.week_goal().at, wg.promo_ends(day.isoformat(), TZ, self.now))
        rc, out, _ = self.cli("set", "--full-by", f"{day.isoformat()} 12:00", "--reserve-sessions", "1", pct=95.0)
        self.assertIn("filled to 88%, 12% stay free", out)
        self.assertIn("note: The week is already at 95%", out)
        self.assertEqual(json.loads(self.cli("show", "--json")[1])["unit"], "sessions")
        self.assertIn("cleared", self.cli("clear")[1])
        rc, _, err = self.cli("set", "--promo-ends", day.isoformat(), pct=None)
        self.assertNotEqual(rc, 0)
        self.assertIn("needs both", err)
        self.assertIsNone(afclaude_config.week_goal())


SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
RUN = "continued-in-place"


class InKeepalive(unittest.TestCase):
    """keepalive.py's last stretch, linear rule, pace, run timing and fill-up with a stored goal (Sun 24:00, reset
    Thu 17:00), a full session = 12%."""
    def setUp(self):
        testenv.fresh_db(self)
        self.addCleanup(testenv.clear_settings)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        self.week = {"percent": 80.0, "resets_at": RESET}
        self.usage = {"fetched_at": NOW, "weekly": self.week, "session": {}}
        self.st = {"handled": {}, "fires": {}}
        for m, name, v in ((ka, "_fillup_ratio", lambda: 0.12), (pacing, "ratio_info", lambda rows=None: (0.12, "test")),
                           (ka, "usage_cache_checked", lambda: self.usage), (ka, "read_usage_cache", lambda: self.usage),
                           (ka, "_fillup_rows", lambda: []), (ka, "transcript_path", lambda sid: None),
                           (ka, "run_active", lambda *a: None), (ka, "log", lambda *a: None),
                           (ka, "load_state", lambda: self.st)):
            p = mock.patch.object(m, name, v)
            p.start()
            self.addCleanup(p.stop)
        self.store(0.0)

    def store(self, reserve):
        store.put_setting(self.conn, actions.WEEK_GOAL_KEY, wg.to_row(goal(reserve=reserve)), "test")
        self.conn.commit()

    def handled(self, key, at):
        self.st["handled"][key] = {"at": at.isoformat(), "result": RUN, "session": SID}

    def test_case_6_the_slots_count_back_from_the_goal(self):
        now = GOAL - 7 * H
        self.assertEqual(ka.last_mile_left(RESET, now, 80.0), 7 * H)
        self.assertEqual(ka.last_mile_next_start(now), GOAL - 5 * H)
        p = ka.last_stretch_plan(SID, now, self.st)
        self.assertEqual((p["key"], p["slot"], p["resets_at"]), (ka.last_mile_key(GOAL, 2), 2, GOAL))
        self.store(10.0)                                      # 10% left to the top: one window
        self.assertIsNone(ka.last_mile_left(RESET, now, 80.0))
        self.assertIsNone(ka.last_stretch_plan(SID, now, self.st))
        self.assertEqual(ka.last_mile_next_start(now), GOAL - 5 * H)

    def test_the_two_stretches_never_share_a_key(self):
        self.handled(ka.last_mile_key(GOAL, 1), GOAL - 4 * H)
        self.assertIs(ka.last_mile_next_slot(GOAL - 3 * H, self.st), False)
        self.assertEqual(ka.last_mile_next_start(GOAL - 3 * H), RESET - 10 * H)      # then the reset's own stretch
        p = ka.last_stretch_plan(SID, RESET - 3 * H, self.st)
        self.assertEqual(p["key"], ka.last_mile_key(RESET, 1))

    def test_a_top_up_stops_at_the_goal_and_at_the_top(self):
        key = ka.last_mile_key(GOAL, 1)
        self.handled(key, GOAL - 4 * H)
        p = ka.last_stretch_plan(SID, GOAL - 3 * H, self.st)
        self.assertEqual((p["key"], p["resets_at"]), (f"{key}-r1", GOAL))
        self.assertIsNone(ka.last_stretch_plan(SID, GOAL - timedelta(minutes=10), self.st))
        self.store(10.0)
        self.week["percent"] = 89.0
        self.assertIsNone(ka.last_stretch_plan(SID, GOAL - 3 * H, self.st))
        self.assertIn("target 90%", ka.refire_blocked(self.usage, GOAL - 3 * H))

    def test_the_slot_s_start_ends_at_the_goal_and_fills_to_the_top(self):
        self.store(10.0)
        fired = []
        p = ka.last_stretch_plan(SID, GOAL - 5 * H, self.st)
        with mock.patch.object(ka, "automation_paused", return_value=False), \
                mock.patch.object(ka, "skip_for_sprint", return_value=None), \
                mock.patch.object(ka, "stall_status", return_value=("NO_STALL", "x", None)), \
                mock.patch.object(ka, "fresh_usage", return_value=self.usage), \
                mock.patch.object(ka, "decided", return_value=True), \
                mock.patch.object(ka, "handle_fire", side_effect=lambda sid, stall, *a: fired.append(stall)):
            ka.last_stretch_act(SID, GOAL - 5 * H, self.st, mock.Mock(arm=True), p)
        self.assertEqual((fired[0]["start_at"], fired[0]["run_end"]), (GOAL - 5 * H, GOAL))
        self.assertEqual(fired[0]["fields"], {"last_stretch_target_pct": "90", **wg.finish_words(GOAL, TZ)})
        self.assertIn("up to 90%", fired[0]["budget"])

    def test_the_pace_aims_at_the_goal(self):
        t = ka.last_stretch_pace_text(GOAL - 3 * H, self.usage)
        self.assertIn("(80% to 99%) by 23:45 CET (2h45m)", t)
        self.assertIn("date set for a full week (00:00 CET) counts here", t)
        self.assertIn("before the goal at 00:00", ka.last_stretch_pace_text(GOAL - timedelta(minutes=5), self.usage))
        self.store(10.0)
        text = ka.run_pace_text(SID, {}, GOAL - 3 * H, self.usage)
        self.assertIn("fill the week to 90%", text)
        t = ka.last_stretch_pace_text(RESET - 3 * H, self.usage)        # after the goal: the reset again, still up to 90%
        self.assertIn("(80% to 90%) by 16:45 CET", t)
        self.assertNotIn("date set", t)

    def test_case_13_no_start_is_planned_past_the_goal(self):
        testenv.set_setting("last_mile_hours", 0)                 # else Sun 23:00 is in the last stretch and starts at once
        testenv.set_setting("run_start_factor", 1.0)
        d = {"headroom": 1.2, "last_mile": False}         # a small budget: planned late in the window
        for at, latest in ((GOAL - H, GOAL - fillup.PACE_AIM_BEFORE), (GOAL + 23 * H, GOAL + 28 * H)):
            t = ka.run_timing(SID, at, self.usage, d)
            self.assertEqual(t["end"], latest)
            self.assertTrue(at <= t["start"] < latest, t)
        with mock.patch.object(ka, "pending_deferral", return_value=None):
            self.assertLess(ka.planned_next_start(SID, GOAL - 2 * H, self.usage, [], 0.12), GOAL)
        testenv.set_setting("last_mile_hours", "auto")
        go = ka.budget_eval(self.usage, GOAL - H)
        self.assertTrue(go["go"] and go["last_mile"], go["reason"])
        self.assertIsNone(ka.run_timing(SID, GOAL - H, self.usage, go))

    def test_case_17_the_linear_rule(self):
        testenv.set_setting("usage_model", "linear")
        now = NOW
        self.week["percent"] = 35.0
        with mock.patch.object(ka, "_limit_ratio", return_value=0.12):
            d = ka.budget_eval(self.usage, now)               # 29 h into the week, 50 h to the goal: 35 -> 95%
            self.assertEqual((d["go"], d["phase"]), (False, "before"), d["reason"])
            self.assertIn("at the goal", d["reason"])
            self.week["percent"] = 32.0
            self.assertTrue(ka.budget_eval(self.usage, now)["go"])
            self.store(10.0)                                  # less the reserve: 87% is over 80
            self.assertFalse(ka.budget_eval(self.usage, now)["go"])
            self.week["percent"] = 84.0
            d = ka.budget_eval(self.usage, GOAL - H)
            self.assertEqual((d["go"], round(d["headroom"], 6), d["top"]), (True, 6.0, 90.0), d["reason"])
            self.week["percent"] = 90.0                       # the reset soon after the window end is no way past the top
            for at in (GOAL - H, GOAL + D, RESET - H):
                d = ka.budget_eval(self.usage, at)
                self.assertEqual((d["go"], d["headroom"]), (False, 0.0), d["reason"])

    def test_no_fill_up_passes_the_top(self):
        at = GOAL + 4 * H                                     # Mon 04:00, a session window that resets at 05:00
        self.usage["session"] = {"percent": 40.0, "resets_at": at + H}
        run = {"at": (at - H).isoformat(), "result": RUN, "session": SID, "budget_pct": 12.0,
               "usage": {"weekly": {"percent": 80.0}}}
        self.st["handled"]["window-start-x"] = run
        self.week["percent"] = 84.0
        with mock.patch.object(ka, "pending_deferral", return_value=None), \
                mock.patch.object(ka, "_limit_hit_in", return_value=False), \
                mock.patch.object(pacing, "minutes_since_user", return_value=600.0):
            free = ka.fillup_decision(SID, at, self.usage)
            self.assertNotIn("week goal", free["reason"])
            self.store(10.0)                                  # 7.2% would go to 91%
            d = ka.fillup_decision(SID, at, self.usage)
        self.assertEqual(d["status"], "skip")
        self.assertIn("left to the week goal's 90%", d["reason"])


class InSprint(EndModesWorld):
    """Case 11: a kept reserve also stops a sprint (D-683), in both end modes (D-404); the reset stays the real one."""
    def keep(self, reserve=10.0, unit="pct", goal_at=T0 + 2 * D, cycle_reset=WEEK):
        g = wg.Goal(goal_at, "promo_ends", reserve, unit, cycle_reset, T0 - H)
        conn = store.connect()
        try:
            store.put_setting(conn, actions.WEEK_GOAL_KEY, wg.to_row(g), "test")
            conn.commit()
        finally:
            conn.close()

    def full(self, mode, week, t=at(30), **kw):
        self.fill(mode, t, **kw)
        self.week = week

    def test_case_11_it_ends_at_the_reserve(self):
        self.keep()
        self.full("week-full", 89.0)
        self.run_until(at(90))
        self.assertEqual(self.row()["status"], "open")
        self.assertIn("week 89% of 90% (10% stays free for the owner)", self.typed[-1][2])      # its ping
        self.typed.clear()
        self.week = 90.0
        self.run_until(at(140))
        self.assertEqual([k for k, _ in self.kinds()], ["sprint_end"])
        self.assertIn("the sprint is over (week full up to the 10% that stays free for the owner)", self.typed[0][2])
        self.assertEqual((self.row()["status"], self.alerts, self.notices()), ("ended", [], []))

    def test_after_the_goal_the_reserve_still_stops_it(self):
        self.keep(goal_at=T0 - 30 * MIN)
        self.full("week-full", 90.0)
        self.run_until(at(60))
        self.assertEqual(self.row()["end_reason"], "week full up to the 10% that stays free for the owner")

    def test_a_goal_without_a_reserve_changes_nothing(self):
        self.keep(0.0)
        self.full("week-full", 98.0)
        self.run_until(at(60))
        self.assertEqual(self.row()["status"], "open")
        self.week = 99.0
        self.run_until(at(100))
        self.assertEqual(self.row()["end_reason"], "week full")

    def test_a_reserve_in_sessions_follows_the_ratio(self):
        self.keep(1, "sessions")
        with mock.patch.object(ka, "_fillup_ratio", return_value=0.1234):
            self.full("week-full", 87.7)
            self.run_until(at(60))
        self.assertEqual(self.row()["end_reason"], "week full up to the 12.3% that stays free for the owner")

    def again(self, week_reset, tick=False):
        """An extra-reset sprint that waited at 90%; the owner's extra reset then makes the week's reset `week_reset`."""
        self.full("extra-reset", 90.0)
        self.run_until(at(60))
        self.assertEqual((self.row()["status"], self.notices()), ("waiting_extra_reset", self.FULL))
        self.assertIn("the week is full up to the 10% that stays free for the owner, waiting for the owner's extra reset",
                      self.typed[0][2])
        self.week, self.week_reset = 0.0, week_reset
        self.run_until(at(80))
        self.assertEqual((self.row()["status"], bool(self.row()["extra_reset_at"])), ("open", True))
        self.write(self.sid, "assistant", self.now)
        self.week = 90.0
        self.run_until(at(120))

    def test_extra_reset_before_the_goal_the_new_week_keeps_the_reserve_too(self):
        self.keep()
        self.again(T0 + 7 * D)
        self.assertEqual(self.row()["end_reason"],
                         "week full after the extra reset, up to the 10% that stays free for the owner")

    def test_extra_reset_after_the_goal_ends_the_reserve_with_its_week(self):
        self.keep(goal_at=T0 - H)
        self.again(at(61) + 7 * D)
        self.assertEqual(self.row()["status"], "open")
        self.write(self.sid, "assistant", self.now)
        self.week = 99.0
        self.run_until(at(160))
        self.assertEqual(self.row()["end_reason"], "week full after the extra reset")

    def test_extra_reset_after_the_goal_that_leaves_the_reset_time_keeps_the_reserve(self):
        self.keep(goal_at=T0 - H)
        self.again(WEEK)
        self.assertIn("up to the 10%", self.row()["end_reason"])

    def test_the_notice_says_what_happens_to_the_reserve(self):
        plain, kept = ka.sprint_full_notice(99.0, WEEK)[1], ka.sprint_full_notice(90.0, WEEK, 10.0)[1]
        self.assertNotIn("keep", plain)
        self.assertIn("because you keep 10% free for yourself; what you haven't used of that is gone once you use the "
                      "extra reset", kept)

    def test_without_any_reset_time_the_reserve_still_holds(self):
        self.keep()
        row = {"weekly_reset_at": None}
        self.assertEqual(ka.sprint_aim(row, None, T0).top, 90.0)
        self.assertEqual(ka.sprint_aim(row, sprint.Reading(T0, 1.0, None, 5.0, None), T0).top, 90.0)

    def test_the_page(self):
        self.open("week-full")
        self.assertIn("ends when your week is 99% full, or at", qv.sprint_view(T0)["end"])
        self.keep()
        self.assertIn("ends when your week is 90% full (10% stays free for you), or at", qv.sprint_view(T0)["end"])
        conn = store.connect()
        self.addCleanup(conn.close)
        conn.execute("UPDATE sprints SET mode='extra_reset'")
        conn.commit()
        self.assertTrue(qv.sprint_view(T0)["end"].startswith(
            "waits for your extra reset when your week is 90% full (10% stays free for you); ends after your extra reset"))

    def test_the_cli_s_status_line(self):
        self.open("week-full")
        now = datetime.now(UTC)                     # the CLI's own clock
        self.now, self.week_reset = now, wg.reset_time(now + 5 * D)
        self.keep(goal_at=now + 2 * D, cycle_reset=self.week_reset)
        conn = store.connect()
        self.addCleanup(conn.close)
        with mock.patch.object(ka, "usage_cache_checked", self.usage):
            self.assertIn("of 90% (10% stays free for the owner)", "\n".join(tasks.sprint_status_lines(conn)))

    def start(self):
        conn = store.connect()
        try:
            r = actions.perform(conn, "request.add", {"kind": "sprint_start", "target": "alpha"}, actor="owner", via="cli")
            run_now.run(str(r["id"]), now=T0)
            row = store.get_request(conn, r["id"])
            return row["status"], json.loads(row["result"])["reason"]
        finally:
            conn.close()

    def test_a_start_at_the_reserve_is_refused_with_the_reason(self):
        self.keep()
        self.week = 91.0
        self.assertEqual(self.start(), ("refused", "the week is already at 91% (the target is 90%, because 10% stays free "
                                                   "for you until the weekly reset): there is nothing to fill"))
        self.week = 80.0
        self.assertIn("until the week is 90% full (10% stays free for you)", self.start()[1])


class InStageDates(unittest.TestCase):
    """stage_eta: the running week's capacity goes to the goal and its top, then on to the reset; later weeks as ever."""
    COST = 12.0

    def gate(self, w=60.0, reserve=0.0, goal_at=GOAL, aim=True, user=0.0, **kw):
        g = goal(at=goal_at, reserve=reserve)
        fc = (lambda a, b: max((b - a) / (7 * D), 0.0) * user) if user is not None else None
        return se.Gate(w, RESET, 0.12, 88.0, fc, schedule.Config.every_day(),
                       aim=wg.resolve(g, RESET, NOW, 0.12, 99.0) if aim else None, **kw)

    def week(self, g, now=NOW):
        """-> (the weekly % AFClaude adds up to the goal, after it)."""
        slots = [s for s in se.capacity_slots(g, now, RESET)]
        return tuple(round(sum(s.sessions for s in slots if lo <= s.at < hi) * self.COST, 1)
                     for lo, hi in ((now, GOAL), (GOAL, RESET)))

    def test_the_week_is_full_by_the_goal(self):
        self.assertEqual(self.week(self.gate()), (39.0, 0.0))            # 60 -> 99 by Sun 24:00
        before, after = self.week(self.gate(aim=False))
        self.assertGreater(after, 0.0)                                   # without it the last stretch is on Thursday
        slots = se.capacity_slots(self.gate(), NOW, RESET)
        self.assertTrue(all(GOAL - 10 * H <= s.at < GOAL for s in slots if s.kind == "last_stretch"))

    def test_the_reserve_stays_free_before_and_after_the_goal(self):
        self.assertEqual(self.week(self.gate(reserve=10.0)), (30.0, 0.0))
        self.assertEqual(self.week(self.gate(w=92.0, reserve=10.0)), (0.0, 0.0))          # case 4
        late = self.gate(w=70.0, reserve=10.0, goal_at=NOW - H)                           # the goal was missed
        self.assertEqual(late.aim.phase, "after")
        self.assertEqual(sum(self.week(late)), 20.0)

    def test_a_goal_that_is_missed_goes_on_to_the_reset(self):
        g = self.gate(w=10.0)
        before, after = self.week(g)
        self.assertLess(10.0 + before, 99.0)
        self.assertGreater(after, 0.0)
        self.assertLessEqual(round(before + after, 1), 89.0)
        starts = [s.at for s in se.capacity_slots(g, NOW, RESET)]
        self.assertEqual(starts, sorted(set(starts)))                    # no start counted on both ways

    def test_own_use_before_the_goal_counts_against_the_week(self):
        before, _ = self.week(self.gate(user=35.0))                      # about 10% of it by the goal
        self.assertLess(before, 30.0)

    def test_the_straight_line(self):
        self.assertEqual(sum(self.week(self.gate(reserve=10.0, user=None))), 30.0)

    def test_later_weeks_as_ever(self):
        def later(g):
            return [s for s in se.capacity_slots(g, NOW, RESET + 14 * D) if s.at >= RESET]
        self.assertEqual(later(self.gate(reserve=30.0, user=20.0)), later(self.gate(aim=False, user=20.0)))

    def test_the_live_inputs(self):
        testenv.fresh_db(self)
        conn = store.connect()
        self.addCleanup(conn.close)
        usage = {"weekly": {"percent": 60.0, "resets_at": RESET}}
        with mock.patch.object(pacing, "ratio_info", lambda rows=None: (0.12, "test")):
            g = se.gate_inputs(usage, NOW)
            self.assertFalse(g.aim.active)
            self.assertNotIn("goal", g.sources)
            store.put_setting(conn, actions.WEEK_GOAL_KEY, wg.to_row(goal(reserve=10.0)), "test")
            conn.commit()
            g = se.gate_inputs(usage, NOW)
            self.assertEqual((g.aim.aim, g.aim.top), (GOAL, 90.0))
            self.assertEqual(g.sources["goal"], "this week is filled up to 90% by Sun 3.1. 24:00, 10% stays free until "
                                                "the weekly reset")
            self.assertEqual(se.gate_inputs(usage, GOAL + H).sources["goal"],
                             "this week is filled up to 90%, 10% stays free until the weekly reset")
            store.add_project(conn, "alpha", "x", "/x/alpha")
            store.add_sprint(conn, 1, "week_full", "owner", None, None, RESET.isoformat())
            conn.commit()
            a = se.gather(conn, usage, NOW)["assumptions"]
            self.assertIn("until the week is at 90%", a["sources"]["sprint"])


class InPrompts(unittest.TestCase):
    """The last-stretch prompts name the goal instead of the weekly reset (D-681); an older edit goes on (D-227)."""
    USAGE = {"weekly": {"percent": 80.0, "resets_at": RESET}, "session": {}}

    def setUp(self):
        testenv.fresh_db(self)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        for name, v in (("_fillup_ratio", lambda: 0.12), ("_fillup_rows", lambda: []), ("next_start_after", lambda *a: None)):
            p = mock.patch.object(ka, name, v)
            p.start()
            self.addCleanup(p.stop)

    def store(self, reserve=10.0):
        store.put_setting(self.conn, actions.WEEK_GOAL_KEY, wg.to_row(goal(reserve=reserve)), "test")
        self.conn.commit()

    def old_edit(self, name):
        """An owner's edit of `name` from before the finish variables."""
        body = prompts.default(name)
        for k, v in wg.finish_words(None, TZ).items():
            body = body.replace("{" + k + "}", v)
        actions.perform(self.conn, "prompt.set", {"name": name + ".md", "body": body + " MINE"}, actor="owner", via="cli")

    def test_the_time_in_words(self):
        self.assertEqual(wg.time_words(GOAL, TZ), "Sun 3.1. 24:00")
        self.assertEqual(wg.time_words(GOAL - 3 * H - 30 * MIN, TZ), "Sun 3.1. 20:30")
        self.assertEqual(wg.time_words(datetime(2026, 12, 31, 23, 0, tzinfo=UTC), TZ), "Thu 31.12. 24:00")

    def test_every_finish_variable_has_help_with_both_examples(self):
        plain, dated = wg.finish_words(None, TZ), wg.finish_words(GOAL, TZ)
        self.assertEqual(set(prompts.SYSTEM_HELP), set(plain))
        for k, text in prompts.SYSTEM_HELP.items():
            self.assertIn(f'"{plain[k]}"', text)
            self.assertIn(f'"{dated[k]}"', text)

    def test_case_18_without_a_goal_the_texts_are_the_ones_from_before(self):
        self.assertTrue(ka.run_pace_text(SID, {}, RESET - 3 * H, self.USAGE).startswith(
            "Last stretch (D-368, D-389): fill the week to 99% just before the weekly reset; the night session stop"))
        self.assertIn("Not at 99% over ~15 min before the reset; stop only", ka.run_pace_text(SID, {}, RESET - 3 * H, self.USAGE))
        m = ka.session_message("last_mile", reason="r", progress="P")
        self.assertTrue(m.startswith("[keep-alive] Last mile: r. The weekly usage limit resets soon and the remaining quota "
                                     "would expire unused, so the keep-alive watcher sent this continue: fill the week to 99% "
                                     "weekly usage, paced to reach it just before the reset (D-389)"))

    def test_before_the_goal_they_name_it_and_after_it_the_reset(self):
        self.store()
        t = ka.run_pace_text(SID, {}, GOAL - 3 * H, self.USAGE)
        self.assertIn("fill the week to 90% just before the date set for a full week (Sun 3.1. 24:00);", t)
        self.assertIn("min before that date;", t)
        self.assertNotIn("weekly reset", t)                 # said once: not in the pace too
        self.assertIn("just before the weekly reset;", ka.run_pace_text(SID, {}, RESET - 3 * H, self.USAGE))
        m = ka.session_message("last_mile", reason="r", progress="P", last_stretch_target_pct="90", **wg.finish_words(GOAL, TZ))
        self.assertIn("The owner wants this week's usage full by Sun 3.1. 24:00, before the weekly reset, and that is soon, so "
                      "the keep-alive", m)
        self.assertIn("just before that date (D-389)", m)

    def test_an_older_edit_goes_on_and_the_pace_names_the_date(self):
        for name in ("last_mile", "run_last_stretch"):
            self.old_edit(name)
        self.assertEqual({r["name"]: r["fits"] for r in prompts.override_status(self.conn)},
                         {"last_mile": True, "run_last_stretch": True})
        r = actions.perform(self.conn, "prompt.defaults_sync", {}, actor="runner:deploy", via="runner")
        self.assertEqual(r["unfit_overrides"], [])
        self.assertIn("MINE", ka.session_message("last_mile", reason="r", progress="P"))
        self.store()
        t = ka.run_pace_text(SID, {}, GOAL - 3 * H, self.USAGE)
        self.assertIn("MINE", t)
        self.assertIn("The date set for a full week (00:00 CET) counts here, not the weekly reset.", t)
        with self.assertRaisesRegex(ValueError, r"missing \['reason'\]"):        # the others stay required
            actions.perform(self.conn, "prompt.set", {"name": "last_mile.md", "body": "[keep-alive] {progress} {last_stretch_target_pct}"},
                            actor="owner", via="cli")

    def test_the_preview_fills_them(self):
        v = prompts.preview_system(None, {"reason": "r", "progress": "P"}, set(prompts.PROMPTS["last_mile"].system))
        self.assertIn("before the reset (D-389)", prompts.render("last_mile", **v))

    def test_no_usage_review_starts_on_the_reserve(self):
        now = NOW
        usage = {"fetched_at": now, "weekly": {"percent": 85.0, "resets_at": RESET}, "session": {"percent": 0.0, "resets_at": None}}
        with mock.patch.object(ka, "fresh_usage", return_value=usage):
            self.assertIsNone(usage_review.quota_check(now, "one-off"))
            self.store()
            q = usage_review.quota_check(now, "one-off")
        self.assertGreaterEqual(q["until"], RESET)
        self.assertIn("beside the 10% kept for the owner", q["why"])
        testenv.set_setting("last_stretch_target_pct", 90)      # a target below what the reserve leaves: it is kept all the same
        self.addCleanup(testenv.clear_settings)
        usage["weekly"]["percent"] = 87.0
        self.store(5.0)
        with mock.patch.object(ka, "fresh_usage", return_value=usage):
            self.assertIn("beside the 5% kept", usage_review.quota_check(now, "one-off")["why"])


if __name__ == "__main__":
    unittest.main()
