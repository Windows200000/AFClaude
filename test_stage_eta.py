#!/usr/bin/env python3
"""Offline tests for stage_eta.py (D-213): a fixed schedule (every night 23:00 x 2, Berlin), a flat
forecast of the user's use, temp DB and files (testenv)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import export_quickview as qv  # noqa: E402
import pacing  # noqa: E402
import schedule  # noqa: E402
import stage_eta as se  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 10, 9, 10, 0, tzinfo=UTC)          # Fri 12:00 Berlin
RESET = datetime(2026, 10, 15, 17, 0, tzinfo=UTC)       # Thu 19:00 Berlin
SCHED = schedule.Config.every_day()
RATIO = 0.15                                            # one session window = 15 weekly %
THR = 85.0                                              # one session window left


def flat(user_week_pct):
    """The user's forecast: user_week_pct weekly % spread evenly over the week."""
    rate = user_week_pct / 168.0
    return lambda a, b: max((b - a).total_seconds() / 3600, 0.0) * rate


def gate(user_week=40.0, w=10.0, reset=RESET, forecast=True, **kw):
    return se.Gate(w, reset, RATIO, THR, flat(user_week) if forecast else None, SCHED, **kw)


def stages(*est):
    return [se.Stage(i + 1, f"stage {i + 1}", "P", "pending", e) for i, e in enumerate(est)]


class Formula(unittest.TestCase):
    def test_typical_week_matches_the_owners_formula(self):
        # (100 - 40) / 15 = 4 session windows a week: 3 nights pass the gate (week ends <= 85%),
        # the last stretch fills the last one
        r = se.predict(stages(1.0), gate(40.0), NOW)
        a = r["assumptions"]
        self.assertEqual(r["status"], "ok")
        self.assertAlmostEqual(a["formula_sessions_per_week"], 4.0, places=2)
        self.assertAlmostEqual(a["gate_sessions_per_week"], 4.0, places=2)
        self.assertAlmostEqual(a["sessions_per_day"], 4.0 / 7, places=3)
        self.assertAlmostEqual(a["user_forecast_week"], 40.0, places=1)

    def test_slots_are_session_window_starts_or_the_last_stretch(self):
        slots = se.capacity_slots(gate(40.0), NOW, RESET + timedelta(days=7))
        night_starts = {s for s, _ in schedule.session_slots(NOW, RESET + timedelta(days=7), SCHED)}
        for s in slots:
            self.assertLessEqual(s.sessions, 1.0 + 1e-9)
            if s.kind == "night":
                self.assertIn(s.at, night_starts)       # D-202: only at session-window starts
            else:
                self.assertEqual(s.kind, "last_stretch")
        week2 = [s for s in slots if s.at >= RESET]
        self.assertEqual([s.kind for s in week2], ["night"] * 3 + ["last_stretch"])
        # the stretch is right before the reset (D-020: at most 2 session windows)
        self.assertGreaterEqual(week2[-1].at, RESET + timedelta(days=7) - timedelta(hours=10))

    def test_night_gate_keeps_the_predicted_end_below_the_threshold(self):
        slots = [s for s in se.capacity_slots(gate(40.0), NOW, RESET + timedelta(days=7))
                 if s.at >= RESET and s.kind == "night"]
        fc, used = flat(40.0), 0.0
        for s in slots:
            used += s.sessions * RATIO * 100
            self.assertLessEqual(used + fc(RESET, RESET + timedelta(days=7)), THR + 1e-6)

    def test_straight_line_without_a_forecast(self):
        r = se.predict(stages(1.0, 1.0), gate(forecast=False), NOW)
        self.assertEqual(r["status"], "ok")
        self.assertIsNone(r["assumptions"]["user_forecast_week"])
        self.assertGreater(r["assumptions"]["gate_sessions_per_week"], 0)
        self.assertIsNotNone(r["stages"][1]["eta_days"])


class DesignChats(unittest.TestCase):
    """D-266/D-264: the design chats are AFClaude work (capacity, stage cost) and still in the gate."""

    def test_design_chats_are_capacity_and_in_the_gate(self):
        # other 10 + design 30 = the same 40 %/week the gate saw before: the same night slots,
        # plus 30 / 15 = 2 session windows of design chats a week; the formula uses the other use
        r = se.predict(stages(1.0), gate(10.0, design_week=30.0), NOW)
        a = r["assumptions"]
        before = se.predict(stages(1.0), gate(40.0), NOW)["assumptions"]
        self.assertAlmostEqual(a["night_sessions_per_week"], before["gate_sessions_per_week"], places=2)
        self.assertAlmostEqual(a["design_sessions_per_week"], 2.0, places=2)
        self.assertAlmostEqual(a["gate_sessions_per_week"], 6.0, places=2)
        self.assertAlmostEqual(a["formula_sessions_per_week"], 6.0, places=2)     # (100 - 10) / 15
        self.assertAlmostEqual(a["user_forecast_week"], 10.0, places=1)
        self.assertEqual(a["design_forecast_week"], 30.0)
        self.assertIn("design chats", se.assumptions_text(r))
        slots = se.capacity_slots(gate(10.0, design_week=30.0), NOW, NOW + timedelta(days=3, hours=1))
        self.assertEqual([s.at for s in slots], sorted(s.at for s in slots))
        des = [s for s in slots if s.kind == "design"]
        self.assertEqual([s.at for s in des], [NOW + timedelta(days=k) for k in (1, 2, 3)])
        self.assertAlmostEqual(des[0].sessions, 2.0 / 7, places=6)
        same = se.predict(stages(1.0), gate(10.0, design_week=30.0, design_forecast=flat(30.0)), NOW)
        self.assertEqual(same["assumptions"], a)                  # pacing's design forecast, when given, is the gate's
        slow = se.predict(stages(2.0, 2.0), gate(40.0), NOW)["stages"][-1]["eta_days"]
        fast = se.predict(stages(2.0, 2.0), gate(10.0, design_week=30.0), NOW)["stages"][-1]["eta_days"]
        self.assertLess(fast, slow)

    def test_design_slots_follow_the_forecast_over_time(self):
        """D-693: where the gate's design rate changes (an abnormal period ends), the capacity changes with it."""
        end = NOW + timedelta(days=2)
        dfc = lambda a, b: (30.0 * max((min(b, end) - a) / se.WEEK, 0.0) + 15.0 * max((b - max(a, end)) / se.WEEK, 0.0))
        g = gate(10.0, design_week=30.0, design_forecast=dfc)
        des = [s.sessions for s in se.capacity_slots(g, NOW, NOW + timedelta(days=4, hours=1)) if s.kind == "design"]
        for got, want in zip(des, [30.0, 30.0, 15.0, 15.0]):
            self.assertAlmostEqual(got, want / 7 / 15.0, places=6)
        self.assertEqual(len(des), 4)

    def test_stage_cost_counts_design_chats(self):
        h = lambda x: NOW + timedelta(hours=x)   # noqa: E731
        done = [(h(0), h(10)), (h(20), h(30)), (h(40), h(50)), (h(60), h(60) + timedelta(minutes=20))]
        runs = [(h(1), h(3), 0.8)]
        design = [(h(21), h(21.25), 0.25), (h(22), h(22.25), 0.25), (h(41), h(41.25), 0.1),
                  (h(60.1), h(60.35), 0.5)]        # the last: a stage closed within MIN_WINDOW, no measurement
        self.assertEqual(se.history_default(done, runs + design), (0.5, 3))      # median of 0.8, 0.5, 0.1
        self.assertEqual(se.history_default(done, runs), (None, 1))


