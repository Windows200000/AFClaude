#!/usr/bin/env python3
"""Offline tests for pacing.py (temp files only, never the real data/)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import afclaude_config  # noqa: E402
import pacing as pm  # noqa: E402
import runner_state  # noqa: E402
import schedule  # noqa: E402
import week_goal  # noqa: E402

UTC = timezone.utc
WIN = schedule.Config.every_day()                 # the default: every night 23:00 x 2, Europe/Berlin


def Z(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


R = Z("2026-10-08T17:00:00Z")                     # Thu 08.10.2026 19:00 Berlin, a weekly reset
SUN = Z("2026-10-04T21:00:00Z")                   # Sun 23:00 Berlin, a window start


def flat_fc(rate=0.2):
    return lambda a, b: rate * (b - a).total_seconds() / 3600


def core(w, now, msu=600.0, ratio=0.125, known=True, P=None, s_pct=None, s_reset=None,
         lm="auto", fc=None, thr="auto"):
    return pm.decide_core(w, R, now, msu, P, s_pct, s_reset, known, ratio, lm, WIN, thr, fc)


def row(at, w=None, reset=R, own=None, other=None, ratio=None):
    r = {"at": at.isoformat(), "activity": {"own": own or {}, "other": other or {}}}
    if w is not None:
        r["usage"] = {"weekly": {"percent": w, "resets_at": reset.isoformat()}}
    if ratio is not None:
        r["limit_ratio"] = {"ratio": ratio}
    return r


class LastStretch(unittest.TestCase):
    """The last stretch = the final min(ceil(sessions_left), 2) session windows before the reset."""

    def test_hours(self):
        self.assertEqual(pm.last_mile_hours(95, 0.125), 5.0)     # 0.4 -> 1 window
        self.assertEqual(pm.last_mile_hours(90, 0.1), 5.0)       # 1.0 -> 1
        self.assertEqual(pm.last_mile_hours(88, 0.125), 5.0)     # 0.96 -> 1
        self.assertEqual(pm.last_mile_hours(85, 0.125), 10.0)    # 1.2 -> 2
        self.assertEqual(pm.last_mile_hours(80, 0.1), 10.0)      # 2.0 -> 2
        self.assertEqual(pm.last_mile_hours(50, 0.125), 10.0)    # 4 -> capped at 2
        self.assertEqual(pm.last_mile_hours(50, 0.1), 10.0)      # 5 -> capped at 2
        self.assertEqual(pm.last_mile_hours(100, 0.125), 0.0)
        self.assertEqual(pm.last_mile_hours(50, 0.125, 3), 3.0)   # numeric override
        self.assertEqual(pm.last_mile_hours(50, 0.125, 0), 0.0)   # off

    def test_boundary_in_the_decision(self):
        for w, ratio, hours in ((90, 0.125, 5), (80, 0.1, 10)):
            start = R - timedelta(hours=hours)
            d = core(w, start, ratio=ratio)
            self.assertEqual(d["mode"], "last_mile", d["reason"])
            self.assertTrue(d["go"], d["reason"])
            self.assertEqual(d["headroom"], pm.LAST_STRETCH_TARGET - w)    # D-368: up to the week target
            self.assertEqual(d["target"], pm.LAST_STRETCH_TARGET)
            self.assertEqual(d["session_cap"], 100.0)
            self.assertEqual(d["last_mile_start"], start)
            before = core(w, start - timedelta(minutes=1), ratio=ratio)
            self.assertNotEqual(before["mode"], "last_mile")

    def test_week_target(self):
        """D-368: the last stretch fills the week to the target T (default 99), not 100; at or
        above T it holds until the weekly reset; the budget line names T."""
        now = R - timedelta(hours=3)
        self.assertEqual(pm.LAST_STRETCH_TARGET, 99.0)
        d = core(95, now)
        self.assertEqual((d["go"], d["headroom"], d["target"]), (True, 4.0, 99.0))
        self.assertIn("up to 99%", pm.budget_text(d, 95))
        self.assertNotIn("100%", pm.budget_text(d, 95))
        d = pm.decide_core(95, R, now, 600.0, None, None, None, True, 0.125, "auto", WIN, "auto", None,
                           lm_target=97.0)
        self.assertEqual((d["go"], d["headroom"], d["target"]), (True, 2.0, 97.0))
        self.assertIn("up to 97%", pm.budget_text(d, 95))
        for w in (99, 99.5):
            d = core(w, now)
            self.assertEqual((d["mode"], d["go"], d["postpone"], d["headroom"]), ("last_mile", False, False, 0.0))
            self.assertEqual(d["recheck_at"], R)
            self.assertIn("week target reached", d["reason"])
        d = pm.decide_core(99, R, now, 600.0, None, None, None, True, 0.125, "auto", WIN, "auto", None,
                           lm_target=100.0)
        self.assertEqual((d["go"], d["headroom"]), (True, 1.0))
        # the quickview's next run: the week is filled, no run before the reset
        n = pm.next_run_core(99, R, now, 0.125, None, "auto", "auto", WIN, core(99, now))
        self.assertEqual(n["kind"], "after_reset")
        self.assertIn("week target 99% reached", n["reason"])

    def test_yield_and_holds(self):
        now = R - timedelta(hours=3)
        # D-259: the last stretch runs regardless of the owner's activity by default
        self.assertTrue(core(90, now, msu=20.0)["go"])
        self.assertTrue(core(90, now, known=False, msu=None)["go"])
        d = core(90, now, msu=20.0, P={"last_mile_yield": True})          # the setting turns the yield back on
        self.assertFalse(d["go"])
        self.assertEqual(d["recheck_at"], now + timedelta(minutes=40))
        d = core(30, R - timedelta(hours=30), msu=20.0)                  # the night gate still yields
        self.assertEqual((d["mode"], d["go"], d["postpone"]), ("night", False, True), d["reason"])
        self.assertTrue(core(90, now, s_pct=95, s_reset=now + timedelta(hours=1))["go"])   # cap 100
        d = core(90, now, s_pct=100, s_reset=now + timedelta(hours=1))
        self.assertTrue(d["postpone"])
        self.assertEqual(d["recheck_at"], now + timedelta(hours=1))
        d = core(100, now)
        self.assertFalse(d["go"])
        self.assertIn("exhausted", d["reason"])
        self.assertFalse(d["postpone"])
        self.assertTrue(core(None, now)["postpone"])

    def test_dst_reset(self):
        r = Z("2026-10-25T18:00:00Z")          # Sun 25.10. 19:00 CET, the day the clocks go back
        d = pm.decide_core(85, r, r - timedelta(hours=9), 600.0, None, None, None, True, 0.125, "auto", WIN)
        self.assertEqual(d["last_mile_start"], Z("2026-10-25T08:00:00Z"))   # 10 real hours
        self.assertEqual(d["mode"], "last_mile")


class Ratio(unittest.TestCase):
    def test_limit_ratio_median_and_fallback(self):
        rows = [row(R - timedelta(days=1), 10, ratio={"status": "ok", "median": 0.118, "n": 52})]
        self.assertEqual(pm.ratio_info(rows), (0.118, "limit_ratio median, n=52"))
        rows = [row(R - timedelta(days=1), 10, ratio={"status": "insufficient_data", "n": 3})]
        ratio, src = pm.ratio_info(rows)
        self.assertEqual(ratio, pm.DEFAULT_RATIO)
        self.assertIn("insufficient data", src)
        self.assertEqual(pm.ratio_info([])[0], pm.DEFAULT_RATIO)
        rows = [row(R - timedelta(days=1), 10, ratio={"status": "ok", "median": 7.0, "n": 52})]
        self.assertEqual(pm.ratio_info(rows)[0], pm.DEFAULT_RATIO)        # implausible


class Gate(unittest.TestCase):
    """The night gate (owner decision 04.10.2026): a FULL session window only if the week is then
    predicted to end <= the threshold (w + session cost + forecast user use until the reset);
    no margin; the threshold defaults to one session window left; the straight line without a
    forecast. ratio 0.125: a full session window = 12.5 weekly %, the dynamic threshold 87.5%."""
    FC = 0.2 * (R - SUN).total_seconds() / 3600                     # 92 h x 0.2 = 18.4

    def test_runs_only_if_predicted_end_le_threshold(self):
        d = core(50, SUN, fc=flat_fc())
        self.assertTrue(d["go"], d["reason"])
        self.assertAlmostEqual(d["forecast"], self.FC)              # no margin on the forecast
        self.assertAlmostEqual(d["predicted_end"], 50 + 12.5 + self.FC)
        self.assertEqual((d["threshold"], d["run_cost"], d["headroom"]), (87.5, 12.5, 12.5))
        self.assertAlmostEqual(d["target"], 62.5)
        self.assertIn("predicted end", d["reason"])
        edge = 87.5 - 12.5 - self.FC                                 # exactly at the threshold: runs
        self.assertTrue(core(edge, SUN, fc=flat_fc())["go"])
        d = core(edge + 0.5, SUN, fc=flat_fc())
        self.assertFalse(d["go"])
        self.assertFalse(d["postpone"])
        self.assertEqual(d["headroom"], 0.0)                         # no partial / short run
        self.assertIn("above the threshold", d["reason"])
        self.assertEqual(d["recheck_at"], schedule.next_session_start(SUN, WIN))   # D-202: Mon 04:00
        self.assertEqual(d["recheck_at"], SUN + timedelta(hours=5))
        self.assertIn("next check at the session-window start Mon 05.10. 04:00", d["reason"])

    def test_full_session_or_nothing(self):
        for w in range(0, 80, 3):
            d = core(w, SUN, fc=flat_fc())
            self.assertIn(d["headroom"], (0.0, 12.5), w)

    def test_rest_of_a_live_session_window(self):
        d = core(50, SUN, fc=flat_fc(), s_pct=40, s_reset=SUN + timedelta(hours=2))
        self.assertAlmostEqual(d["run_cost"], 0.125 * 60)
        self.assertAlmostEqual(d["predicted_end"], 50 + 7.5 + self.FC)
        self.assertAlmostEqual(d["headroom"], 7.5)
        # the run's own use does not flip the gate mid-session: w and the session rise together
        later = core(50 + 0.125 * 30, SUN + timedelta(hours=1), fc=lambda a, b: 0.0, s_pct=70,
                     s_reset=SUN + timedelta(hours=2))
        self.assertAlmostEqual(later["predicted_end"], 50 + 7.5)

    def test_heavy_forecast_no_run(self):
        d = core(40, SUN, fc=flat_fc(1.0))                            # the user is forecast to fill it
        self.assertFalse(d["go"])
        self.assertEqual(d["headroom"], 0.0)

    def test_dynamic_threshold_and_override(self):
        self.assertAlmostEqual(pm.dynamic_threshold(0.154), 84.6)
        self.assertAlmostEqual(pm.dynamic_threshold(0.2), 80.0)
        self.assertEqual(pm.dynamic_threshold(0.9), pm.THRESHOLD_RANGE[0])    # clamped
        self.assertEqual(pm.threshold_for(0.125, "auto")[0], 87.5)
        self.assertEqual(pm.threshold_for(0.125, 92), (92.0, "override"))
        self.assertEqual(core(60, SUN, fc=flat_fc(), ratio=0.1)["threshold"], 90.0)   # follows the ratio
        w = 57.0                                                     # 87.9 predicted
        self.assertFalse(core(w, SUN, fc=flat_fc())["go"])
        d = core(w, SUN, fc=flat_fc(), thr=95)
        self.assertTrue(d["go"])
        self.assertEqual((d["threshold"], d["threshold_source"]), (95.0, "override"))
        self.assertFalse(core(50, SUN, fc=flat_fc(), thr=80)["go"])  # 80.9 > 80

    def test_straight_line_fallback(self):
        d = core(10, SUN)                                            # no forecast
        end = Z("2026-10-05T07:00:00Z")                               # Mon 09:00, tonight's window end
        line = 87.5 * ((end - (R - pm.WEEK)) / pm.WEEK)
        self.assertTrue(d["go"], d["reason"])
        self.assertEqual(d["headroom"], 12.5)                         # a full session window
        self.assertIn("straight line", d["reason"])
        self.assertIn(f"{line:.1f}%", d["reason"])
        d = core(line - 12, SUN)                                      # the session would cross the line
        self.assertFalse(d["go"])
        self.assertFalse(d["postpone"])
        self.assertEqual(d["headroom"], 0.0)

    def test_recheck_per_session_window(self):
        w, t = 40.0, SUN
        d = core(w, t, fc=flat_fc())                                 # 40 + 12.5 + 18.4 = 70.9
        self.assertTrue(d["go"])
        w += d["headroom"]
        d = core(w, t + timedelta(hours=5), fc=flat_fc())            # 04:00: 52.5 + 12.5 + 17.4 = 82.4
        self.assertTrue(d["go"], d["reason"])
        w += d["headroom"]
        d = core(w, schedule.next_window_start(t + timedelta(hours=6), WIN), fc=flat_fc())   # Mon 23:00: 91.1
        self.assertFalse(d["go"], d["reason"])

    def test_simulated_week_ends_at_the_threshold(self):
        """Light user (0.1 %/h): full session windows while the predicted end allows, the week
        reaches the threshold (not more), the last stretch takes the rest."""
        w, t, runs, rate = 0.0, Z("2026-10-01T21:00:00Z"), [], 0.1
        while t < R:
            d = core(w, t, fc=flat_fc(rate))
            if d["mode"] == "last_mile":
                break
            if d["go"]:
                self.assertLessEqual(d["predicted_end"], 87.5 + 1e-9)
                runs.append(d["headroom"])
                w += d["headroom"]
            nxt = t + timedelta(hours=5)
            if not schedule.in_window(nxt, WIN):
                nxt = schedule.next_window_start(nxt, WIN)
            nxt = min(nxt, R)
            w += rate * (nxt - t).total_seconds() / 3600
            t = nxt
        self.assertTrue(all(x == 12.5 for x in runs), runs)          # only full runs
        self.assertGreaterEqual(len(runs), 5)
        self.assertLessEqual(w + rate * (R - t).total_seconds() / 3600, 87.5 + 1e-6)
        self.assertGreater(w, 87.5 - 12.5 - rate * (R - t).total_seconds() / 3600 - 1e-6)
        d = core(w, R - timedelta(hours=4), fc=flat_fc(rate))
        self.assertEqual(d["mode"], "last_mile")
        self.assertAlmostEqual(d["headroom"], pm.LAST_STRETCH_TARGET - w)

    def test_reset_inside_a_window(self):
        r = Z("2026-10-08T23:30:00Z")                                  # Fri 01:30 Berlin
        d = pm.decide_core(0, r, r - pm.WEEK + timedelta(minutes=30), 600.0, None, None, None, True, 0.125,
                           "auto", WIN, "auto", flat_fc(0.1))
        self.assertEqual(d["mode"], "night")
        self.assertTrue(d["go"])

    def test_dst_windows(self):
        self.assertEqual(schedule.current_window(Z("2026-10-26T02:00:00Z"), WIN).start, Z("2026-10-25T22:00:00Z"))
        self.assertTrue(schedule.in_window(Z("2027-03-28T21:30:00Z"), WIN))
        self.assertFalse(schedule.in_window(Z("2027-03-28T20:30:00Z"), WIN))
        # D-148: 10 h absolute, the DST-end night ends 08:00 CET (07:00Z)
        self.assertEqual(schedule.current_window(Z("2026-10-24T21:00:00Z"), WIN).end, Z("2026-10-25T07:00:00Z"))
        # the straight line uses that end
        d = pm.decide_core(10, Z("2026-10-29T17:00:00Z"), Z("2026-10-24T21:00:00Z"), 600.0, None, None,
                           None, True, 0.125, "auto", WIN)
        self.assertIn("window end Sun 25.10. 08:00", d["reason"])


class Postpone(unittest.TestCase):
    def test_user_active_postpones(self):
        d = core(30, SUN, msu=20.0, fc=flat_fc(0.1))
        self.assertFalse(d["go"])
        self.assertTrue(d["postpone"])
        self.assertEqual(d["recheck_at"], SUN + timedelta(minutes=40))
        self.assertIn("postponed", d["reason"])
        self.assertTrue(core(30, d["recheck_at"], msu=60.0, fc=flat_fc(0.1))["go"])

    def test_unknown_and_session_guard(self):
        d = core(30, SUN, msu=None, known=False, fc=flat_fc(0.1))
        self.assertTrue(d["postpone"])
        self.assertEqual(d["recheck_at"], SUN + pm.RETRY)
        sr = SUN + timedelta(hours=2)
        d = core(30, SUN, fc=flat_fc(0.1), s_pct=86, s_reset=sr)
        self.assertEqual(d["recheck_at"], sr)
        self.assertTrue(core(30, SUN, fc=flat_fc(0.1), s_pct=84, s_reset=sr)["go"])


class Activity(unittest.TestCase):
    NOW = SUN

    def rows(self, **at15):
        out = []
        for m in range(120, -1, -15):
            kw = at15 if m == 15 else {}
            out.append(row(self.NOW - timedelta(minutes=m), kw.get("w", 30), own=kw.get("own"),
                           other=kw.get("other")))
        return out

    def test_own_session_prompt_is_not_activity(self):
        rows = self.rows(own={"human_prompts": 3, "assistant_turns": 9})
        self.assertAlmostEqual(pm.minutes_since_user(self.NOW, rows), 120)

    def test_other_session_and_device(self):
        self.assertAlmostEqual(pm.minutes_since_user(self.NOW, self.rows(other={"human_prompts": 1})), 15)
        self.assertAlmostEqual(pm.minutes_since_user(self.NOW, self.rows(w=31)), 15)
        self.assertAlmostEqual(pm.minutes_since_user(self.NOW, self.rows(w=31, own={"assistant_turns": 5})), 120)

    def test_rise_after_a_one_off_reset(self):
        """§3.5: 100 -> 8 with the reset time unchanged is a rise of 8 (another device); a
        scheduled reset (the reset time moves) is not."""
        t = self.NOW
        self.assertTrue(pm.user_signal(row(t, 8), row(t - timedelta(minutes=15), 100)))
        self.assertFalse(pm.user_signal(row(t, 8, own={"assistant_turns": 3}), row(t - timedelta(minutes=15), 100)))
        self.assertFalse(pm.user_signal(row(t, 1, reset=R + timedelta(days=7)), row(t - timedelta(minutes=15), 100)))
        self.assertFalse(pm.user_signal(row(t, 99), row(t - timedelta(minutes=15), 100)))

    def test_unknown_and_malformed(self):
        self.assertIsNone(pm.minutes_since_user(self.NOW, []))
        self.assertIsNone(pm.minutes_since_user(self.NOW, self.rows()[:-3]))
        self.assertAlmostEqual(pm.minutes_since_user(self.NOW, self.rows(other={"human_prompts": "x"})), 15)

    def test_decide_end_to_end(self):
        u = {"weekly": {"percent": 15, "resets_at": R}, "session": {"percent": 10, "resets_at": None}}
        rows = self.rows(own={"human_prompts": 2, "assistant_turns": 4})
        d = pm.decide(u, self.NOW, params=(dict(pm.DEFAULTS), "t"), rows=rows, fires=[])
        self.assertTrue(d["go"], d["reason"])                       # straight line: no closed week yet
        self.assertIn("too little user data", d["reason"])
        d = pm.decide(u, self.NOW, params=(dict(pm.DEFAULTS), "t"), rows=self.rows(other={"human_prompts": 1}),
                      fires=[])
        self.assertFalse(d["go"])
        self.assertEqual(d["recheck_at"], self.NOW + timedelta(minutes=45))


class DesignGate(unittest.TestCase):
    """D-325 (refines D-308): the night gate and the last stretch add the owner's design chats from
    the cleaned measure, pro rata (forecast_gate); design chats already used are in the weekly %."""

    @staticmethod
    def rates():
        r = pm.Profile([0.1] * 168)                 # other use 0.1 %/h
        r.design_week = 84.0                        # a heavy design-chat amount (0.5 %/h)
        return r

    def test_core_adds_the_design_forecast(self):
        h = (R - SUN).total_seconds() / 3600
        d = pm.decide_core(30, R, SUN, 600.0, None, None, None, True, 0.125, "auto", WIN, "auto", flat_fc(0.1),
                           flat_fc(0.05))
        self.assertAlmostEqual(d["forecast_other"], 0.1 * h)
        self.assertAlmostEqual(d["forecast_design"], 0.05 * h)
        self.assertAlmostEqual(d["forecast"], 0.15 * h)
        self.assertAlmostEqual(d["predicted_end"], 30 + 12.5 + 0.15 * h)
        self.assertIn(f"{0.05 * h:.1f}% your design chats (D-325)", d["reason"])
        plain = pm.decide_core(30, R, SUN, 600.0, None, None, None, True, 0.125, "auto", WIN, "auto", flat_fc(0.1))
        self.assertIsNone(plain["forecast_design"])
        self.assertAlmostEqual(plain["predicted_end"], 30 + 12.5 + 0.1 * h)

    def test_forecast_design_is_pro_rata(self):
        r = self.rates()
        self.assertAlmostEqual(pm.forecast_design(r, SUN, SUN + pm.WEEK / 4), 21.0)
        self.assertEqual(pm.forecast_design(r, SUN, SUN), 0.0)
        self.assertEqual(pm.forecast_design(None, SUN, R), 0.0)
        self.assertAlmostEqual(pm.forecast_gate(r, SUN, R), pm.forecast_user(r, SUN, R) + 84.0 * ((R - SUN) / pm.WEEK))

    def test_decide_and_next_run_add_design_chats(self):
        rates = self.rates()
        u = {"weekly": {"percent": 30, "resets_at": R}, "session": {}}
        with mock.patch.object(pm, "profile", return_value=(rates, "t")), \
                mock.patch.object(pm, "ratio_info", return_value=(0.125, "t")), \
                mock.patch.object(pm.afclaude_config, "reserve_threshold_setting", return_value=("auto", "dynamic")), \
                mock.patch.object(pm.afclaude_config, "last_mile_setting", return_value="auto"), \
                mock.patch.object(pm.schedule, "load", return_value=WIN):
            d = pm.decide(u, SUN, params=(dict(pm.DEFAULTS), "t"), rows=[], fires=[], msu=600.0,
                          activity_known=True)
            self.assertAlmostEqual(d["forecast"], pm.forecast_gate(rates, SUN, R))
            self.assertAlmostEqual(d["forecast_design"], pm.forecast_design(rates, SUN, R))
            self.assertAlmostEqual(d["predicted_end"], 30 + 12.5 + pm.forecast_gate(rates, SUN, R))
            self.assertFalse(d["go"], d["reason"])         # the design chats leave no room tonight
            self.assertLessEqual(30 + 12.5 + pm.forecast_user(rates, SUN, R), d["threshold"])   # D-308 would run
            seen = []
            real = pm.next_run_core

            def spy(*a, **k):
                seen.append(a[4])
                return real(*a, **k)
            with mock.patch.object(pm, "next_run_core", side_effect=spy):
                pm.next_run(u, SUN, decision=d, rows=[], fires=[])
            self.assertAlmostEqual(seen[0](SUN, R), pm.forecast_gate(rates, SUN, R))

    def test_threshold_lines_show_the_design_forecast(self):
        ti = {"ratio": {"value": 0.15, "spread": None, "n": 3, "source": "t"},
              "full_session_cost": {"value": 15.0, "sd": None},
              "model_error": {"n": 0, "note": "none"}, "predicted_end_sd": None,
              "forecast": {"source": "t", "other_week": 16.8, "design_week": 30.5, "design_booked_week": 59.2,
                           "design_weeks": 4},
              "threshold": {"active": 85.0, "source": "dynamic", "dynamic_default": 85.0, "dynamic_default_sd": None},
              "now": {"predicted_end": 60.0, "threshold": 85.0, "slack": 25.0, "slack_in_sd": None,
                      "forecast_other": 5.0, "forecast_design": 9.0}}
        txt = "\n".join(pm.threshold_lines(ti))
        self.assertIn("other user use 16.8% + your design chats 30.5% (cleaned, D-325; booked 59.2%", txt)
        self.assertIn("until the reset: other user use 5% + your design chats 9%", txt)
        self.assertNotIn("not forecast", txt)

    def test_owner_design_cleans_nights_and_pre_d310_run_tails(self):
        day = Z("2026-10-06T10:00:00Z")                                  # Tue 12:00 Berlin
        self.assertEqual(pm.owner_design(day, day + timedelta(minutes=15), 2.0, []), 2.0)
        night = Z("2026-10-06T21:00:00Z")                                # Tue 23:00 Berlin
        self.assertEqual(pm.owner_design(night, night + timedelta(minutes=15), 2.0, []), 0.0)
        dawn = Z("2026-10-07T04:45:00Z")                                 # 06:45-07:00 Berlin: still night
        self.assertEqual(pm.owner_design(dawn, dawn + timedelta(minutes=15), 2.0, []), 0.0)
        self.assertEqual(pm.owner_design(dawn + timedelta(minutes=15), dawn + timedelta(minutes=30), 2.0, []), 2.0)
        end = day - timedelta(hours=1)
        old = {"start": (end - timedelta(hours=2)).isoformat(), "end": end.isoformat()}
        new = dict(old, work_end=end.isoformat())
        self.assertEqual(pm.design_run_ends([old, new, {"start": "x"}]), [end])
        self.assertEqual(pm.owner_design(day, day + timedelta(minutes=15), 2.0, pm.design_run_ends([old])), 0.0)
        self.assertEqual(pm.owner_design(day, day + timedelta(minutes=15), 2.0, pm.design_run_ends([new])), 2.0)
        later = end + pm.DESIGN_AFTER_RUN
        self.assertEqual(pm.owner_design(later, later + timedelta(minutes=15), 2.0, [end]), 2.0)

    def test_fit_rows_reads_the_fit_cycles_from_the_db(self):
        now = Z("2026-11-02T21:00:00Z")
        with mock.patch.object(pm.telemetry, "db_lines", return_value=['{"at": "2026-11-02T20:00:00Z"}', "bad"]) as m:
            got = pm.fit_rows(now)
        self.assertEqual(m.call_args.kwargs["since"], now - (pm.FIT_CYCLES + 1) * pm.WEEK)
        self.assertEqual([r["at"] for r in got], ["2026-11-02T20:00:00Z"])
        with mock.patch.object(pm.telemetry, "db_lines", return_value=None), \
                mock.patch.object(pm, "tail_rows", return_value=["tail"]) as t:
            self.assertEqual(pm.fit_rows(now), ["tail"])
        self.assertEqual(t.call_args.kwargs["max_bytes"], pm.LONG_BYTES)

class ChatRuns(unittest.TestCase):
    """D-417: a run started in chat is booked as a run; the forecast counts it with the owner's chats."""
    T0 = Z("2026-10-06T08:00:00Z")                           # Tue 10:00 Berlin
    RESET = Z("2026-10-08T07:00:00Z")

    def data(self):
        own = {"tokens": {"claude-sonnet-5": {"out": 100, "think": 0}}}
        rows = [row(self.T0 + timedelta(minutes=15 * i), 2.0 * i, reset=self.RESET, own=own if i else None) for i in range(9)]
        start = self.T0 + timedelta(minutes=30)
        run = {"run_id": "r", "kind": "chat", "by_owner": True, "start": start.isoformat(),
               "end": (start + timedelta(hours=1)).isoformat(), "work_end": (start + timedelta(hours=1)).isoformat(),
               "work_ongoing": False, "final": True}
        return rows, run

    def test_the_forecasts_measures_see_it_as_chat(self):
        rows, run = self.data()
        for fn in (pm.user_intervals, pm.other_intervals, pm.clean_design_intervals):
            self.assertEqual(fn(rows, [], [run]), fn(rows, [], []), fn.__name__)
        self.assertEqual(sum(v for _, _, v in pm.clean_design_intervals(rows, [], [run])), 16.0)
        went_on = dict(run, by_owner=False)                  # after a fired run: AFClaude's own
        self.assertLess(sum(v for _, _, v in pm.clean_design_intervals(rows, [], [went_on])), 16.0)
        now = self.RESET + timedelta(hours=1)
        with mock.patch.object(pm, "MIN_FORECAST_HOURS", 1.0):
            a, b, c = (pm.fit_profile(rows, [], now, r, dict(pm.DEFAULTS))[0] for r in ([run], [], [went_on]))
        self.assertEqual((list(a), a.design_week), (list(b), b.design_week))
        self.assertGreater(b.design_week, c.design_week)

    def test_the_booking_sees_a_run(self):
        import limit_ratio
        rows, run = self.data()
        booked = sum(v for _, _, v in pm.design_intervals(rows, [], [run]))
        self.assertEqual((booked, sum(v for _, _, v in pm.design_intervals(rows, [], []))), (8.0, 16.0))
        sp = pm.cycle_split(rows, limit_ratio.combine_spans([run], [], self.RESET), self.RESET)
        self.assertEqual((sp["run_pct"], sp["design_pct"]), (8.0, 8.0))

    def test_fired_rows(self):
        rows = [{"run_id": "old"}, {"run_id": "f", "by_owner": False}, {"run_id": "c", "by_owner": True}]
        self.assertEqual([r["run_id"] for r in pm.fired_rows(rows)], ["old", "f"])
        self.assertEqual(pm.fired_rows(None), [])
        booked = {"end": 1, "work_end": 2, "forecast_work_end": 4}                     # a row from before forecast_end
        got = pm.fired_rows([booked, dict(booked, forecast_end=3)])
        self.assertEqual([(r["end"], r["work_end"]) for r in got], [(1, 4), (3, 4)])


class Predictor(unittest.TestCase):
    """The forecast: the user's typical rise per hour of the week from closed cycles."""
    OLD = R - pm.WEEK                                   # the closed cycle reset Thu 01.10. 19:00

    def week(self, tue_rate=2.0, other_rate=0.1, burn=None):
        """A closed cycle (Thu 24.09. 19:00 - Thu 01.10. 19:00) sampled every 15 min."""
        rows, w, t = [], 0.0, self.OLD - pm.WEEK
        while t < self.OLD:
            lt = t.astimezone(pm.BERLIN)
            rate = tue_rate if lt.weekday() == 1 and 9 <= lt.hour < 21 else other_rate
            busy = bool(burn and burn[0] <= t < burn[1])
            if busy:
                rate += 5.0
            w += rate / 4
            rows.append(row(t + timedelta(minutes=15), round(w, 4), reset=self.OLD,
                            own={"assistant_turns": 3} if busy else None))
            t += timedelta(minutes=15)
        return rows

    RAW = {"shrink_hours": 0.0, "budget_weight": 0.0}     # the unshrunk rate profile alone

    def test_threshold(self):
        rates, why = pm.fit_profile(self.week()[:200], [], R)        # 50 h < 72 h
        self.assertIsNone(rates)
        self.assertIn("too little user data", why)

    def test_profile_and_forecast(self):
        rates, why = pm.fit_profile(self.week(), [], R, params=self.RAW)
        self.assertIn("1 closed week", why)
        self.assertAlmostEqual(rates[pm._how(Z("2026-10-06T10:00:00Z"))], 2.0, places=3)   # Tue 12:00
        self.assertAlmostEqual(rates[pm._how(SUN)], 0.1, places=3)
        self.assertAlmostEqual(pm.forecast_user(rates, Z("2026-10-06T07:00:00Z"), Z("2026-10-06T19:00:00Z")),
                               24.0, places=2)
        self.assertAlmostEqual(pm.forecast_user(rates, SUN, SUN + timedelta(hours=10)), 1.0, places=2)  # no margin
        # the night before the busy Tuesday predicts a higher week end than the night after it
        fc = lambda a, b: pm.forecast_user(rates, a, b)   # noqa: E731
        mon = core(10, Z("2026-10-05T21:00:00Z"), fc=fc)
        wed = core(10, Z("2026-10-07T21:00:00Z"), fc=fc)
        self.assertGreater(mon["predicted_end"], wed["predicted_end"])

    def test_autonomous_runs_are_not_user_demand(self):
        fire = self.OLD - timedelta(days=2)
        rows = self.week(tue_rate=0.0, other_rate=0.0, burn=(fire, fire + timedelta(hours=3)))
        with_fire, _ = pm.fit_profile(rows, [fire], R, params=self.RAW)
        without, _ = pm.fit_profile(rows, [], R, params=self.RAW)
        self.assertAlmostEqual(sum(with_fire), 0.0)
        self.assertAlmostEqual(sum(without), 15.0, places=3)
        # the user typing into an AFClaude session ends the autonomous span
        for r in rows:
            if pm._ts(r["at"]) == fire + timedelta(hours=1):
                r["activity"]["own"] = {"human_prompts": 1}
        back, _ = pm.fit_profile(rows, [fire], R, params=self.RAW)
        self.assertAlmostEqual(sum(back), 10.0, places=3)
        # a recorded run (run_metrics row) keeps the whole run AFClaude's despite that prompt
        run = {"start": fire.isoformat(), "end": (fire + timedelta(hours=3)).isoformat(), "kind": "window-start"}
        rec, _ = pm.fit_profile(rows, [fire], R, runs=[run], params=self.RAW)
        self.assertAlmostEqual(sum(rec), 0.0)
        self.assertEqual(pm.run_spans(rows, [fire], [run]), [(fire, fire + timedelta(hours=3))])

    def test_shrinkage_toward_the_mean_rate(self):
        rows = self.week()
        raw, _ = pm.fit_profile(rows, [], R, params=self.RAW)
        ws = [x["usage"]["weekly"]["percent"] for x in rows]
        mean = (ws[-1] - ws[0]) / 167.75                        # 15-min samples from 00:15 on
        m = 24.0
        shrunk, _ = pm.fit_profile(rows, [], R, params={"shrink_hours": m, "budget_weight": 0.0})
        tue = pm._how(Z("2026-10-06T10:00:00Z"))
        self.assertAlmostEqual(shrunk[tue], (2.0 + m * mean) / (1 + m), places=3)
        self.assertAlmostEqual(sum(shrunk), sum(raw), delta=0.1)  # about the week's total
        self.assertLess(shrunk[tue], raw[tue])

    def test_weekly_budget_blend(self):
        old = self.week(tue_rate=0.0, other_rate=0.3)             # a closed cycle: 50.4% by the user
        final = old[-1]["usage"]["weekly"]["percent"]
        now = self.OLD + timedelta(days=2)                         # 48 h into the open cycle (reset R)
        cur, t, w = [], self.OLD, 0.0
        while t < now:
            w += 0.05 / 4                                          # a quiet start: 2.4% so far
            cur.append(row(t + timedelta(minutes=15), round(w, 4), reset=R))
            t += timedelta(minutes=15)
        P = {"shrink_hours": 0.0, "budget_weight": 0.5}
        rates, why = pm.fit_profile(old + cur, [], now, params=P)
        self.assertIn("weekly budget", why)
        self.assertAlmostEqual(rates.week_total, final, places=3)
        self.assertAlmostEqual(rates.used, w, places=3)
        self.assertEqual(rates.cycle_end, R)
        rate_only = pm._rate_forecast(rates, now, R)               # 0.3 %/h x 108 h (not Tue 9-21)
        self.assertAlmostEqual(rate_only, 32.4, places=2)
        fc = pm.forecast_user(rates, now, R)
        self.assertAlmostEqual(fc, 0.5 * rate_only + 0.5 * (final - w), places=2)
        mid = now + timedelta(hours=37, minutes=20)                # additive over sub-intervals
        self.assertAlmostEqual(pm.forecast_user(rates, now, mid) + pm.forecast_user(rates, mid, R), fc, places=6)
        # AFClaude's own rise in the closed cycle is not the user's weekly total
        burn = (self.OLD - timedelta(days=2), self.OLD - timedelta(days=2) + timedelta(hours=2))
        old2 = self.week(tue_rate=0.0, other_rate=0.3, burn=burn)
        r2, _ = pm.fit_profile(old2 + cur, [burn[0]], now, params=P)
        auto = sum(dw for _, _, dw, a, _, _, _ in pm._intervals(old2, [burn[0]]) if a)
        self.assertGreaterEqual(auto, 10.0)                        # the run's 2 h x 5 %/h (+ its intervals' user rise)
        self.assertAlmostEqual(r2.week_total, old2[-1]["usage"]["weekly"]["percent"] - auto, places=3)
        # weight 0, no open-cycle reading, or no final reading of the closed cycle: the rates alone
        r0, _ = pm.fit_profile(old + cur, [], now, params={"shrink_hours": 0.0, "budget_weight": 0.0})
        self.assertIsNone(r0.week_total)
        self.assertAlmostEqual(pm.forecast_user(r0, now, R), rate_only, places=6)
        r3, _ = pm.fit_profile(old, [], now, params=P)
        self.assertIsNone(r3.week_total)
        r4, _ = pm.fit_profile(old[:-8] + cur, [], now, params=P)  # the last 2 h before the reset missing
        self.assertIsNone(r4.week_total)
        # the user already above the typical week: the budget part is 0, the rates still count
        hi = [dict(x, usage={"weekly": {"percent": x["usage"]["weekly"]["percent"] + 60, "resets_at": R.isoformat()}})
              for x in cur]
        r5, _ = pm.fit_profile(old + hi, [], now, params=dict(P, budget_lowers=1.0))
        self.assertAlmostEqual(pm.forecast_user(r5, now, R), 0.5 * rate_only, places=2)
        # budget_lowers 0 (the default): a budget below the rate forecast no longer pulls it down
        r6, _ = pm.fit_profile(old + hi, [], now, params=dict(P, budget_lowers=0.0))
        self.assertAlmostEqual(pm.forecast_user(r6, now, R), rate_only, places=2)
        r7, _ = pm.fit_profile(old + hi, [], now, params=dict(P, budget_lowers=0.5))
        self.assertAlmostEqual(pm.forecast_user(r7, now, R), 0.75 * rate_only, places=2)
        self.assertEqual(pm.PREDICTOR_DEFAULTS["budget_lowers"], 0.0)

    def test_recency_weighting(self):
        """halflife_weeks: the newer closed cycle weighs more, in the rates and the weekly budget
        (review:2026-12-02); 0 = all closed cycles the same."""
        def cycle(end, rate):
            rows, w, t = [], 0.0, end - pm.WEEK
            while t < end:
                w += rate / 4
                rows.append(row(t + timedelta(minutes=15), round(w, 4), reset=end))
                t += timedelta(minutes=15)
            return rows
        older, newer = cycle(self.OLD - pm.WEEK, 0.1), cycle(self.OLD, 0.4)    # 16.8% then 67.2% a week
        now = self.OLD + timedelta(hours=2)
        cur = [row(self.OLD + timedelta(minutes=15 * i), 0.0, reset=R) for i in range(1, 9)]
        rows = older + newer + cur
        base = {"shrink_hours": 0.0, "budget_weight": 0.5, "budget_lowers": 1.0}
        flat, why0 = pm.fit_profile(rows, [], now, params=dict(base, halflife_weeks=0.0))
        self.assertAlmostEqual(sum(flat), 168 * 0.25, places=1)
        self.assertAlmostEqual(flat.week_total, (16.8 + 67.2) / 2, places=1)
        self.assertNotIn("half-life", why0)
        rec, why = pm.fit_profile(rows, [], now, params=dict(base, halflife_weeks=1.0))
        self.assertIn("half-life 1 week", why)
        self.assertAlmostEqual(sum(rec), 168 * (0.5 * 0.1 + 0.4) / 1.5, places=1)
        self.assertAlmostEqual(rec.week_total, (0.5 * 16.8 + 67.2) / 1.5, places=1)
        fast, _ = pm.fit_profile(rows, [], now, params=dict(base, halflife_weeks=0.25))
        self.assertGreater(sum(fast), sum(rec))
        self.assertGreater(pm.forecast_user(rec, now, R), pm.forecast_user(flat, now, R))
        # the 72-h minimum counts real hours, not weighted ones
        short, _ = pm.fit_profile(older[-300:] + newer[:1] + cur, [], now, params=dict(base, halflife_weeks=0.1))
        self.assertIsNotNone(short)
        # weights follow real age: with a week missing in between, the older cycle weighs 0.5 ** 2
        gap = cycle(self.OLD - 2 * pm.WEEK, 0.1) + newer + cur
        g, _ = pm.fit_profile(gap, [], now, params=dict(base, halflife_weeks=1.0))
        self.assertAlmostEqual(sum(g), 168 * (0.25 * 0.1 + 0.4) / 1.25, places=1)
        self.assertIn("weighted mean", why)

    def test_design_chats_are_split_from_the_user_forecast(self):
        """D-266: the rise outside runs is split by the own (AFClaude) vs other sessions' weighted
        tokens; the rates and the weekly budget are the other use, the design chats a flat weekly
        amount (D-264); the gate adds both."""
        sonnet = lambda n: {"tokens": {"claude-sonnet-5": {"out": n, "think": 0}}}   # noqa: E731
        rows, w, t = [], 0.0, self.OLD - pm.WEEK
        while t < self.OLD:
            lt = t.astimezone(pm.BERLIN)
            design = lt.weekday() == 2 and 10 <= lt.hour < 14       # Wed 10-14: a design chat, 2 %/h
            w += (2.0 if design else 0.1) / 4
            r = row(t + timedelta(minutes=15), round(w, 4), reset=self.OLD,
                    own=sonnet(300) if design else None, other=None if design else sonnet(100))
            rows.append(r)
            t += timedelta(minutes=15)
        final = rows[-1]["usage"]["weekly"]["percent"]
        now = self.OLD + timedelta(days=1)
        cur = [row(self.OLD + timedelta(minutes=15 * (i + 1)), 0.0, reset=R) for i in range(96)]
        rates, why = pm.fit_profile(rows + cur, [], now, params={"shrink_hours": 0.0, "budget_weight": 0.5})
        self.assertIn("design chats", why)
        self.assertAlmostEqual(sum(rates), 0.1 * 164, places=2)              # other use only
        self.assertAlmostEqual(rates[pm._how(Z("2026-10-07T09:00:00Z"))], 0.0, places=6)   # Wed 11:00
        self.assertAlmostEqual(rates.design_week, 8.0 * 168 / 167.75, places=2)            # 4 h x 2 %/h
        self.assertEqual(rates.design_weeks, 1)
        self.assertAlmostEqual(rates.week_total, final - 8.0, places=2)    # the design chats are not the user's
        dw = rates.design_week
        self.assertAlmostEqual(rates.design_booked_week, dw, places=6)   # a daytime chat, no run: nothing cleaned
        self.assertEqual(rates.design_used, 0.0)
        # D-325: the steady amount spread evenly over the time, inside the open cycle too (no blend)
        self.assertAlmostEqual(pm.forecast_design(rates, R, R + pm.WEEK / 2), dw / 2, places=6)
        self.assertAlmostEqual(pm.forecast_design(rates, now, R), dw * 6 / 7, places=6)
        self.assertEqual(pm.forecast_design(rates, now, now), 0.0)
        self.assertAlmostEqual(pm.forecast_gate(rates, now, R),
                               pm.forecast_user(rates, now, R) + pm.forecast_design(rates, now, R), places=9)
        self.assertAlmostEqual(sum(d for _, _, d in pm.design_intervals(rows, [])), 8.0, places=3)
        # outside runs = other use + design chats; the backtest scores the other use (forecast_user)
        self.assertAlmostEqual(sum(x for _, _, x in pm.user_intervals(rows, [])), final - rows[0]["usage"]["weekly"]["percent"],
                               places=3)
        self.assertAlmostEqual(sum(x for _, _, x in pm.other_intervals(rows, [])),
                               final - rows[0]["usage"]["weekly"]["percent"] - 8.0, places=3)
        bt = pm.forecast_backtest(rows + cur, [], now, sched=WIN, runs=[], params={"shrink_hours": 0.0,
                                                                                  "budget_weight": 0.5})
        self.assertTrue(bt)
        for x in bt:
            k, end = Z(x["at"]), Z(x["end"])
            span = [v for t0, t1, v in pm.other_intervals(rows + cur, []) if t0 >= k and t1 <= end + timedelta(minutes=5)]
            self.assertAlmostEqual(x["actual"], sum(span), places=6)
        # a mixed interval is split by the tokens; no local tokens (another device): the user's
        r = rows[1]
        r["activity"] = {"own": sonnet(30), "other": sonnet(10)}
        iv = pm._intervals(rows[:2], [])
        self.assertAlmostEqual(iv[0][5], iv[0][2] * 0.75, places=6)
        r["activity"] = {"own": {}, "other": {}}
        self.assertEqual(pm._intervals(rows[:2], [])[0][5], 0.0)

    def test_weekly_budget_needs_sample_coverage(self):
        old = self.week(tue_rate=0.0, other_rate=0.3)
        now = self.OLD + timedelta(days=1)
        cur = [row(self.OLD + timedelta(minutes=15 * (i + 1)), 0.0, reset=R) for i in range(96)]
        P = {"shrink_hours": 0.0, "budget_weight": 0.5}
        self.assertIsNotNone(pm.fit_profile(old + cur, [], now, params=P)[0].week_total)
        part = old[:200] + old[-400:]                          # 600 of 671 intervals... still >= 80 %
        self.assertIsNotNone(pm.fit_profile(part + cur, [], now, params=P)[0].week_total)
        part = old[-500:]                                      # 125 h of 168: < 80 %, the rest can't be split
        rates, _ = pm.fit_profile(part + cur, [], now, params=P)
        self.assertIsNone(rates.week_total)

    def one_off(self, rows, k):
        """The rows with a one-off reset before rows[k]: the meter restarts at 0 there (same reset time)."""
        base = rows[k - 1]["usage"]["weekly"]["percent"]
        return rows[:k] + [dict(x, usage={"weekly": dict(x["usage"]["weekly"], percent=round(
            x["usage"]["weekly"]["percent"] - base, 4))}) for x in rows[k:]]

    def test_one_off_reset_cycle_total_is_the_sum_of_segments(self):
        """docs/usage_split_plan.md §3.5: a closed cycle with a one-off reset counts the rise before
        the drop plus the rise after it (the forecast's weekly budget); the rate profile too."""
        old = self.week(tue_rate=0.0, other_rate=0.3)
        final = old[-1]["usage"]["weekly"]["percent"]
        reset = self.one_off(old, 300)
        self.assertLess(reset[-1]["usage"]["weekly"]["percent"], final - 20)
        self.assertAlmostEqual(pm.cycle_totals(reset)[self.OLD][0], final, places=3)
        self.assertAlmostEqual(pm.cycle_totals(old)[self.OLD][0], final, places=3)   # no reset: the last reading
        now = self.OLD + timedelta(days=2)
        cur = [row(self.OLD + timedelta(minutes=15 * (i + 1)), round(0.0125 * (i + 1), 4), reset=R) for i in range(192)]
        P = {"shrink_hours": 0.0, "budget_weight": 0.5}
        plain, _ = pm.fit_profile(old + cur, [], now, params=P)
        rates, _ = pm.fit_profile(reset + self.one_off(cur, 180), [], now, params=P)   # 2.25 -> 0.0125
        self.assertAlmostEqual(rates.week_total, plain.week_total, places=3)
        self.assertAlmostEqual(rates.used, plain.used, places=3)        # the open cycle's use so far too
        self.assertAlmostEqual(sum(rates), sum(plain), places=3)        # the rise after the drop is counted
        # the interval across the drop: the reading after it is the rise since the reset
        iv = pm._intervals(reset[299:301], [])
        self.assertAlmostEqual(iv[0][2], reset[300]["usage"]["weekly"]["percent"], places=6)

    def test_afclaude_weeks_is_the_closed_weeks_run_and_design_share(self):
        """The stage ETA's capacity: per closed, well-measured week what AFClaude got (runs + design chats)."""
        end = self.OLD + timedelta(days=7)
        sonnet = lambda n: {"tokens": {"claude-sonnet-5": {"out": n, "think": 0}}}   # noqa: E731
        rows, w = [], 0.0
        t = end - timedelta(days=7)
        while t < end - timedelta(minutes=15):
            t += timedelta(hours=1)
            t = min(t, end - timedelta(minutes=15))
            w += 0.5
            rows.append(row(t, w, reset=end, own=sonnet(100) if len(rows) % 2 else None,
                            other=None if len(rows) % 2 else sonnet(100)))
        got = pm.afclaude_weeks(rows, [], end + timedelta(days=1))
        self.assertEqual([c for c, _ in got], [end])
        self.assertAlmostEqual(got[0][1], w / 2, delta=1.0)
        self.assertEqual(pm.afclaude_weeks(rows, [], end - timedelta(days=1)), [])          # still open
        self.assertEqual(pm.afclaude_weeks(rows[:len(rows) // 2], [], end + timedelta(days=1)), [])   # half measured

    def test_cycle_split_counts_design_chats_as_afclaude(self):
        """The quickview's split (D-266): run / design / other of the open cycle, design chats on AFClaude's side."""
        sonnet = lambda n: {"tokens": {"claude-sonnet-5": {"out": n, "think": 0}}}   # noqa: E731
        t0 = self.OLD
        ws = [(4, None, None), (10, sonnet(100), None), (12, None, sonnet(100)), (15, None, None),
              (2, sonnet(50), sonnet(50)), (6, None, None)]   # a one-off reset before the 5th reading
        rows = [row(t0 + timedelta(minutes=15 * (i + 1)), w, reset=R, own=o, other=x) for i, (w, o, x) in enumerate(ws)]
        spans = [(t0 + timedelta(minutes=20), t0 + timedelta(minutes=25))]   # a run inside 4 -> 10
        sp = pm.cycle_split(rows, spans, R)
        self.assertEqual((sp["status"], sp["method"]), ("ok", "pacing"))
        self.assertEqual((sp["run_pct"], sp["design_pct"], sp["other_pct"]), (6.0, 1.0, 2.0 + 3.0 + 1.0 + 4.0))
        self.assertEqual(sp["other_unseen_pct"], 3.0 + 4.0)
        self.assertEqual(sp["total_pct"], 21.0)                         # 15 before the drop + 6 since
        self.assertEqual(sp["uncovered_pct"], 4.0)                      # 0 -> 4 before the first reading
        self.assertAlmostEqual(sp["own_share"], 7.0 / 17.0)
        sp = pm.cycle_split(rows, [], R)                                # no run: 4 -> 10 is a design chat
        self.assertEqual((sp["run_pct"], sp["design_pct"]), (0.0, 7.0))
        self.assertAlmostEqual(sp["own_share"], 7.0 / 17.0)                 # still AFClaude's
        self.assertEqual(pm.cycle_split(rows, None, R)["status"], "insufficient_data")
        self.assertEqual(pm.cycle_split(rows, [], None)["status"], "insufficient_data")

    def test_a_runs_work_tail_moves_only_its_design_share(self):
        """D-310: an interval only the run's end..work_end tail covers books its AFClaude-session
        share (the design share) to the run and the rest as the owner's other use; one the run
        itself overlaps stays all the run's."""
        import limit_ratio
        sonnet = lambda n: {"tokens": {"claude-sonnet-5": {"out": n, "think": 0}}}   # noqa: E731
        t0 = self.OLD
        ws = [(4, None, None), (10, sonnet(100), None), (14, sonnet(50), sonnet(50)), (15, None, sonnet(100)),
              (17, sonnet(100), None)]
        rows = [row(t0 + timedelta(minutes=15 * (i + 1)), w, reset=R, own=o, other=x) for i, (w, o, x) in enumerate(ws)]
        m = lambda n: (t0 + timedelta(minutes=n)).isoformat()   # noqa: E731
        runs = [{"start": m(10), "end": m(20), "work_end": m(50), "ongoing": False, "work_ongoing": False}]
        now = t0 + timedelta(hours=2)
        spans = limit_ratio.combine_spans(runs, [], now)
        self.assertEqual(list(spans), [(t0 + timedelta(minutes=10), t0 + timedelta(minutes=50))])
        sp = pm.cycle_split(rows, spans, R)
        # 4 -> 10 the run; 10 -> 14 and 14 -> 15 the tail: half and none of it the run's; 15 -> 17 a design chat
        self.assertEqual((sp["run_pct"], sp["design_pct"], sp["other_pct"]), (6.0 + 2.0, 2.0, 2.0 + 1.0))
        self.assertEqual(sp["uncovered_pct"], 4.0)
        self.assertAlmostEqual(sp["own_share"], 10.0 / 13.0)
        self.assertEqual([v for _, _, v in pm.other_intervals(rows, [], runs)], [0.0, 2.0, 1.0, 0.0])
        self.assertEqual([v for _, _, v in pm.user_intervals(rows, [], runs)], [0.0, 2.0, 1.0, 2.0])
        self.assertEqual([v for _, _, v in pm.design_intervals(rows, [], runs)], [0.0, 0.0, 0.0, 2.0])
        # without the work_end (a row from before D-310, or stage_eta's run_ends) the tail is outside the run
        old = [{k: v for k, v in runs[0].items() if k != "work_end"}]
        self.assertEqual([v for _, _, v in pm.design_intervals(rows, [], old)], [0.0, 2.0, 0.0, 2.0])

    def test_fit_profile_books_a_work_tail_by_its_tokens(self):
        """D-310: in a run's work tail the other use stays in the profile and the weekly budget;
        only the design share is AFClaude's (not a design chat, not all of the tail's rise)."""
        old = self.week()
        tail = range(400, 408)                                    # 2 h of the closed week
        for i in tail:
            old[i]["activity"] = {"own": {"tokens": {"claude-sonnet-5": {"out": 30, "think": 0}}},
                                  "other": {"tokens": {"claude-sonnet-5": {"out": 10, "think": 0}}}}
        at = lambda i: old[i]["at"]   # noqa: E731
        run = {"start": at(390), "end": at(399), "ongoing": False, "work_ongoing": False}
        now = self.OLD + timedelta(days=2)
        cur = [row(self.OLD + timedelta(minutes=15 * (i + 1)), round(0.0125 * (i + 1), 4), reset=R) for i in range(192)]
        P = {"shrink_hours": 0.0, "budget_weight": 0.5}
        fit = lambda r: pm.fit_profile(old + cur, [], now, runs=[r], params=P)[0]   # noqa: E731
        plain, tailed, whole = fit(run), fit(dict(run, work_end=at(407))), fit(dict(run, end=at(407)))
        self.assertAlmostEqual(sum(tailed), sum(plain), places=6)            # the other use: as outside the run
        self.assertAlmostEqual(tailed.week_total, plain.week_total, places=6)
        self.assertGreater(sum(tailed), sum(whole) + 1e-6)                   # not all the run's
        design = sum(0.1 / 4 * 0.75 for _ in tail)                           # 3/4 of the tail's rise: own tokens
        covered = (len(old) - 1) / 4                                         # hours of the closed week
        self.assertAlmostEqual(plain.design_booked_week - tailed.design_booked_week, 168.0 * design / covered,
                               places=6)
        self.assertAlmostEqual(tailed.design_week, whole.design_week, places=6)
        # D-325: the cleaned measure drops the 3 h after a row's end without a work_end, so the
        # pre-D-310 row's tail is not counted as the owner's chats either
        self.assertAlmostEqual(plain.design_week, tailed.design_week, places=6)

    def test_own_other_tokens(self):
        import usage_sampler
        act = {"own": {"tokens": {"claude-opus-5-5": {"out": 10, "think": 5, "cache_r": 999},
                                  "claude-haiku-4": {"out": 100, "think": 0}}},
               "other": {"tokens": {"claude-sonnet-5": {"out": 7, "think": 3}}}}
        own, oth = pm.own_other_tokens({"activity": act})
        self.assertAlmostEqual(own, usage_sampler.weighted_tokens(act["own"]["tokens"]))   # the sampler's weighting
        self.assertAlmostEqual(oth, usage_sampler.weighted_tokens(act["other"]["tokens"]))
        self.assertEqual(pm.own_other_tokens({"activity": act, "own_w_tokens": 1, "other_w_tokens": 2}), (1.0, 2.0))
        self.assertEqual(pm.own_other_tokens({}), (0.0, 0.0))

    def test_profile_reads_the_db_without_the_legacy_file(self):
        self.assertFalse(os.path.exists(pm.SAMPLES_FILE))       # the frozen legacy file may be archived
        rates, why = pm.profile(now=R)
        self.assertIsNone(rates)
        self.assertNotIn("no samples", why)                     # the DB was read (empty here)
        self.assertIn("too little user data", why)

    def test_predictor_params(self):
        self.assertEqual(pm.predictor_params({})[0], pm.PREDICTOR_DEFAULTS)
        self.assertEqual(pm.predictor_params(None)[1], "defaults")      # no user model in the test DB
        P, src = pm.predictor_params({"predictor": {"budget_weight": 0.3}, "safety": 1.25})
        self.assertEqual((P["budget_weight"], P["shrink_hours"], src), (0.3, 24.0, "user model"))
        for bad in (-0.1, 1.5, "x", True, None):
            with self.assertRaises(ValueError):
                pm.predictor_params({"predictor": {"budget_weight": bad}})
        # halflife_weeks needs a lower bound: tiny values underflow the weights to 0 (ZeroDivisionError)
        for bad in (0.0, 0.05, 0.003, -1, 53):
            with self.assertRaises(ValueError):
                pm.predictor_params({"predictor": {"halflife_weeks": bad}})
        self.assertEqual(pm.predictor_params({"predictor": {"halflife_weeks": 0.1}})[0]["halflife_weeks"], 0.1)

    def test_autonomous_span_ends_when_the_run_goes_idle_not_at_its_own_prompt(self):
        f = Z("2026-10-01T12:00:32Z")
        rows = [row(f - timedelta(seconds=32) + timedelta(minutes=15 * i)) for i in range(8)]
        for i in (1, 2, 3):                                  # the run's turns 12:00-12:45
            rows[i]["activity"]["own"] = {"assistant_turns": 5}
        rows[1]["activity"]["own"]["human_prompts"] = 1      # the fire's typed-in message (12:15 sample)
        self.assertEqual(pm.autonomous_spans(rows, [f]), [(f, Z("2026-10-01T12:45:00Z"))])   # idle from 12:45
        # a duplicate fire a minute later types a second message into the same interval
        rows[1]["activity"]["own"]["human_prompts"] = 2
        f2 = f + timedelta(minutes=1)
        self.assertEqual(pm.autonomous_spans(rows, [f, f2])[0], (f, Z("2026-10-01T12:45:00Z")))
        # the owner typing into the session during the run still ends the span there
        rows[1]["activity"]["own"]["human_prompts"] = 1
        rows[2]["activity"]["own"]["human_prompts"] = 1
        self.assertEqual(pm.autonomous_spans(rows, [f]), [(f, Z("2026-10-01T12:30:00Z"))])
        # what AFClaude typed is counted apart: the fire's message there hides no prompt of the owner's beside it
        rows[2]["activity"]["own"]["human_prompts"] = 0
        rows[1]["activity"]["own"].update(human_prompts=0, auto_prompts=2)          # the start and a queued notice
        self.assertEqual(pm.autonomous_spans(rows, [f]), [(f, Z("2026-10-01T12:45:00Z"))])
        rows[1]["activity"]["own"].update(human_prompts=1, auto_prompts=1)
        self.assertEqual(pm.autonomous_spans(rows, [f]), [(f, Z("2026-10-01T12:15:00Z"))])
        rows[1]["activity"]["own"].update(human_prompts=1, auto_prompts=0)
        # rows without activity data (sampler scan failed) do not end a span
        rows[3]["activity"] = None
        rows[4]["activity"]["own"] = {"assistant_turns": 2}
        rows[2]["activity"]["own"]["human_prompts"] = 0
        self.assertEqual(pm.autonomous_spans(rows, [f]), [(f, Z("2026-10-01T13:00:00Z"))])

    def test_fire_times(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "st.json")
            with open(p, "w") as fh:
                json.dump({"handled": {"a": {"at": "2026-10-01T12:00:00Z", "result": "continued-in-place"},
                                       "b": {"at": "2026-10-01T13:00:00Z", "result": "dry-run"},
                                       "c": {"at": "2026-10-01T14:00:00Z", "result": "sprint"},
                                       "d": {"at": "2026-10-01T15:00:00Z", "result": "start-failed"},
                                       "e": {"at": "2026-10-01T16:00:00Z", "result": "no-project"},
                                       "f": {"at": "2026-10-01T17:00:00Z", "result": "cwd-error"},
                                       "g": {"at": "2026-10-01T18:00:00Z", "result": "name-error"}}}, fh)
            self.assertEqual(pm.fire_times([(p, "handled", "at"), (p + "x", "handled", "at")]),
                             [Z("2026-10-01T12:00:00Z")])

    def test_forecast_log_and_errors(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "fl.jsonl")
            rows = self.week()
            t0 = self.OLD - timedelta(days=2)
            dd = {"forecast": 30.0, "t0": t0, "w0": 40.0, "run_cost": 12.5, "predicted_end": 82.5,
                  "threshold": 87.5, "go": True, "target": 52.5}
            self.assertTrue(pm.record_forecast(dd, self.OLD, log))
            self.assertFalse(pm.record_forecast({"forecast": None}, self.OLD, log))
            errs = pm.forecast_errors(rows, [], R, log)
            self.assertEqual(len(errs), 1)
            actual = sum(dw for a, b, dw in pm.user_intervals(rows, []) if a >= t0)
            self.assertAlmostEqual(errs[0]["actual"], actual)
            self.assertAlmostEqual(errs[0]["error"], 30.0 - actual)
            self.assertEqual(pm.forecast_errors(rows, [], self.OLD - timedelta(days=1), log), [])  # not closed
            # a record with forecast_other (D-266 on) is scored against the other use only; D-325 logs
            # forecast_design beside it
            dd2 = dict(dd, forecast=31.0, forecast_other=25.0, forecast_design=6.0, t0=t0 + timedelta(hours=1))
            self.assertTrue(pm.record_forecast(dd2, self.OLD, log))
            with open(log) as fh:
                self.assertEqual(json.loads(fh.readlines()[-1])["forecast_design"], 6.0)
            e2 = pm.forecast_errors(rows, [], R, log)[1]
            other = sum(v for a, b, v in pm.other_intervals(rows, []) if a >= t0 + timedelta(hours=1))
            self.assertEqual((e2["forecast"], round(e2["actual"], 6)), (25.0, round(other, 6)))


class Accuracy(unittest.TestCase):
    """The model's inaccuracy back-calculated from the usage data and threshold_info() for the UI."""
    SNAP = {"ratio_windows": {"status": "ok", "weighted": 0.15, "n": 10, "weighted_stdev": 0.02,
                              "intrinsic_stdev": 0.012, "se": 0.005, "rounding_sd": 0.003, "stdev": 0.03,
                              "p10": 0.11, "p90": 0.18, "mean": 0.14, "median": 0.15}}

    def cycles(self, rates, until):
        """Cycles ending R - 7 d, R, R + 7 d ... sampled every 15 min up to `until`; rates[i] =
        the user's %/h in cycle i."""
        rows, start = [], R - 2 * pm.WEEK
        for i, rate in enumerate(rates):
            reset, w, t = start + pm.WEEK, 0.0, start
            while t < min(reset, until):
                w += rate / 4
                rows.append(row(t + timedelta(minutes=15), round(w, 4), reset=reset))
                t += timedelta(minutes=15)
            start = reset
        rows[-1]["limit_ratio"] = self.SNAP
        return rows

    def store_error(self, rec):
        path = os.path.join(pm.DATA_DIR, "usage_review_state.json")
        runner_state.save("usage_review", {"model_error": rec}, path)
        self.addCleanup(runner_state.save, "usage_review", {"model_error": None}, path)

    def setUp(self):     # a steady user's samples, what score_model_error reads
        now = R + timedelta(days=1)
        lines = [json.dumps(r) for r in self.cycles([0.2, 0.2, 0.2], now)]
        for p in (mock.patch.object(pm.telemetry, "lines", return_value=lines),
                  mock.patch.object(pm, "run_rows", return_value=[]), mock.patch.object(pm, "fire_times", return_value=[]),
                  mock.patch.object(pm.schedule, "load", return_value=WIN)):
            p.start()
            self.addCleanup(p.stop)

    def test_stored_model_error(self):
        now = R + timedelta(days=1)
        me = pm.stored_model_error(now)[0]
        self.assertEqual((me["status"], me["n"]), ("unavailable", 0))
        got = pm.score_model_error(now)
        self.assertEqual(got["other"]["n"], got["other"]["n_closed"])       # closed horizons only
        self.assertGreaterEqual(got["other"]["n"], 14)
        self.store_error(dict(got, computed_at=now.isoformat()))
        self.assertEqual(pm.stored_model_error(now + timedelta(days=3))[0]["status"], "ok")
        me, mg = pm.stored_model_error(now + timedelta(days=3, minutes=1))
        self.assertEqual((me["status"], mg["status"], me["n"]), ("stale", "stale", got["other"]["n"]))
        self.assertIn("out of date", me["note"])
        ti = pm.threshold_info([], [], now + timedelta(days=4))
        self.assertIsNone(ti["predicted_end_sd"])
        self.assertIn("out of date", "\n".join(pm.threshold_lines(ti)))
        self.store_error(dict(got, computed_at=now.isoformat(), error="ValueError: x"))
        me = pm.stored_model_error(now)[0]
        self.assertEqual(me["status"], "failed")
        self.assertIn("ValueError: x", me["note"])

    def test_the_gate_does_not_read_the_model_error(self):
        u = {"weekly": {"percent": 30, "resets_at": R + pm.WEEK}, "session": {}}

        def gate():
            return [pm.decide(u, t, params=(dict(pm.DEFAULTS), "t"), msu=600.0, activity_known=True)
                    for t in (SUN, SUN + timedelta(days=2), R + pm.WEEK - timedelta(hours=3))]
        before = gate()
        self.store_error({"computed_at": SUN.isoformat(), "other": {"status": "ok", "n": 9, "sd": 99.0, "bias": 50.0},
                          "with_design": {"status": "ok", "sd": 99.0, "bias": 50.0}})
        self.assertEqual(gate(), before)

    def test_backtest_matches_a_steady_user(self):
        now = R + timedelta(days=1)
        rows = self.cycles([0.2, 0.2, 0.2], now)
        bt = pm.forecast_backtest(rows, [], now, WIN)
        self.assertTrue(bt)
        self.assertTrue(all(abs(x["error"]) < 0.3 for x in bt), [x["error"] for x in bt])
        closed = [x for x in bt if x["closed"]]
        self.assertGreaterEqual(len(closed), 14)                      # 2 session windows x 7 nights of cycle 2
        first = Z(closed[0]["at"])
        self.assertTrue(schedule.in_window(first, WIN))
        st = pm.error_stats(bt)
        self.assertEqual(st["status"], "ok")
        self.assertAlmostEqual(st["bias"], 0.0, delta=0.3)

    def test_backtest_sees_an_under_prediction(self):
        now = R + timedelta(hours=1)
        bt = pm.forecast_backtest(self.cycles([0.1, 0.3], now), [], now, WIN)   # the user got busier
        st = pm.error_stats(bt)
        self.assertGreater(st["bias"], 0)                               # actual - predicted > 0
        self.assertEqual(st["n_closed"], st["n"])
        self.assertEqual(pm.error_stats([])["status"], "insufficient_data")
        # no closed week before any decision point: nothing to back-calculate
        self.assertEqual(pm.forecast_backtest(self.cycles([0.2], R - pm.WEEK), [], R, WIN), [])

    def test_backtest_scores_the_design_forecast_beside_the_other_use(self):
        now = R + timedelta(days=1)
        bt = pm.forecast_backtest(self.cycles([0.2, 0.2, 0.2], now), [], now, WIN)
        self.assertTrue(bt)
        for x in bt:            # no AFClaude tokens: no design chats, measured or forecast
            self.assertEqual((x["design_predicted"], x["design_actual"]), (0.0, 0.0))
            self.assertAlmostEqual(x["error_gate"], x["error"])

    def test_threshold_info_shows_the_gates_forecast(self):
        """Without rows, the shown forecast is the gate's own (profile(None): fit_rows), not a fit
        on the byte tail the backtest and the ratio use (D-325)."""
        now = R + timedelta(days=1)
        rows = self.cycles([0.2, 0.2, 0.2], now)
        gate, tail = pm.Profile([0.3] * 168), pm.Profile([0.1] * 168)
        gate.design_week, tail.design_week = 32.0, 17.0
        calls = []

        def prof(r=None, *a, **k):
            calls.append(r)
            return (gate if r is None else tail), "t"
        u = {"weekly": {"percent": 30, "resets_at": R + pm.WEEK}, "session": {}}
        with mock.patch.object(pm, "tail_rows", return_value=rows), mock.patch.object(pm, "profile", side_effect=prof), \
                mock.patch.object(pm, "run_rows", return_value=[]), mock.patch.object(pm, "fire_times", return_value=[]):
            d = pm.decide(u, now, params=(dict(pm.DEFAULTS), "t"), msu=600.0, activity_known=True)
            ti = pm.threshold_info(None, None, now, d)
        self.assertEqual(calls, [None, None])   # the live gate and the shown forecast: the same fit
        self.assertAlmostEqual(d["forecast_design"], pm.forecast_design(gate, now, R + pm.WEEK))
        self.assertEqual((ti["forecast"]["other_week"], ti["forecast"]["design_week"]),
                         (round(sum(gate), 1), 32.0))
        with mock.patch.object(pm, "profile", side_effect=prof):
            self.assertEqual(pm.threshold_info(rows, [], now)["forecast"]["design_week"], 17.0)   # given rows: theirs

    def test_ratio_stats(self):
        rs = pm.ratio_stats([dict(row(SUN, 10), limit_ratio=self.SNAP)])
        self.assertEqual((rs["value"], rs["kind"], rs["n"], rs["weighted_stdev"], rs["intrinsic_stdev"]),
                         (0.15, "windows", 10, 0.02, 0.012))
        rs = pm.ratio_stats([])
        self.assertEqual((rs["value"], rs["kind"], rs["weighted_stdev"]), (pm.DEFAULT_RATIO, "default", None))

    def test_threshold_info_shape(self):
        now = R + timedelta(days=1)
        rows = self.cycles([0.2, 0.2, 0.2], now)
        d = pm.decide_core(30, R + pm.WEEK, now, 600.0, None, None, None, True, 0.15, "auto", WIN, "auto",
                           flat_fc(0.2))
        self.store_error(dict(pm.score_model_error(now), computed_at=now.isoformat()))
        with mock.patch.object(pm, "forecast_backtest", side_effect=AssertionError("scored on read")):
            ti = pm.threshold_info(rows, [], now, d)
        self.assertEqual(set(ti), {"ratio", "full_session_cost", "model_error", "predicted_end_sd", "forecast",
                                   "threshold", "now"})
        self.assertEqual((ti["ratio"]["value"], ti["ratio"]["n"], ti["ratio"]["spread"]), (0.15, 10, 0.02))
        self.assertEqual(ti["full_session_cost"]["value"], 15.0)
        self.assertAlmostEqual(ti["full_session_cost"]["sd"], 100 * (0.012 ** 2 + 0.005 ** 2) ** 0.5, places=1)
        self.assertEqual(ti["full_session_cost"]["spread"], 2.0)
        me = ti["model_error"]
        for k in ("n", "n_closed", "bias", "sd", "rmse", "worst", "status", "note", "logged", "with_design"):
            self.assertIn(k, me)
        self.assertIn("with your design chats (D-325)", "\n".join(pm.threshold_lines(ti)))
        self.assertEqual(me["status"], "ok")
        t = ti["threshold"]
        self.assertEqual((t["active"], t["source"], t["dynamic_default"], t["override"]), (85.0, "dynamic", 85.0, None))
        self.assertEqual(t["range"], [50.0, 99.0])
        self.assertIsNotNone(ti["predicted_end_sd"])
        self.assertEqual(ti["now"]["threshold"], 85.0)
        self.assertAlmostEqual(ti["now"]["slack"], 85.0 - d["predicted_end"], places=1)
        self.assertTrue(pm.threshold_lines(ti))
        testenv.setcfg(reserve_threshold=90)
        try:
            t = pm.threshold_info(rows, [], now)["threshold"]
        finally:
            testenv.clear_settings()
        self.assertEqual((t["active"], t["source"], t["dynamic_default"], t["override"]), (90.0, "override", 85.0, 90.0))
        ti = pm.threshold_info([], [], now)                           # no data at all: still a valid shape
        self.assertEqual(ti["model_error"]["status"], "ok")             # the stored one, whatever the rows
        self.assertEqual(ti["threshold"]["active"], 80.0)             # the conservative default ratio 0.2
        self.assertTrue(pm.threshold_lines(ti))


class AbnormalPeriods(unittest.TestCase):
    """D-693: weeks an abnormal period (the setting usage_abnormal_periods) touches are no measure for the time after it.
    Weeks of a steady other use, reset R + n weeks; the normal ones 0.4 %/h, the abnormal ones 0.1."""
    P = {"shrink_hours": 0.0, "budget_weight": 0.5}

    def weeks(self, rates, until=None):
        """One week per rate, the last one's reset R (until = the last sample)."""
        rows = []
        for i, rate in enumerate(rates):
            end = R - (len(rates) - 1 - i) * pm.WEEK
            rows += [row(end - pm.WEEK + timedelta(minutes=15 * k), round(rate * k / 4, 4), reset=end)
                     for k in range(1, 673) if until is None or end - pm.WEEK + timedelta(minutes=15 * k) <= until]
        return rows

    def period(self, first, last, why="promo"):
        """Touches the weeks with the resets R - first .. R - last weeks (a day inside each)."""
        return (R - first * pm.WEEK - timedelta(days=1), R - last * pm.WEEK - timedelta(days=6), why)

    def fit(self, rates, now, periods):
        return pm.fit_profile(self.weeks(rates, now), [], now, params=self.P, periods=periods)

    def week(self, rates, a=None):
        a = a or R
        return pm.forecast_user(rates, a, a + pm.WEEK)

    def test_none(self):
        now = R - pm.WEEK + timedelta(hours=2)
        r, why = self.fit([0.4] * 2 + [0.1] * 2 + [0.1], now, [])
        self.assertEqual((r.weeks_note, r.after, r.until), ("", None, None))
        self.assertNotIn("left out", why)
        self.assertIsNotNone(r.week_total)
        # a period still to come, and one older than the weeks used, change nothing either
        for p in (self.period(-3, -4), self.period(9, 8)):
            self.assertEqual(self.fit([0.4] * 2 + [0.1] * 2 + [0.1], now, [p]), (r, why))

    def test_over(self):
        now = R - pm.WEEK + timedelta(hours=2)
        rates = [0.9, 0.4, 0.4, 0.4, 0.4, 0.1, 0.1, 0.4]
        r, why = self.fit(rates, now, [self.period(2, 1)])
        self.assertAlmostEqual(self.week(r), 67.2, places=1)            # the four before, not the older 0.9
        self.assertAlmostEqual(r.week_total, 67.2, places=1)
        self.assertIn("2 week(s) left out, no measure of a normal week (promo)", why)
        self.assertNotIn("only", r.weeks_note)
        self.assertLess(self.week(self.fit(rates, now, [])[0]), 40)     # with them: too low a figure
        r, _ = self.fit([0.4, 0.4, 0.1, 0.1, 0.4], now, [self.period(2, 1)])
        self.assertIn("only 2 normal week(s) of 4", r.weeks_note)       # too few: used, and said

    def test_running(self):
        """Until its end all weeks, from then on the normal ones, by the rates alone (the use so far is no measure)."""
        now = R - pm.WEEK + timedelta(hours=24)
        end = R - timedelta(days=3)
        r, why = self.fit([0.4, 0.4, 0.4, 0.4, 0.1, 0.1, 0.1], now, [(R - 3 * pm.WEEK + timedelta(hours=1), end, "promo")])
        old, _ = self.fit([0.4, 0.4, 0.4, 0.4, 0.1, 0.1, 0.1], now, [])
        self.assertEqual(r.until, end)
        self.assertIsNone(r.after.week_total)
        self.assertAlmostEqual(pm.forecast_user(r, now, end), pm.forecast_user(old, now, end), places=6)
        self.assertAlmostEqual(pm.forecast_user(r, end, R), 72 * 0.4, places=1)
        self.assertAlmostEqual(pm.forecast_user(r, now, R), pm.forecast_user(r, now, end) + 72 * 0.4, places=1)
        self.assertGreater(pm.forecast_user(r, now, R), pm.forecast_user(old, now, R) + 10)
        r.design_week, r.after.design_week = 7.0, 14.0
        self.assertAlmostEqual(pm.forecast_design(r, end - timedelta(days=1), R), 1.0 + 6.0, places=6)
        self.assertIn("after it from 4 normal week(s)", why)
        self.assertIn("(promo)", why)

    def test_the_rest_of_the_week_it_ended_in(self):
        now = R - timedelta(days=2)
        r, why = self.fit([0.4, 0.4, 0.4, 0.4, 0.1, 0.1], now, [(R - 2 * pm.WEEK + timedelta(hours=1), now - timedelta(days=1), "promo")])
        self.assertIsNone(r.after)
        self.assertIsNone(r.week_total)
        self.assertIn("no weekly budget in a week that wasn't normal from its start", why)
        self.assertAlmostEqual(pm.forecast_user(r, now, R), 48 * 0.4, places=1)

    def test_a_period_later_in_the_open_week(self):
        """Still to come: the week's use so far counts for its budget as ever."""
        now = R - pm.WEEK + timedelta(hours=24)
        r, why = self.fit([0.4] * 5, now, [(R - timedelta(days=2), R - timedelta(days=1), "promo")])
        self.assertIsNotNone(r.week_total)
        self.assertNotIn("wasn't normal", why)

    def test_two_periods(self):
        now = R - pm.WEEK + timedelta(hours=2)
        two = [self.period(1, 1, "promo"), self.period(3, 3, "holiday")]
        r, _ = self.fit([0.4, 0.4, 0.4, 0.1, 0.4, 0.1, 0.4], now, two)
        self.assertAlmostEqual(self.week(r), 67.2, places=1)
        self.assertIn("2 week(s) left out", r.weeks_note)
        self.assertIn("promo", r.weeks_note)
        self.assertIn("holiday", r.weeks_note)
        # running ones that overlap or follow without a gap count as one
        a, h = now - timedelta(hours=1), timedelta(hours=1)
        self.assertEqual(pm.running_end([(now + h, now + 5 * h, "y"), (a, now + h, "x"), (now + 6 * h, now + 9 * h, "z")], now),
                         (now + 5 * h, ["x", "y"]))
        self.assertEqual(pm.running_end([(a, now, "x")], now), (None, []))

    def test_only_abnormal_weeks(self):
        """After it: no forecast, the straight line, said; during it: the running measure for both parts, said."""
        now = R - pm.WEEK + timedelta(hours=2)
        r, why = self.fit([0.1, 0.1, 0.1], now, [self.period(2, 1)])
        self.assertIsNone(r)
        self.assertIn("the straight line; 2 week(s) left out", why)
        self.assertIn("only 0 normal week(s) of 4", why)
        r, why = self.fit([0.1, 0.1, 0.1], now, [(R - 4 * pm.WEEK, R - timedelta(days=3), "promo")])
        self.assertIsNone(r.after)
        self.assertIn("there is no normal week to learn from yet", why)
        self.assertAlmostEqual(pm.forecast_user(r, R - timedelta(days=1), R), 2.4, places=1)

    def test_the_setting_reaches_the_gate_and_a_broken_one_stops_it(self):
        now = R - pm.WEEK + timedelta(hours=2)
        rows = self.weeks([0.4] * 4 + [0.1] * 3, now)
        u = {"weekly": {"percent": 0, "resets_at": R}, "session": {}}
        decide = lambda: pm.decide(u, now, rows=rows, msu=600.0, activity_known=True, fires=[])   # noqa: E731
        before = decide()
        a, b, why = self.period(2, 1)
        self.addCleanup(testenv.set_setting, "usage_abnormal_periods", None)
        testenv.set_setting("usage_abnormal_periods", [{"start": a.isoformat(), "end": b.isoformat(), "reason": why}])
        self.assertEqual(afclaude_config.abnormal_periods(), [(a, b, why)])
        d = decide()
        self.assertGreater(d["forecast"], before["forecast"] + 20)
        self.assertEqual((before["go"], d["go"]), (True, False))
        self.assertIn("2 week(s) left out, no measure of a normal week (promo)", d["reason"])
        testenv.put_raw("usage_abnormal_periods", [{"start": "soon"}])
        with self.assertRaisesRegex(ValueError, "usage_abnormal_periods is invalid"):
            decide()

    def test_profile_reads_further_back_and_refits_on_a_change(self):
        now = R - pm.WEEK + timedelta(hours=2)
        self.assertEqual(pm.fit_weeks(now, []), pm.FIT_CYCLES + 1)
        self.assertEqual(pm.fit_weeks(now, [self.period(30, 29), self.period(-2, -3)]), pm.FIT_CYCLES + 1)
        self.assertGreaterEqual(pm.fit_weeks(now, [self.period(2, 1)]), pm.FIT_CYCLES + 3)
        # the older one counts only because the newer one pushes the stretch back to it
        self.assertGreaterEqual(pm.fit_weeks(now, [self.period(7, 6), self.period(2, 1)]), pm.FIT_CYCLES + 5)
        periods, asked = [[]], []
        with mock.patch.dict(pm._PROFILE_CACHE, clear=True), mock.patch.object(pm.telemetry, "signature", return_value=("db", 1)), \
                mock.patch.object(afclaude_config, "abnormal_periods", side_effect=lambda: periods[0]), \
                mock.patch.object(pm, "fit_rows", side_effect=lambda at, weeks: asked.append(weeks) or self.weeks([0.4] * 4 + [0.1] * 3, at)):
            first = pm.profile(now=now, fires=[], runs=[])[0]
            periods[0] = [self.period(2, 1)]
            self.assertGreater(self.week(pm.profile(now=now, fires=[], runs=[])[0]), self.week(first) + 20)
        self.assertEqual(asked, [pm.fit_weeks(now, []), pm.fit_weeks(now, periods[0])])

    def test_the_model_error_leaves_them_out(self):
        now = R + timedelta(hours=1)
        lines = [json.dumps(r) for r in self.weeks([0.4, 0.4, 0.4, 0.4, 0.1])]
        with mock.patch.object(pm.telemetry, "lines", return_value=lines), mock.patch.object(pm, "run_rows", return_value=[]), \
                mock.patch.object(pm, "fire_times", return_value=[]), mock.patch.object(pm.schedule, "load", return_value=WIN), \
                mock.patch.object(afclaude_config, "abnormal_periods", return_value=[]) as periods:
            with_it = pm.score_model_error(now)["other"]
            periods.return_value = [self.period(0, 0)]
            got = pm.score_model_error(now)
        self.assertLess(with_it["bias"], -5)
        self.assertNotIn("left_out", with_it)
        for me in got.values():
            self.assertAlmostEqual(me["bias"], 0.0, places=1)
            self.assertEqual(me["left_out"], "1 week(s) left out, no measure of a normal week (promo)")
        self.assertEqual(got["other"]["n"], with_it["n"] - 14)

    def test_the_lines_say_it(self):
        now = R - pm.WEEK + timedelta(hours=2)
        with mock.patch.object(afclaude_config, "abnormal_periods", return_value=[self.period(2, 1)]), \
                mock.patch.object(pm, "stored_model_error", return_value=(dict(pm.error_stats([]), left_out="3 week(s) left out"),) * 2):
            ti = pm.threshold_info(self.weeks([0.4] * 4 + [0.1] * 3, now), [], now, runs=[])
        self.assertIn("2 week(s) left out", ti["forecast"]["weeks_note"])
        txt = "\n".join(pm.threshold_lines(ti))
        self.assertIn("AFClaude's usage (D-308); 2 week(s) left out, no measure of a normal week (promo)", txt)
        self.assertRegex(txt, "model error: .*; 3 week")


class NextRun(unittest.TestCase):
    """pacing.next_run_core(): when the next run takes place (D-166)."""
    NOW = SUN - timedelta(hours=2)                                   # Sun 21:00 Berlin, before the window

    def nr(self, w, now=None, fc=None, lm="auto", current=None, ratio=0.125, **kw):
        return pm.next_run_core(w, R, now or self.NOW, ratio, fc, "auto", lm, WIN, current, **kw)

    def test_tonight_passes(self):
        d = self.nr(30, fc=flat_fc(0.1))                             # no more usage: 30 + 12.5 + 9.2 = 51.7
        self.assertEqual((d["kind"], d["at"], d["label"]), ("night", SUN, "night window"))
        self.assertIn("≤ 87.5%", d["reason"])
        self.assertAlmostEqual(d["predicted_end"], 30 + 12.5 + 0.1 * 92)
        e = d["expected"]                                            # with the forecast until the start: +0.2
        self.assertEqual((e["kind"], e["at"]), ("night", SUN))
        self.assertAlmostEqual(e["predicted_end"], 30 + 0.1 * 2 + 12.5 + 0.1 * 92)

    def test_no_more_usage_vs_forecast(self):
        """D-200: the primary result keeps the weekly % at each start = now; the gate there still
        adds run_cost + the forecast from the start to the reset. "expected" adds the forecast
        until the start, too."""
        d = self.nr(30, fc=flat_fc(0.5))                 # Sun 23:00 30+12.5+46 > 87.5; Mon 04:00 30+12.5+43.5 <=
        self.assertEqual((d["kind"], d["at"]), ("night", SUN + timedelta(hours=5)))
        self.assertAlmostEqual(d["predicted_end"], 30 + 12.5 + 0.5 * 87)
        e = d["expected"]                                            # 89.5 > 87.5 every night: last stretch
        self.assertEqual((e["kind"], e["at"]), ("last_stretch", R - timedelta(hours=10)))   # w at Thu 09:00 = 72
        self.assertEqual(e["last_stretch_at"], e["at"])
        self.assertIn("> 87.5%", e["reason"])
        self.assertIn("last stretch Thu 09:00", e["reason"])

    def test_no_night_passes_last_stretch(self):
        d = self.nr(80, fc=flat_fc(0.5))                             # 80 + 12.5 > 87.5 every night
        self.assertEqual((d["kind"], d["at"]), ("last_stretch", R - timedelta(hours=10)))   # from w now: 2 windows
        self.assertEqual(d["last_stretch_at"], d["at"])
        self.assertIn("last stretch Thu 09:00", d["reason"])
        self.assertEqual(d["expected"]["kind"], "after_reset")      # forecast to be used up before the stretch

    def test_last_stretch_length(self):
        d = self.nr(90, fc=flat_fc(0.05))                            # from w now = 90: one session window
        self.assertEqual((d["kind"], d["at"]), ("last_stretch", R - timedelta(hours=5)))
        self.assertIn("last stretch Thu 14:00", d["reason"])
        e = self.nr(50, fc=flat_fc(0.5))["expected"]                 # w at the stretch ~ 92-95: one window
        self.assertEqual((e["kind"], e["at"]), ("last_stretch", R - timedelta(hours=5)))
        self.assertIn("last stretch Thu 14:00", e["reason"])

    def test_straight_line_walks_the_nights(self):
        d = self.nr(40)                                              # Sun: 52.5 > 44.8; Mon: <= 57.3
        self.assertEqual((d["kind"], d["at"]), ("night", SUN + timedelta(days=1)))
        self.assertIn("straight line", d["reason"])
        self.assertEqual(d["expected"]["at"], d["at"])               # no forecast: both the same

    def test_session_window_rest(self):
        d = self.nr(30, fc=flat_fc(0.1), session_pct=60, session_resets_at=SUN + timedelta(hours=1))
        self.assertAlmostEqual(d["predicted_end"], 30 + 0.125 * 40 + 0.1 * 92)   # the rest of the live window
        d = self.nr(30, fc=flat_fc(0.1), session_pct=60, session_resets_at=SUN + timedelta(seconds=0.4))
        self.assertAlmostEqual(d["predicted_end"], 30 + 12.5 + 0.1 * 92)         # resets at the start: full

    def test_current_decision(self):
        go = core(30, SUN, fc=flat_fc(0.1))
        self.assertTrue(go["go"])
        d = self.nr(30, now=SUN, fc=flat_fc(0.1), current=go)
        self.assertEqual((d["kind"], d["at"]), ("now", SUN))
        self.assertEqual((d["expected"]["kind"], d["expected"]["at"]), ("now", SUN))
        held = core(30, SUN + timedelta(minutes=5), msu=10.0, fc=flat_fc(0.1))
        self.assertTrue(held["postpone"])
        d = self.nr(30, now=SUN + timedelta(minutes=5), fc=flat_fc(0.1), current=held)
        self.assertEqual((d["kind"], d["at"], d["label"]), ("postponed", held["recheck_at"], "postponed after activity"))
        self.assertIn("user active", d["reason"])
        guard = core(30, SUN, fc=flat_fc(0.1), s_pct=90, s_reset=SUN + timedelta(hours=2))
        d = self.nr(30, now=SUN, fc=flat_fc(0.1), current=guard)
        self.assertEqual((d["kind"], d["label"]), ("postponed", "postponed (session guard)"))
        # a passing gate outside the window is not "now": the run starts at the window start
        day = core(30, SUN - timedelta(hours=8), fc=flat_fc(0.1))
        self.assertEqual(self.nr(30, now=SUN - timedelta(hours=8), fc=flat_fc(0.1), current=day)["kind"], "night")

    def test_in_the_last_stretch(self):
        t = R - timedelta(hours=2)
        self.assertEqual(self.nr(90, now=t)["kind"], "last_stretch")
        self.assertEqual(self.nr(90, now=t)["at"], t)
        self.assertEqual(self.nr(90, now=t, current=core(90, t))["kind"], "now")

    def test_last_stretch_slot_already_ran(self):
        """D-204: a slot whose run already happened (ended at a limit or not) is not "now": the
        next slot start, or after the reset once the final slot ran; a run going is still "now"."""
        t = R - timedelta(hours=7)                                      # slot 2 of a 10 h stretch
        cur = core(70, t)
        self.assertEqual(self.nr(70, now=t, current=cur)["kind"], "now")             # slot start due
        d = self.nr(70, now=t, current=cur, slot_next=R - timedelta(hours=5))
        self.assertEqual((d["kind"], d["at"]), ("last_stretch", R - timedelta(hours=5)))
        self.assertIn("D-204", d["reason"])
        d = self.nr(70, now=R - timedelta(hours=2), current=core(70, R - timedelta(hours=2)), slot_next=False)
        self.assertEqual((d["kind"], d["at"]), ("after_reset", schedule.next_window_start(R, WIN)))
        self.assertEqual(self.nr(70, now=t, current=cur, slot_next=R - timedelta(hours=5), active=t)["kind"],
                         "now")

    def test_last_stretch_pending_top_up(self):
        """D-368/D-224: after a slot's run stopped, a pending top-up shows as a last-stretch start (never
        "running") before the next slot start; a run going is still "now"; none pending: as before."""
        t = R - timedelta(hours=7)
        cur = core(70, t)
        nxt = R - timedelta(hours=5)
        at = t + timedelta(minutes=20)
        d = self.nr(70, now=t, current=cur, slot_next=nxt, topup_at=at)
        self.assertEqual((d["kind"], d["at"]), ("last_stretch", at))
        self.assertIn("top-up", d["reason"])
        self.assertIn("next slot start", d["reason"])
        d = self.nr(70, now=t, current=cur, slot_next=nxt, topup_at=t - timedelta(minutes=5))   # gap passed
        self.assertEqual((d["kind"], d["at"]), ("last_stretch", t))
        d = self.nr(70, now=t, current=cur, slot_next=False, topup_at=at)                      # the final slot
        self.assertEqual((d["kind"], d["at"]), ("last_stretch", at))
        self.assertIn("first session-window start after the reset", d["reason"])
        self.assertEqual(self.nr(70, now=t, current=cur, slot_next=nxt, topup_at=at, active=t)["kind"], "now")
        self.assertEqual(self.nr(70, now=t, current=cur, slot_next=nxt)["at"], nxt)            # none pending

    def test_after_the_reset(self):
        thu = schedule.next_window_start(R, WIN)                            # Thu 23:00, the first night after
        d = self.nr(80, fc=flat_fc(0.5), lm=0)                        # last stretch off, no night passes
        self.assertEqual((d["kind"], d["at"]), ("after_reset", thu))
        self.assertIsNone(d["last_stretch_at"])
        self.assertEqual(self.nr(100)["kind"], "after_reset")
        d = self.nr(80, fc=flat_fc(0.5), lm=0)["expected"]
        self.assertEqual((d["kind"], d["at"]), ("after_reset", thu))
        d = self.nr(40, fc=flat_fc(1.0))                              # the user is forecast to use it all up
        self.assertEqual((d["expected"]["kind"], d["expected"]["at"]), ("after_reset", thu))
        self.assertEqual((d["kind"], d["at"]), ("night", SUN + timedelta(days=3)))   # without more use: Wed

    def test_unknown(self):
        self.assertEqual(self.nr(None)["kind"], "unknown")
        self.assertEqual(pm.next_run_core(30, R, R + timedelta(minutes=1), sched=WIN)["kind"], "unknown")

    def test_wrapper(self):
        u = {"weekly": {"percent": 10, "resets_at": R}}
        d = pm.next_run(u, SUN - timedelta(hours=10), rows=[], fires=[])   # no data: straight line, ratio 0.2
        self.assertEqual((d["kind"], d["at"]), ("night", SUN))
        self.assertIn("straight line", d["reason"])


class SessionStarts(unittest.TestCase):
    """D-202: the gate is checked at each session-window start of the night (23:00, 04:00);
    pacing uses schedule.py (test_schedule.py has the full window tests)."""

    def test_starts_and_dst(self):
        for night, starts in [
            ("2026-10-04T21:00:00Z", ["2026-10-04T21:00:00Z", "2026-10-05T02:00:00Z"]),   # CEST
            ("2026-10-24T21:00:00Z", ["2026-10-24T21:00:00Z", "2026-10-25T02:00:00Z"]),   # DST end: 03:00 CET
            ("2027-03-27T22:00:00Z", ["2027-03-27T22:00:00Z", "2027-03-28T03:00:00Z"]),   # DST start: 05:00 CEST
        ]:
            w = schedule.current_window(Z(night), WIN)
            self.assertEqual(schedule.session_starts(w), [Z(s) for s in starts])
            self.assertEqual(schedule.session_starts(w)[-1] + timedelta(hours=5), w.end)   # N x 5 h absolute
        one = schedule.current_window(SUN, schedule.Config.every_day("23:00", 1))
        self.assertEqual(len(schedule.session_starts(one)), 1)
        three = schedule.current_window(SUN, schedule.Config.every_day("21:00", 3))
        self.assertEqual(len(schedule.session_starts(three)), 3)

    def test_latest_next_and_deadline(self):
        s2 = SUN + timedelta(hours=5)
        self.assertEqual(schedule.latest_session_start(SUN + timedelta(hours=2), WIN), SUN)
        self.assertEqual(schedule.latest_session_start(s2 + timedelta(hours=4), WIN), s2)       # 08:00
        self.assertIsNone(schedule.latest_session_start(SUN - timedelta(hours=1), WIN))         # 22:00: outside
        self.assertEqual(schedule.next_session_start(SUN - timedelta(hours=1), WIN), SUN)
        self.assertEqual(schedule.next_session_start(SUN, WIN), s2)                             # strictly after
        self.assertEqual(schedule.next_session_start(s2 + timedelta(hours=4, minutes=18), WIN),
                         SUN + timedelta(days=1))                                               # 08:18 -> 23:00
        self.assertEqual(schedule.postpone_deadline(SUN, WIN), s2)
        self.assertEqual(schedule.postpone_deadline(s2, WIN), s2)                               # the last: none
        fall = Z("2026-10-24T21:00:00Z")
        self.assertEqual(schedule.next_session_start(fall, WIN), Z("2026-10-25T02:00:00Z"))     # 03:00 CET
        self.assertEqual(schedule.next_session_start(Z("2026-10-25T02:00:00Z"), WIN), Z("2026-10-25T22:00:00Z"))


class NextRunSessionStarts(unittest.TestCase):
    """D-202: next_run reports only what the runner does: 'now' only while a run is going, in the
    last stretch, or at a due session-window start that passes; else the next session-window start."""
    S2 = SUN + timedelta(hours=5)                                    # Mon 04:00

    def nr(self, w, now, current=None, fc=None, **kw):
        return pm.next_run_core(w, R, now, 0.125, fc or flat_fc(0.1), "auto", "auto", WIN, current, **kw)

    def test_no_now_between_starts(self):
        """The 08:18 case: the gate passes, but the runner only checks at 23:00 / 04:00."""
        now = self.S2 + timedelta(hours=4, minutes=18)
        cur = core(30, now, fc=flat_fc(0.1))
        self.assertTrue(cur["go"], cur["reason"])
        d = self.nr(30, now, cur)
        self.assertEqual((d["kind"], d["at"]), ("night", SUN + timedelta(days=1)))
        self.assertEqual((d["expected"]["kind"], d["expected"]["at"]), ("night", SUN + timedelta(days=1)))
        mid = SUN + timedelta(hours=2, minutes=30)                   # 01:30, nothing running
        d = self.nr(30, mid, core(30, mid, fc=flat_fc(0.1)))
        self.assertEqual((d["kind"], d["at"]), ("night", self.S2))   # the 04:00 start

    def test_now_at_a_due_start_or_while_running(self):
        for t in (SUN + timedelta(minutes=5), self.S2 + timedelta(minutes=5)):
            d = self.nr(30, t, core(30, t, fc=flat_fc(0.1)))
            self.assertEqual((d["kind"], d["at"]), ("now", t))
            self.assertIn("session-window start", d["reason"])
        later = self.S2 + timedelta(hours=1, minutes=30)               # 05:30
        d = self.nr(30, later, core(30, later, fc=flat_fc(0.1)), active=self.S2)
        self.assertEqual(d["kind"], "now")
        self.assertIn("a run is going (started Mon 04:00)", d["reason"])
        # a failing gate at the start: hold until the start where it passes (not "now")
        held = core(80, SUN + timedelta(minutes=5), fc=flat_fc(0.1))
        self.assertFalse(held["go"])
        self.assertNotEqual(self.nr(80, SUN + timedelta(minutes=5), held)["kind"], "now")

    def test_postponed_start_and_the_deadline(self):
        t = SUN + timedelta(minutes=5)
        cur = core(30, t, msu=20.0, fc=flat_fc(0.1))                 # postponed to 23:45
        d = self.nr(30, t, cur)
        self.assertEqual((d["kind"], d["at"]), ("postponed", SUN + timedelta(minutes=45)))
        self.assertEqual(self.nr(30, t, cur, deferred=False)["kind"], "night")   # the runner has none
        self.assertEqual(self.nr(30, t, cur, deferred=False)["at"], self.S2)
        # a recheck that lands after the next start (04:10) is skipped: the 04:00 start decides
        late = self.S2 - timedelta(minutes=50)                       # 03:10, user active 0 min ago
        cur = core(30, late, msu=0.0, P={"idle_min": 60.0}, fc=flat_fc(0.1))
        self.assertGreaterEqual(cur["recheck_at"], self.S2)
        self.assertEqual((self.nr(30, late, cur)["kind"], self.nr(30, late, cur)["at"]), ("night", self.S2))
        # at the last start (04:00) a postponement skips to the next night (the run would pass 09:00)
        t2 = self.S2 + timedelta(minutes=5)
        cur = core(30, t2, msu=20.0, fc=flat_fc(0.1))
        self.assertTrue(cur["postpone"])
        d = self.nr(30, t2, cur)
        self.assertEqual((d["kind"], d["at"]), ("night", SUN + timedelta(days=1)))
        # the runner's pending postponed start whose recheck has come: it fires now
        t3 = SUN + timedelta(hours=1)
        d = self.nr(30, t3, core(30, t3, fc=flat_fc(0.1)), deferred=SUN + timedelta(minutes=45))
        self.assertEqual(d["kind"], "now")
        self.assertIn("postponed session-window start", d["reason"])

    def test_walk_over_a_dst_night(self):
        """Sat 24.10. 23:00 CEST fails, Sun 25.10. 03:00 CET (5 h later: N x 5 h absolute, D-148) passes."""
        reset = Z("2026-10-29T17:00:00Z")
        now = Z("2026-10-24T18:00:00Z")
        d = pm.next_run_core(19, reset, now, 0.125, flat_fc(0.5), "auto", "auto", WIN, None)
        self.assertEqual((d["kind"], d["at"]), ("night", Z("2026-10-25T02:00:00Z")))
        self.assertAlmostEqual(d["predicted_end"], 19 + 12.5 + 0.5 * 111)


class OneNumber(unittest.TestCase):
    def test_reason_and_text(self):
        for w, t, fc in ((30, SUN, flat_fc(0.1)), (90, R - timedelta(hours=2), None)):
            d = core(w, t, fc=fc)
            self.assertIn(f"budget for this run +{d['headroom']:.1f}%", d["reason"])
            self.assertIn(f"+{d['headroom']:.1f} weekly %", pm.budget_text(d, w))


class Params(unittest.TestCase):
    """The yield / guard parameters are DB settings (pacing_*; they were data/user_model.json
    overrides until phase 2a)."""
    def tearDown(self):
        testenv.clear_settings()

    def test_defaults_agree_with_the_registry(self):
        import actions
        self.assertNotIn("forecast_margin", pm.DEFAULTS)            # retired: the threshold is the only spare
        self.assertEqual({k: actions.SETTINGS["pacing_" + k].default() for k in pm.DEFAULTS}, pm.DEFAULTS)
        self.assertEqual(pm.load_params(), (pm.DEFAULTS, "settings"))
        self.assertEqual(actions.SETTINGS["last_stretch_target_pct"].default(), pm.LAST_STRETCH_TARGET)   # D-368

    def test_db_values_are_used(self):
        testenv.setcfg(pacing_idle_min=30, pacing_last_mile_yield=False, pacing_session_cap=70)
        P, src = pm.load_params()
        self.assertEqual((P["idle_min"], P["last_mile_yield"], P["session_cap"], P["min_gap"], src),
                         (30.0, False, 70.0, 1.0, "settings"))
        u = {"weekly": {"percent": 15, "resets_at": R}, "session": {"percent": 0, "resets_at": None}}
        d = pm.decide(u, SUN, rows=[row(SUN, 15)], fires=[], msu=45.0, activity_known=True)
        self.assertFalse(d["user_active"])                          # 45 min idle >= the setting's 30
        testenv.put_raw("pacing_idle_min", -5)                      # an invalid row: the code default
        self.assertEqual(pm.load_params()[0]["idle_min"], 60.0)


class Config(unittest.TestCase):
    """The settings pacing reads through afclaude_config (DB value, else the code default; a
    saved value that fails its check counts as the default)."""
    def tearDown(self):
        testenv.clear_settings()

    def test_last_mile_setting(self):
        self.assertEqual(afclaude_config.last_mile_setting(), "auto")
        testenv.setcfg(last_mile_hours=3)
        self.assertEqual(afclaude_config.last_mile_setting(), 3.0)
        testenv.setcfg(last_mile_hours=0)
        self.assertEqual(afclaude_config.last_mile_setting(), 0.0)
        for bad in ("soon", True, -1):
            testenv.put_raw("last_mile_hours", bad)
            self.assertEqual(afclaude_config.last_mile_setting(), "auto", bad)

    def test_reserve_threshold_setting(self):
        rt = afclaude_config.reserve_threshold_setting
        self.assertEqual(rt(), ("auto", "dynamic"))
        testenv.setcfg(reserve_threshold=88)
        self.assertEqual(rt(), (88.0, "override"))
        testenv.setcfg(reserve_threshold="auto")
        self.assertEqual(rt(), ("auto", "dynamic"))
        for bad in (40, 100, "90", True):
            testenv.put_raw("reserve_threshold", bad)
            self.assertEqual(rt(), ("auto", "dynamic"), bad)

    def test_decide_honours_the_override(self):
        u = {"weekly": {"percent": 15, "resets_at": R}, "session": {"percent": 0, "resets_at": None}}
        args = dict(params=(dict(pm.DEFAULTS), "t"), rows=[row(SUN, 15)], fires=[], msu=600.0,
                    activity_known=True)
        d = pm.decide(u, SUN, **args)
        self.assertEqual((d["threshold"], d["threshold_source"]), (80.0, d["threshold_source"]))   # ratio 0.2
        self.assertIn("dynamic", d["threshold_source"])
        testenv.setcfg(reserve_threshold=95)
        d = pm.decide(u, SUN, **args)
        self.assertEqual((d["threshold"], d["threshold_source"]), (95.0, "override"))

    def test_usage_model_switch(self):
        self.assertEqual(afclaude_config.usage_model(), "pacing")
        testenv.setcfg(usage_model="linear")
        self.assertEqual(afclaude_config.usage_model(), "linear")
        for old in ("reserve", "budget", "nonsense"):
            testenv.put_raw("usage_model", old)
            self.assertEqual(afclaude_config.usage_model(), "pacing")


class ProfileCache(unittest.TestCase):
    """A review fix (usage review 2026-10-17 F5): the cached forecast is fitted again when the samples change and hourly."""
    def test_new_samples_and_a_new_hour_refit(self):
        sig = [("db", 1)]
        fits = []
        now = datetime(2026, 10, 17, 10, 15, tzinfo=timezone.utc)
        with mock.patch.dict(pm._PROFILE_CACHE, clear=True), \
                mock.patch.object(pm.telemetry, "signature", side_effect=lambda _f: sig[0]), \
                mock.patch.object(pm, "fit_rows", return_value=[]), mock.patch.object(pm, "fire_times", return_value=[]), \
                mock.patch.object(pm, "predictor_params", return_value=(dict(pm.DEFAULTS), "")), \
                mock.patch.object(pm, "fit_profile", side_effect=lambda *a: fits.append(a) or (len(fits), "")):
            call = lambda at: pm.profile(now=at, runs=[])[0]
            self.assertEqual((call(now), call(now + timedelta(minutes=30))), (1, 1))
            self.assertEqual(call(now + timedelta(minutes=50)), 2)
            sig[0] = ("db", 2)
            self.assertEqual(call(now + timedelta(minutes=50)), 3)


class WeekGoal(unittest.TestCase):
    """The week full by a set date (D-681, D-682; docs/full_by_date_design.md §6, the cases by number): goal Sun 24:00,
    a full session = 12% (auto threshold 88), the reset R = Thu 19:00."""
    GOAL = Z("2026-10-04T22:00:00Z")
    FRI = Z("2026-10-02T21:00:00Z")               # Fri 23:00, a window start
    TUE = Z("2026-10-06T21:00:00Z")               # Tue 23:00, after the goal

    def aim(self, now, reserve=0.0):
        g = week_goal.Goal(self.GOAL, "promo_ends", reserve, "pct", R, self.FRI - timedelta(hours=1))
        return week_goal.resolve(g, R, now, 0.12, 99.0)

    def core(self, w, now, reserve=0.0, fc=None, thr="auto", lm="auto", aim=True):
        return pm.decide_core(w, R, now, 600.0, None, None, None, True, 0.12, lm, WIN, thr, fc,
                              aim=self.aim(now, reserve) if aim else None)

    def next(self, w, now, reserve=0.0, fc=None, lm="auto", thr="auto", **kw):
        return pm.next_run_core(w, R, now, 0.12, fc, thr, lm, WIN, aim=self.aim(now, reserve), **kw)

    def test_case_5_the_forecast_runs_to_the_goal(self):
        fc = lambda a, b: 12.0 if b <= self.GOAL else 35.0   # noqa: E731
        d = self.core(60, self.FRI, fc=fc)
        self.assertEqual((d["go"], d["predicted_end"], d["phase"]), (True, 84.0, "before"), d["reason"])
        self.assertIn("until the goal", d["reason"])
        d = self.core(60, self.FRI, fc=fc, aim=False)
        self.assertEqual((d["go"], d["predicted_end"]), (False, 107.0))
        self.assertNotIn("phase", d)

    def test_case_6_the_reserve_shortens_the_last_stretch(self):
        d = self.core(80, self.GOAL - timedelta(hours=3), 10.0)
        self.assertEqual((d["mode"], d["last_mile_h"], d["target"], d["headroom"]), ("last_mile", 5.0, 90.0, 10.0))
        self.assertTrue(d["go"], d["reason"])
        self.assertIn("before the goal", d["reason"])
        self.assertEqual(self.core(80, self.GOAL - timedelta(hours=6), 10.0)["mode"], "night")
        self.assertEqual(self.core(80, self.GOAL - timedelta(hours=6))["mode"], "last_mile")      # no reserve: 2 windows

    def test_cases_3_and_4_at_the_top_nothing_runs_until_the_reset(self):
        for w, reserve in ((80, 30.0), (92, 10.0)):
            for now in (self.FRI, self.GOAL - timedelta(hours=1), self.TUE, R - timedelta(hours=1)):
                d = self.core(w, now, reserve)
                self.assertEqual((d["go"], d["headroom"], d["recheck_at"]), (False, 0.0, R), d["reason"])
                self.assertEqual(self.next(w, now, reserve, current=d)["kind"], "after_reset")

    def test_case_14_after_the_goal_the_reserve_stays(self):
        d = self.core(80, self.TUE, 10.0)
        self.assertEqual((d["go"], d["threshold"], d["phase"]), (False, 78.0, "after"))
        self.assertIn("less the 10.0% reserve", d["reason"])
        d = self.core(60, self.TUE, 10.0, fc=lambda a, b: 5.0)
        self.assertEqual((d["go"], d["predicted_end"], d["threshold"]), (True, 77.0, 78.0))
        d = self.core(86, self.TUE, 10.0, fc=lambda a, b: -6.0, thr=99)      # a high threshold: still never above the top
        self.assertEqual((d["run_cost"], d["target"]), (4.0, 90.0))
        d = self.core(80, R - timedelta(hours=2), 10.0)                      # the last stretch before the reset
        self.assertEqual((d["mode"], d["target"], d["aim"]), ("last_mile", 90.0, R))

    def test_the_straight_line_ends_at_the_goal(self):
        d = self.core(30, self.FRI)              # no forecast; the night ends Sat 09:00: 86 of the 149 h to the goal
        start = R - pm.WEEK
        frac = (self.FRI + timedelta(hours=10) - start) / (self.GOAL - start)
        self.assertIn(f"= {88 * frac:.1f}%", d["reason"])

    def test_the_next_run(self):
        n = self.next(95, self.FRI, fc=flat_fc())
        self.assertEqual((n["kind"], n["at"]), ("last_stretch", self.GOAL - timedelta(hours=5)))
        n = self.next(80, self.FRI, fc=flat_fc(), lm=0)          # no last stretch: on to the nights after the goal
        self.assertEqual(n["kind"], "after_reset", n["reason"])
        fc = lambda a, b: 30.0 if a < self.GOAL else 0.0   # noqa: E731
        n = self.next(70, self.FRI, fc=fc, lm=0)
        self.assertEqual((n["kind"], n["at"]), ("night", Z("2026-10-05T02:00:00Z")), n["reason"])    # Mon 04:00

    def test_the_goal_s_last_slot_has_run(self):
        now = self.GOAL - timedelta(hours=1)
        n = self.next(80, now, slot_next=False, current=self.core(80, now))
        self.assertEqual((n["kind"], n["at"]), ("last_stretch", R - timedelta(hours=10)), n["reason"])
        n = self.next(60, now, slot_next=False, current=self.core(60, now), fc=flat_fc(0.0))
        self.assertEqual((n["kind"], n["at"]), ("night", Z("2026-10-05T02:00:00Z")), n["reason"])

    def test_the_forecast_is_scored_to_the_goal(self):
        d = self.core(60, self.FRI, fc=flat_fc())
        with tempfile.TemporaryDirectory() as td:
            log = os.path.join(td, "f.jsonl")
            self.assertTrue(pm.record_forecast(d, R, log))
            with open(log) as fh:
                self.assertEqual(Z(json.loads(fh.read())["until"]), self.GOAL)
            rows = [row(self.FRI + timedelta(hours=k), 60 + k * 0.1) for k in range(0, 140)]
            e = pm.forecast_errors(rows, [], R + timedelta(hours=1), log, runs=[])[0]
        self.assertAlmostEqual(e["actual"], 4.9, places=1)        # 49 h to the goal, not 142 h to the reset
        self.assertAlmostEqual(e["forecast"], 9.8, places=1)

    def test_the_shown_threshold(self):
        t = {"active": 78.0, "source": "dynamic", "dynamic_default": 88.0, "dynamic_default_sd": None, "reserve": 10.0,
             "phase": "after"}
        ti = {"ratio": {"value": 0.12, "spread": None, "n": 1, "source": "x"}, "full_session_cost": {"value": 12, "sd": None},
              "model_error": {"n": 0, "status": "x", "note": "x"}, "predicted_end_sd": None, "threshold": t}
        self.assertIn("lowered by the 10% kept free", pm.threshold_lines(ti)[-1])


if __name__ == "__main__":
    unittest.main()