class Cumulative(unittest.TestCase):
    def test_order_and_cumulative_sums(self):
        r = se.predict(stages(1.0, 2.0, 0.5, 3.0), gate(40.0), NOW)
        st = r["stages"]
        self.assertEqual([s["id"] for s in st], [1, 2, 3, 4])                 # the given (execution) order
        self.assertEqual([s["cum_sessions"] for s in st], [1.0, 3.0, 3.5, 6.5])
        days = [s["eta_days"] for s in st]
        self.assertEqual(days, sorted(days))
        self.assertLess(days[0], days[-1])
        self.assertTrue(all(s["eta"].startswith("~") or s["eta"] == "<1 d" for s in st))

    def test_more_capacity_means_earlier(self):
        slow = se.predict(stages(2.0, 2.0), gate(70.0), NOW)["stages"][-1]["eta_days"]
        fast = se.predict(stages(2.0, 2.0), gate(10.0), NOW)["stages"][-1]["eta_days"]
        self.assertLess(fast, slow)

    def test_a_zero_estimate_is_done_with_the_previous_stage(self):
        st = se.predict(stages(0.0, 1.0, 0.0), gate(40.0), NOW)["stages"]
        self.assertEqual(st[0]["eta_days"], 0.0)
        self.assertEqual(st[1]["done_at"], st[2]["done_at"])

    def test_not_this_week(self):
        # the week is nearly used up: the first stage only gets capacity after the reset
        r = se.predict(stages(1.0), gate(40.0, w=99.0), NOW)
        s = r["stages"][0]
        self.assertFalse(s["this_week"])
        self.assertGreater(se._ts(s["done_at"]), RESET)
        self.assertEqual(r["assumptions"]["this_week_sessions"], 0.0)
        early = se.predict(stages(0.5), gate(40.0, w=10.0), NOW)["stages"][0]
        self.assertTrue(early["this_week"])

    def test_beyond_the_horizon_is_unknown(self):
        r = se.predict(stages(50.0), gate(40.0), NOW, max_weeks=2)
        self.assertEqual(r["stages"][0]["eta"], "?")
        self.assertIsNone(r["stages"][0]["done_at"])

    def test_labels(self):
        self.assertEqual(se.eta_label(None), "?")
        self.assertEqual(se.eta_label(0.4), "<1 d")
        self.assertEqual(se.eta_label(2.6), "~3 d")


class Capacity(unittest.TestCase):
    def test_zero_capacity_is_unknown(self):
        r = se.predict(stages(1.0, 1.0), gate(100.0), NOW)     # the user's forecast fills the week
        self.assertEqual(r["status"], "unknown")
        self.assertIn("no AFClaude capacity", r["reason"])
        self.assertEqual([s["eta"] for s in r["stages"]], ["?", "?"])

    def test_negative_capacity_is_unknown(self):
        r = se.predict(stages(1.0), gate(150.0), NOW)          # more than the whole week
        self.assertEqual(r["status"], "unknown")
        self.assertEqual(r["assumptions"]["formula_sessions_per_week"], 0.0)
        self.assertEqual(r["stages"][0]["eta"], "?")

    def test_unknown_usage(self):
        for g in (gate(w=None), gate(reset=None), gate(reset=NOW - timedelta(hours=1))):
            r = se.predict(stages(1.0), g, NOW)
            self.assertEqual(r["status"], "unknown")
            self.assertEqual(r["stages"][0]["eta"], "?")
            self.assertIn("unknown", se.assumptions_text(r))

    def test_no_window_on_any_day(self):
        g = se.Gate(10.0, RESET, RATIO, THR, flat(40.0), schedule.Config({d: None for d in schedule.DAYS}))
        r = se.predict(stages(1.0), g, NOW)
        # no night windows: only the last stretch (D-020: at most 2 session windows a week)
        self.assertLessEqual(r["assumptions"]["gate_sessions_per_week"], 2.0 + 1e-9)


class Estimates(unittest.TestCase):
    def test_estimate_then_history_then_fallback(self):
        st = [se.Stage(1, "a", estimated=2.5), se.Stage(2, "b"), se.Stage(3, "c")]
        self.assertEqual([(x, s) for _, x, s in se.sessions_for(st, 1.7)],
                         [(2.5, "estimate"), (1.7, "history"), (1.7, "history")])
        self.assertEqual([(x, s) for _, x, s in se.sessions_for(st, None)],
                         [(2.5, "estimate"), (se.FALLBACK_SESSIONS, "fallback"), (se.FALLBACK_SESSIONS, "fallback")])
        r = se.predict(st, gate(), NOW, None)
        self.assertEqual(r["assumptions"]["estimate_sources"], {"estimate": 1, "history": 0, "fallback": 2})

    def test_history_default(self):
        h = lambda x: NOW + timedelta(hours=x)   # noqa: E731
        done = [(h(0), h(10)), (h(20), h(30)), (h(40), h(50)), (h(60), h(60))]   # the last: done instantly
        runs = [(h(1), h(3), 0.8), (h(21), h(23), 0.6), (h(25), h(27), 0.6), (h(41), h(43), 0.5),
                (h(59), h(61), 0.9)]            # the last overlaps only the instant one: no measurement
        self.assertEqual(se.history_default(done, runs), (0.8, 3))      # median of 0.8, 1.2, 0.5
        self.assertEqual(se.history_default(done[:2], runs), (None, 2))  # < MIN_HISTORY
        self.assertEqual(se.history_default([], runs), (None, 0))

    def test_history_splits_a_run_over_overlapping_stages(self):
        h = lambda x: NOW + timedelta(hours=x)   # noqa: E731
        done = [(h(0), h(10)), (h(0), h(10)), (h(0), h(10))]
        self.assertEqual(se.history_default(done, [(h(1), h(2), 0.9)]), (0.3, 3))


class StageShare(unittest.TestCase):
    """stage_share() (D-264, 25.10. ETA review): the measured share of runs+design usage that
    overlaps a stage's active window."""

    def test_share_from_overlap(self):
        h = lambda x: NOW + timedelta(hours=x)   # noqa: E731
        windows = [(h(0), h(5))]
        runs = [(h(1), h(2), 1.0), (h(10), h(11), 1.0)]      # the second doesn't overlap any stage
        share, staged, total = se.stage_share(windows, runs, NOW, h(24))
        self.assertAlmostEqual(staged, 1.0)
        self.assertAlmostEqual(total, 2.0)
        self.assertAlmostEqual(share, 0.5)

    def test_only_the_part_inside_the_trailing_window_counts(self):
        h = lambda x: NOW + timedelta(hours=x)   # noqa: E731
        windows = [(h(-100), h(100))]
        runs = [(h(-10), h(10), 6.0)]            # half of this run is before window_start = NOW
        share, staged, total = se.stage_share(windows, runs, NOW, h(100))
        self.assertAlmostEqual(total, 3.0)
        self.assertAlmostEqual(staged, 3.0)
        self.assertAlmostEqual(share, 1.0)

    def test_too_little_measured_usage_is_none(self):
        h = lambda x: NOW + timedelta(hours=x)   # noqa: E731
        share, staged, total = se.stage_share([], [(h(0), h(1), 0.5)], NOW, h(24))
        self.assertIsNone(share)
        self.assertLess(total, se.MIN_SHARE_SESSIONS)

    def test_no_stage_window_is_zero_share(self):
        h = lambda x: NOW + timedelta(hours=x)   # noqa: E731
        runs = [(h(0), h(1), se.MIN_SHARE_SESSIONS)]
        share, staged, total = se.stage_share([], runs, NOW, h(24))
        self.assertEqual(share, 0.0)
        self.assertEqual(staged, 0.0)


class StageShareInPredict(unittest.TestCase):
    """predict(..., share=...): the owner's capacity = sessions/day x the measured stage share."""

    def test_share_scales_capacity_and_pushes_the_eta_out(self):
        full = se.predict(stages(2.0, 2.0), gate(40.0), NOW)                       # default share 1.0
        half = se.predict(stages(2.0, 2.0), gate(40.0), NOW, share=0.5, share_info="half, for the test")
        a_full, a_half = full["assumptions"], half["assumptions"]
        self.assertEqual(a_full["stage_share"], 1.0)
        self.assertEqual(a_half["stage_share"], 0.5)
        self.assertAlmostEqual(a_half["gate_sessions_per_week"], a_full["gate_sessions_per_week"] * 0.5, places=2)
        self.assertAlmostEqual(a_half["formula_sessions_per_week"], a_full["formula_sessions_per_week"] * 0.5, places=2)
        self.assertAlmostEqual(a_half["sessions_per_day"], a_full["sessions_per_day"] * 0.5, places=2)
        self.assertGreater(half["stages"][-1]["eta_days"], full["stages"][-1]["eta_days"])
        self.assertIn("stage share", se.assumptions_text(half))
        self.assertIn("half, for the test", se.assumptions_text(half))

    def test_default_share_matches_the_old_behaviour(self):
        # share defaults to 1.0: identical to predict() before stage_share existed, apart from the
        # two new assumptions keys
        r = se.predict(stages(1.0), gate(40.0), NOW)
        a = r["assumptions"]
        self.assertAlmostEqual(a["formula_sessions_per_week"], 4.0, places=2)
        self.assertEqual(a["stage_share"], 1.0)
        self.assertEqual(a["stage_share_info"], "")


class MeasuredCapacity(unittest.TestCase):
    """CAPACITY_FROM="measured": later weeks' capacity is what AFClaude really got, robustly averaged; the current
    week stays the gate's."""

    def test_robust_week_drops_the_extremes_of_the_last_eight(self):
        self.assertEqual(se.robust_week([50.0, 60.0, 70.0]), (None, 3))
        self.assertEqual(se.robust_week([10.0, 40.0, 50.0, 130.0]), (45.0, 4))
        self.assertEqual(se.robust_week([999.0] + [30.0] * 7 + [131.0]), (30.0, 8))    # 9 weeks: the first is too old

    def test_later_weeks_take_the_measured_week_and_this_week_the_gate(self):
        g = gate(68.0, measured_week=45.0, measured_weeks=8)
        slots = se.capacity_slots(g, NOW, RESET + 2 * se.WEEK)
        gated = se.capacity_slots(gate(68.0), NOW, RESET)
        self.assertEqual([s for s in slots if s.at < RESET], gated)
        later = [s for s in slots if RESET <= s.at < RESET + se.WEEK]
        self.assertEqual({s.kind for s in later}, {"measured"})
        r = se.predict(stages(1.0), g, NOW, share=0.5)
        a = r["assumptions"]
        self.assertEqual((a["capacity"], a["measured_week"], a["measured_weeks"]), ("measured", 45.0, 8))
        self.assertAlmostEqual(a["gate_sessions_per_week"], 45.0 / 15.0 * 0.5, places=1)
        self.assertEqual(a["formula_sessions_per_week"], a["gate_sessions_per_week"])
        self.assertIn("what AFClaude really got", se.assumptions_text(r))

    def test_a_user_forecast_week_does_not_move_the_later_weeks(self):
        eta = lambda user: se.predict(stages(20.0), gate(user, w=100.0, measured_week=45.0), NOW)["stages"][0]["done_at"]   # noqa: E731
        self.assertEqual(eta(10.0), eta(80.0))


class CapacityFrom(unittest.TestCase):
    """gather() takes the measured weeks only when CAPACITY_FROM says so (default: yes, D-691)."""

    def run_gather(self, weeks):
        testenv.fresh_db(self)
        conn = store.connect()
        self.addCleanup(conn.close)
        actions.perform(conn, "task.add", {"title": "one", "project": "Cap"}, actor="cli", via="cli")
        usage = {"weekly": {"percent": 10.0, "resets_at": RESET}}
        got = [(NOW - i * se.WEEK, 45.0) for i in range(weeks, 0, -1)]
        with mock.patch.object(pacing, "afclaude_weeks", return_value=got) as measure:
            r = se.gather(conn, usage, NOW)
        return r["assumptions"], se.assumptions_text(r), measure

    def test_the_forecast_can_still_be_chosen(self):
        with mock.patch.object(se, "CAPACITY_FROM", "forecast"):
            a, text, measure = self.run_gather(8)
        measure.assert_not_called()
        self.assertEqual((a["capacity"], a["measured_week"], a["measured_weeks"]), ("forecast", None, 0))
        self.assertIn("capacity from the usage FORECAST:", text)

    def test_measured_is_the_default(self):
        self.assertEqual(se.CAPACITY_FROM, "measured")
        a, text, _ = self.run_gather(8)
        self.assertEqual((a["capacity"], a["measured_week"], a["measured_weeks"]), ("measured", 45.0, 8))
        self.assertIn("capacity from the MEASURED weeks", text)
        self.assertNotIn("left out", text)
        a, text, _ = self.run_gather(3)
        self.assertEqual((a["capacity"], a["measured_week"], a["measured_weeks"]), ("forecast", None, 3))
        self.assertIn("FORECAST (only 3 measured weeks < 4)", text)

    def test_abnormal_weeks_are_left_out_and_older_ones_fill_in(self):
        period = [(NOW - 3 * se.WEEK + se.DAY, NOW, "promo")]
        with mock.patch.object(se, "abnormal_periods", return_value=period):
            a, text, _ = self.run_gather(10)
            self.assertEqual((a["capacity"], a["measured_weeks"]), ("measured", 8))
            self.assertIn("abnormal week(s) left out (promo)", text)
            a, text, _ = self.run_gather(5)
        self.assertEqual(a["capacity"], "forecast")

    def test_normal_weeks_drops_every_overlapping_week(self):
        weeks = [(NOW + i * se.WEEK, float(i)) for i in range(5)]      # week i: [NOW+(i-1)w, NOW+iw)
        period = [(NOW + se.WEEK + se.DAY, NOW + 2 * se.WEEK + se.DAY, "p")]
        self.assertEqual(se.normal_weeks(weeks, period), ([0.0, 1.0, 4.0], ["p"]))
        self.assertEqual(se.normal_weeks(weeks, [(NOW, NOW + se.WEEK, "p")])[0], [0.0, 2.0, 3.0, 4.0])

    def test_the_periods_setting(self):
        testenv.fresh_db(self)
        conn = store.connect()
        self.addCleanup(conn.close)
        self.assertEqual(se.abnormal_periods(conn), [])
        good = {"start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00+00:00", "reason": "x"}
        testenv.set_setting("usage_abnormal_periods", [good])
        self.assertEqual([r for _, _, r in se.abnormal_periods(conn)], ["x"])
        with self.assertRaises(ValueError):
            testenv.set_setting("usage_abnormal_periods", [{**good, "end": good["start"]}])
        with mock.patch.object(actions, "effective_setting", return_value=([], "invalid: broken")), \
                self.assertRaises(ValueError):
            se.abnormal_periods(conn)

    def test_an_unknown_value_is_an_error(self):
        with mock.patch.object(se, "CAPACITY_FROM", "guess"), self.assertRaises(ValueError):
            self.run_gather(8)


class AgreedDate(unittest.TestCase):
    def at(self, text):
        return store.agreed_span(text)

    def test_parsing(self):
        a, b = self.at("2026-12-24 18:00..2026-12-28 06:00")
        self.assertEqual((a.isoformat(), b.isoformat()), ("2026-12-24T18:00:00+01:00", "2026-12-28T06:00:00+01:00"))
        a, b = self.at("2026-12-24")
        self.assertEqual((a.hour, b.hour, b.minute), (0, 23, 59))
        self.assertIsNone(self.at(""))
        for bad in ("soon", "2026-12-28..2026-12-24", "2026-12-24..2026-12-25..2026-12-26"):
            with self.assertRaises(ValueError):
                self.at(bad)

    def test_labels(self):
        self.assertEqual(se.agreed_label(*self.at("2026-12-24 18:00..2026-12-28 06:00")), "24.\u201328.12.")
        self.assertEqual(se.agreed_label(*self.at("2026-12-28..2027-01-02")), "28.12.\u20132.1.")
        self.assertEqual(se.agreed_label(*self.at("2026-12-24")), "24.12.")

    def test_the_date_stands_and_later_stages_count_from_it(self):
        span = self.at("2026-10-20..2026-10-22")
        ss = [se.Stage(1, "before", "P", "pending", 1.0), se.Stage(2, "move", "P", "in_progress", 4.0, span),
              se.Stage(3, "after", "P", "pending", 1.0), se.Stage(4, "nothing left", "P", "pending", 0.0)]
        r = se.predict(ss, gate(), NOW)
        one, move, after, empty = r["stages"]
        self.assertEqual((move["eta"], move["source"], move["done_at"]), ("20.\u201322.10.", "agreed", se._iso(span[1])))
        self.assertLess(one["done_at"], move["done_at"])
        self.assertGreater(after["done_at"], move["done_at"])
        self.assertEqual(empty["done_at"], after["done_at"])
        self.assertEqual(r["assumptions"]["estimate_sources"]["agreed"], 1)
        self.assertEqual(se.group_eta(r, [1, 2])["eta"], "20.\u201322.10.")

    def test_a_passed_date_of_an_open_stage_says_overdue(self):
        r = se.predict([se.Stage(1, "late", "P", "in_progress", 1.0, self.at("2026-10-01"))], gate(), NOW)
        self.assertEqual((r["stages"][0]["eta"], r["stages"][0]["eta_days"]), ("1.10. overdue", 0.0))

    def test_set_and_cleared_through_the_task_action(self):
        testenv.fresh_db(self)
        conn = store.connect()
        self.addCleanup(conn.close)
        act = lambda n, **kw: actions.perform(conn, n, kw, actor="cli", via="cli")   # noqa: E731
        tid = act("task.add", title="Move", project="Agreed")["id"]
        t = act("task.edit", task_id=tid, agreed="2026-12-24 18:00..2026-12-28 06:00")
        self.assertEqual(t["agreed"], "2026-12-24T18:00+01:00/2026-12-28T06:00+01:00")
        self.assertEqual(se.open_stages(conn)[-1].agreed, self.at("2026-12-24 18:00..2026-12-28 06:00"))
        self.assertIsNone(act("task.edit", task_id=tid, agreed="")["agreed"])


class Grouping(unittest.TestCase):
    def test_group_is_its_last_open_stage(self):
        r = se.predict(stages(1.0, 2.0, 1.0), gate(40.0), NOW)
        g = se.group_eta(r, [1, 2])
        self.assertEqual(g["eta_days"], r["stages"][1]["eta_days"])
        self.assertEqual(g["sessions"], 3.0)
        self.assertIsNone(se.group_eta(r, [99]))                         # nothing open in it
        u = se.predict(stages(1.0), gate(w=None), NOW)
        self.assertEqual(se.group_eta(u, [1])["eta"], "?")


class Log(unittest.TestCase):
    def test_record_once_a_day_and_score(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "log.jsonl")
            r = se.predict(stages(1.0, 1.0), gate(40.0), NOW)
            self.assertTrue(se.record(r, path, NOW))
            self.assertFalse(se.record(r, path, NOW + timedelta(hours=3)))   # same day
            self.assertTrue(se.record(r, path, NOW + timedelta(days=1)))
            with open(path) as fh:
                rows = [json.loads(ln) for ln in fh]
            self.assertEqual(len(rows), 2)
            self.assertEqual([s["id"] for s in rows[0]["stages"]], [1, 2])
            p1 = se._ts(rows[0]["stages"][0]["done_at"])
            sc = se.score(rows, {1: p1 + timedelta(days=2)}, now=p1 + timedelta(days=60))
            self.assertEqual(sc["n"], 2)
            self.assertAlmostEqual(sc["bias_days"], 2.0, places=2)
            self.assertEqual(sc["overdue"], 2)          # stage 2 is still open after its predicted time
            self.assertEqual(se.score([], {})["n"], 0)


def tearDownModule():
    """The tests above start and add tasks in the process-wide test DB: close what is open, so a later
    module (test_keepalive's window-start passes) doesn't find projects with work and no path."""
    conn = store.connect(store.DB_PATH)
    try:
        ids = [r["id"] for r in conn.execute(
            "SELECT t.id FROM tasks t JOIN projects p ON p.id = t.project_id "
            f"WHERE t.status IN ({', '.join('?' for _ in store.OPEN_STATUSES)}) "
            "AND (p.name LIKE 'Share%' OR p.name LIKE 'ETA%' OR p.name = ?)",
            (*store.OPEN_STATUSES, qv.STAGES_PROJECT))]
        for tid in ids:
            actions.perform(conn, "task.cancel", {"task_id": tid, "reason": "test cleanup"}, actor="cli", via="cli")
    finally:
        conn.close()


class FinishingDoneStages(unittest.TestCase):
    """D-394: done_stages() (history default, --score) ends a stage at its last finishing event."""

    def test_the_wait_after_finishing_is_not_work(self):
        with tempfile.TemporaryDirectory() as d:
            conn = store.connect(os.path.join(d, "t.db"), create=True)
            try:
                a = store.add_task(conn, "one", project="/p")["id"]
                b = store.add_task(conn, "two", project="/p")["id"]
                for t in (a, b):
                    store.start_task(conn, t, "s")
                store.finishing_task(conn, a, "three nights")
                store.finish_task(conn, a, "ok")
                store.finish_task(conn, b, "ok")
                ev = {e["event"]: se._ts(e["ts"]) for e in store.task_events(conn, a)}
                conn.execute("UPDATE tasks SET done_at = '2999-01-01T00:00:00.000Z' WHERE id = ?", (a,))   # a long wait
                conn.commit()
                got = {i: (s, e) for i, s, e in se.done_stages(conn)}
                self.assertEqual(got[a], (ev["started"], ev["finishing"]))
                self.assertEqual(got[b][1], se._ts(store.get_task(conn, b)["done_at"]))   # no finishing: as before
            finally:
                conn.close()


class FinishingWindow(unittest.TestCase):
    """D-394: active_stage_windows() (own DB: GatherShare's setUp starts a stage in the shared one each test)."""

    def test_a_finishing_stage_window_ends_when_it_went_finishing(self):
        with tempfile.TemporaryDirectory() as d:        # its own DB: the shared one holds the other tests' stages
            conn = store.connect(os.path.join(d, "t.db"), create=True)
            try:
                t = store.add_task(conn, "Dashboard 1: one", project="/p")["id"]
                store.start_task(conn, t, "s")
                store.finishing_task(conn, t, "a long wait")
                ev = {e["event"]: se._ts(e["ts"]) for e in store.task_events(conn, t)}
                (a, b), = se.active_stage_windows(conn, ev["finishing"] + timedelta(days=9))
                self.assertEqual((a, b), (ev["started"], ev["finishing"]))   # not up to now: the wait is no work
            finally:
                conn.close()


class GatherShare(unittest.TestCase):
    """gather() reads the stage_share setting (D-264: a review-tuned figure, not an automatic
    trailing-window measurement -- see the docstring on gather() and StageShare below for why);
    active_stage_windows() feeds stage_share(), the separate --share measurement for the review."""

    def setUp(self):
        self.conn = store.connect(store.DB_PATH)
        p = f"Share{id(self)}"
        act = lambda n, **kw: actions.perform(self.conn, n, kw, actor="cli", via="cli")   # noqa: E731
        self.act = act
        self.t1 = act("task.add", title="Dashboard 1: one", project=p)["id"]
        act("task.start", task_id=self.t1)
        self.started = se._ts(next(e["ts"] for e in store.task_events(self.conn, self.t1)
                                   if e["event"] == "started"))

    def tearDown(self):
        self.conn.close()

    def test_active_stage_windows_includes_an_open_stage_up_to_now(self):
        now = self.started + timedelta(hours=5)
        windows = se.active_stage_windows(self.conn, now)
        self.assertEqual(len(windows), 1)
        a, b = windows[0]
        self.assertEqual(a, self.started)
        self.assertEqual(b, now)

    def test_gather_uses_the_stage_share_setting(self):
        with tempfile.TemporaryDirectory() as d:
            runs_path = os.path.join(d, "runs.jsonl")
            open(runs_path, "w").close()
            now = self.started + timedelta(hours=1)
            res = se.gather(self.conn, None, now, runs_path=runs_path)
            self.assertAlmostEqual(res["assumptions"]["stage_share"], 0.45, places=3)   # the code default
            self.assertIn("setting stage_share", res["assumptions"]["stage_share_info"])
            testenv.set_setting("stage_share", 20)
            self.addCleanup(testenv.set_setting, "stage_share", None)
            res2 = se.gather(self.conn, None, now, runs_path=runs_path)
            self.assertAlmostEqual(res2["assumptions"]["stage_share"], 0.20, places=3)

    def test_the_overlap_measurement_saturates_with_two_parallel_stages(self):
        # the reason gather() does NOT use stage_share() live (see its docstring): once a second
        # stage is also in progress, its open-ended window alone can cover virtually all recent
        # usage, whatever that usage actually was
        t2 = self.act("task.add", title="Dashboard 1: two", project="ShareOther")["id"]
        self.act("task.start", task_id=t2)
        now = self.started + timedelta(hours=1)
        runs = [(self.started, now, 3.0)]       # all of it overlaps stage 1's own window already
        share, staged, total = se.stage_share(se.active_stage_windows(self.conn, now), runs,
                                              self.started - timedelta(days=1), now)
        self.assertEqual((staged, total), (total, total))
        self.assertEqual(share, 1.0)


class SprintSpan(unittest.TestCase):
    """Sprint S5 (D-403, sprint plan §3.7): while a sprint is open, this week's capacity is every session window back to
    back up to its target; after the reset the nightly plan again."""

    def week(self, g):
        return [s for s in se.capacity_slots(g, NOW, RESET) if s.at < RESET]

    def test_back_to_back_windows_until_the_target(self):
        g = gate(0.0, w=10.0, sprint_target=99.0, session_pct=60.0, session_resets_at=NOW + timedelta(hours=2))
        slots = self.week(g)
        self.assertEqual({s.kind for s in slots}, {"sprint"})
        self.assertEqual([s.at for s in slots[:3]],
                         [NOW, NOW + timedelta(hours=2), NOW + timedelta(hours=2) + SCHED.session])
        self.assertAlmostEqual(slots[0].sessions, 0.4)                                  # the open window's rest
        self.assertAlmostEqual(sum(s.sessions for s in slots) * RATIO * 100.0, 89.0)    # 10 % -> 99 %
        self.assertLess(slots[-1].at, self.week(gate(0.0, w=10.0))[-1].at)              # sooner than the nights

    def test_a_full_week_has_none_and_the_next_week_is_the_nightly_plan(self):
        g = gate(0.0, w=99.0, sprint_target=99.0)
        self.assertEqual(self.week(g), [])
        later = se.capacity_slots(g, NOW, RESET + se.WEEK)
        self.assertEqual(later, se.capacity_slots(gate(0.0, w=99.0), NOW, RESET + se.WEEK)[-len(later):])
        self.assertNotIn("sprint", {s.kind for s in later})

    def test_gather_reads_the_open_sprint(self):
        testenv.fresh_db(self)
        conn = store.connect()
        self.addCleanup(conn.close)
        pid = store.add_project(conn, "Sprinter")["id"]
        seen = []
        with mock.patch.object(se, "predict", side_effect=lambda stages, g, *a, **kw: seen.append(g)), \
                mock.patch.object(se, "design_sessions", return_value=[]):
            se.gather(conn, None, NOW, runs_path=os.devnull)
            store.add_sprint(conn, pid, "week_full", "owner")
            conn.commit()
            se.gather(conn, None, NOW, runs_path=os.devnull)
        self.assertEqual([g.sprint_target for g in seen], [None, 99.0])
        self.assertIn("sprint", seen[1].sources)


class SprintProject(unittest.TestCase):
    """S5 review M1 (D-403, D-422): the sprint's windows serve only its own project's stages."""

    def stages(self):
        return [se.Stage(1, "other first", "Other", "pending", 2.0), se.Stage(2, "own", "Sprinter", "pending", 2.0),
                se.Stage(3, "own, nothing left", "Sprinter", "pending", 0.0)]

    def eta(self, **kw):
        g = gate(0.0, w=10.0, **kw)
        return {s["id"]: s for s in se.predict(self.stages(), g, NOW)["stages"]}

    def test_another_projects_stage_waits_for_the_normal_plan(self):
        normal = self.eta()
        sprint = self.eta(sprint_target=99.0, sprint_project="Sprinter")
        self.assertLess(sprint[2]["done_at"], sprint[1]["done_at"])           # behind it in order, served first
        self.assertLess(sprint[2]["done_at"], normal[2]["done_at"])
        self.assertGreaterEqual(sprint[1]["done_at"], normal[1]["done_at"])   # none of the sprint's windows
        self.assertEqual(sprint[3]["eta_days"], 0.0)
        self.assertEqual(sprint[2]["cum_sessions"], 4.0)

    def test_without_a_stage_of_its_project_the_sprint_shortens_nothing(self):
        normal = self.eta()
        sprint = self.eta(sprint_target=99.0, sprint_project="Nobody")
        for i in (1, 2):
            self.assertGreaterEqual(sprint[i]["done_at"], normal[i]["done_at"])

    def test_gather_names_the_project_and_drops_the_sprint_while_it_is_paused(self):
        testenv.fresh_db(self)
        conn = store.connect()
        self.addCleanup(conn.close)
        pid = store.add_project(conn, "Sprinter")["id"]
        store.add_sprint(conn, pid, "week_full", "owner")
        conn.commit()
        seen = []
        with mock.patch.object(se, "predict", side_effect=lambda stages, g, *a, **kw: seen.append(g)), \
                mock.patch.object(se, "design_sessions", return_value=[]):
            se.gather(conn, None, NOW, runs_path=os.devnull)
            store.put_project_pause(conn, pid, True, "test")
            conn.commit()
            se.gather(conn, None, NOW, runs_path=os.devnull)
        self.assertEqual([(g.sprint_target, g.sprint_project) for g in seen], [(99.0, "Sprinter"), (None, None)])


class StoreAndDashboard(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(store.DB_PATH)
        p = f"ETA{id(self)}"
        act = lambda n, **kw: actions.perform(self.conn, n, kw, actor="cli", via="cli")   # noqa: E731
        self.act, self.p = act, p
        self.t1 = act("task.add", title="Dashboard 1: one", project=p)["id"]
        self.t2 = act("task.add", title="Dashboard 1: two", project=p)["id"]
        self.t3 = act("task.add", title="Dashboard 2a: three", project=p)["id"]
        self.t4 = act("task.add", title="Other stage", project=p)["id"]
        self.q = act("task.ask", question="a question?", project=p)["id"]

    def tearDown(self):
        self.conn.close()

    def test_estimated_sessions_through_the_write_path(self):
        t = self.act("task.edit", task_id=self.t1, estimated_sessions=2.5)
        self.assertEqual(t["estimated_sessions"], 2.5)
        t = self.act("task.update", task_id=self.t1, fields={"estimated_sessions": 1})
        self.assertEqual(t["estimated_sessions"], 1.0)
        for bad in (-1, 101, "2", True):
            with self.assertRaises(ValueError):
                self.act("task.edit", task_id=self.t1, estimated_sessions=bad)
        t = self.act("task.edit", task_id=self.t1, estimated_sessions=None)
        self.assertIsNone(t["estimated_sessions"])
        ev = store.task_events(self.conn, self.t1)
        self.assertTrue(any("estimated_sessions" in str(e["detail"]) for e in ev))

    def test_open_stages_in_execution_order_without_questions(self):
        self.act("task.edit", task_id=self.t2, estimated_sessions=3)
        ids = [s.id for s in se.open_stages(self.conn) if s.project == self.p]
        self.assertEqual(ids, [self.t1, self.t2, self.t3, self.t4])
        self.assertNotIn(self.q, ids)
        self.assertEqual(next(s for s in se.open_stages(self.conn) if s.id == self.t2).estimated, 3.0)
        self.act("task.finish", task_id=self.t1)
        self.assertNotIn(self.t1, [s.id for s in se.open_stages(self.conn)])

    def test_finishing_counts_as_done_for_the_remaining_work(self):
        """D-394/D-395: a finishing stage is not open work for the estimate (no ETA of its own)."""
        with tempfile.TemporaryDirectory() as d:        # its own DB: a started stage in the shared one shifts other tests
            conn = store.connect(os.path.join(d, "t.db"), create=True)
            try:
                a = store.add_task(conn, "Dashboard 1: one", project="/p")["id"]
                b = store.add_task(conn, "Dashboard 2: two", project="/p")["id"]
                store.start_task(conn, a, "s")
                self.assertEqual([x.id for x in se.open_stages(conn)], [a, b])
                store.finishing_task(conn, a, "three nights")
                self.assertEqual([x.id for x in se.open_stages(conn)], [b])
                self.assertNotIn("finishing", se.OPEN)
            finally:
                conn.close()

    def test_dashboard_block(self):
        self.act("task.finish", task_id=self.t1)
        tasks = store.list_tasks(self.conn, project=self.p)
        open_ = [se.Stage(t["id"], t["title"]) for t in tasks if t["status"] in se.OPEN and t["kind"] == "task"]
        eta = se.predict(open_, gate(40.0), NOW)
        out = qv.build_stages(tasks, eta)
        ph1 = out["phases"][0]
        self.assertEqual(ph1["eta"], next(s["eta"] for s in eta["stages"] if s["id"] == self.t2))
        self.assertEqual(ph1["eta_sessions"], 1.0)                # only the open step counts
        self.assertNotIn("eta", ph1["steps"][0])                  # the done step has none
        self.assertIn("eta", ph1["steps"][1])
        self.assertIn("eta", out["phases"][1])
        other = next(s for s in out["others"] if s["id"] == self.t4)
        self.assertEqual(other["eta_days"], eta["stages"][-1]["eta_days"])
        self.assertNotIn("eta", qv.build_stages(tasks)["phases"][0])   # no ETA: the old shape
        summ = qv.eta_summary(eta)
        self.assertEqual(summ["status"], "ok")
        self.assertIn("session windows/day", summ["text"])

    def test_export_stages_never_fails(self):
        if store.get_project(self.conn, qv.STAGES_PROJECT) is None:
            self.act("project.add", name=qv.STAGES_PROJECT)
        self.act("task.add", title="Dashboard 9: x", project=qv.STAGES_PROJECT)
        out = qv.stages(None, NOW)                               # no usage: ETAs unknown, page still renders
        self.assertIsNone(out["error"])
        self.assertEqual(out["eta"]["status"], "unknown")
        self.assertTrue(all(s.get("eta") in (None, "?") for p in out["phases"] for s in p["steps"]))

    def test_page_shows_the_eta(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            html = fh.read()
        for needle in ("etaTip", "eta-c", "p.eta", "t.eta", "sessions/day", "stage_share", "to stages"):
            self.assertIn(needle, html)


class WorkEndSpans(unittest.TestCase):
    """D-310: the run spans end at the run's work end (the split agrees with pacing); the capacity's
    design part sees the runs end at their end, so the work after it stays measured."""

    def test_run_sessions_and_design_sessions_run_ends(self) -> None:
        from unittest import mock
        import pacing
        t0 = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)
        rows = [{"start": t0.isoformat(), "end": (t0 + timedelta(hours=1)).isoformat(),
                 "work_end": (t0 + timedelta(hours=2)).isoformat(), "work_ongoing": False, "session_delta": 50},
                {"start": (t0 + timedelta(hours=5)).isoformat(), "end": (t0 + timedelta(hours=6)).isoformat(),
                 "session_delta": 20}]
        with mock.patch("run_metrics.read_rows", return_value=rows):
            self.assertEqual(se.run_sessions("x"), [(t0, t0 + timedelta(hours=2), 0.5),
                                                    (t0 + timedelta(hours=5), t0 + timedelta(hours=6), 0.2)])
        seen = []
        with mock.patch.object(pacing, "tail_rows", return_value=[]), \
                mock.patch.object(pacing, "fire_times", return_value=[]), \
                mock.patch.object(pacing, "run_rows", return_value=rows), \
                mock.patch.object(pacing, "design_intervals", side_effect=lambda r, f, runs: seen.append(runs) or []):
            se.design_sessions(0.2)
            se.design_sessions(0.2, run_ends=True)
        self.assertEqual(seen[0][0]["work_end"], rows[0]["work_end"])
        self.assertNotIn("work_end", seen[1][0])
        self.assertNotIn("work_ongoing", seen[1][0])

    def test_a_stretch_two_sessions_runs_share_counts_once(self) -> None:
        from unittest import mock
        t0 = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)

        def r(start: float, end: float, first: float, last: float) -> dict[str, object]:
            traj = [[m, first + (last - first) * m / (60 * (end - start)), 1.0] for m in range(15, int(60 * (end - start)) + 1, 15)]
            return {"start": (t0 + timedelta(hours=start)).isoformat(), "end": (t0 + timedelta(hours=end)).isoformat(),
                    "session_start_pct": first, "session_end_pct": last, "session_delta": last - first, "trajectory": traj}
        a, inside, over = r(0, 3, 0, 60), r(1, 2, 20, 40), r(2, 4, 40, 80)      # the account's meter: 20 %/h
        with mock.patch("run_metrics.read_rows", return_value=[a, inside, over]):
            got = se.run_sessions("x")
        self.assertEqual(got, [(t0, t0 + timedelta(hours=3), 0.6), (t0 + timedelta(hours=3), t0 + timedelta(hours=4), 0.2)])
        inside["work_end"] = (t0 + timedelta(hours=3.5)).isoformat()             # its workers go on past a's end
        with mock.patch("run_metrics.read_rows", return_value=[a, inside]):
            self.assertEqual(se.run_sessions("x")[1:], [(t0 + timedelta(hours=3), t0 + timedelta(hours=3.5), 0.0)])


class UsageSplitTest(unittest.TestCase):
    """usage_split (D-221 measurement): run / design / other per weekly cycle."""

    def test_categories(self) -> None:
        t0 = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)
        wk = {"weekly": {"resets_at": "2026-10-15 17:00:00+00:00"}}

        def smp(h: int, d: float, own: float, oth: float) -> dict:
            t = t0 + timedelta(hours=h)
            return {"at": t.isoformat(), "since": (t - timedelta(minutes=15)).isoformat(), "usage": wk,
                    "weekly_pct_delta": d, "own_w_tokens": own, "other_w_tokens": oth}
        runs = [(t0 + timedelta(hours=1), t0 + timedelta(hours=2), 0.5)]
        rows = [smp(1, 3, 100, 0),      # in a run: run, whatever the tokens
                smp(5, 4, 300, 100),    # mixed outside a run: 3 design, 1 other
                smp(6, 2, 0, 0),        # no host activity: other device
                {"at": t0.isoformat(), "usage": wk}]   # no delta (old sample): skipped
        self.assertEqual(se.usage_split(rows, runs),
                         {"2026-10-15": {"run": 3.0, "design": 3.0, "other": 3.0}})

    def test_one_off_reset_counts_the_rise_from_0(self) -> None:
        """§3.5 (the reset of 21.10.): the meter drops 100 -> 8 with its reset time unchanged; the
        sampler has no delta for that reading, the split counts it as 8 (risen from 0), like
        pacing.cycle_totals."""
        t0 = datetime(2026, 10, 21, 22, tzinfo=timezone.utc)
        reset = "2026-10-22 16:59:59.500000+00:00"

        def smp(m: int, wp: float, d: "float | None") -> dict:
            t = t0 + timedelta(minutes=m)
            return {"at": t.isoformat(), "since": (t - timedelta(minutes=15)).isoformat(),
                    "usage": {"weekly": {"percent": wp, "resets_at": reset},
                              "session": {"percent": 50.0, "resets_at": "2026-10-22 01:00:00+00:00"}},
                    "weekly_pct_delta": d, "own_w_tokens": 0, "other_w_tokens": 0}
        rows = [smp(0, 98, 13), smp(15, 100, 2), smp(30, 8, None), smp(45, 14, 6)]
        self.assertEqual(se.usage_split(rows, []), {"2026-10-22": {"run": 0.0, "design": 0.0, "other": 29.0}})
        # a scheduled reset (the reset time moves) is not a one-off reset: no delta, nothing counted
        rows[2]["usage"]["weekly"]["resets_at"] = "2026-10-29 17:00:00+00:00"
        rows[3]["usage"]["weekly"]["resets_at"] = "2026-10-29 17:00:00+00:00"
        self.assertEqual(se.usage_split(rows, []), {"2026-10-22": {"run": 0.0, "design": 0.0, "other": 15.0},
                                                    "2026-10-29": {"run": 0.0, "design": 0.0, "other": 6.0}})


if __name__ == "__main__":
    unittest.main()
