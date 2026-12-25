#!/usr/bin/env python3
"""Offline tests for the fill-up run (D-212): fillup.py (pure) and keepalive's fill-up pass."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic DB / data dir)
import fillup  # noqa: E402
import keepalive as ka  # noqa: E402
import run_metrics  # noqa: E402

UTC = timezone.utc
RESET = datetime(2026, 10, 8, 2, 0, tzinfo=UTC)          # 04:00 Berlin: the 23:00 run's session reset
FIRE_AT = RESET - timedelta(hours=5) + timedelta(seconds=40)


def rows(*rates):
    return [{"start": (RESET - timedelta(days=30 - i)).isoformat(), "rate_pct_per_h": r} for i, r in enumerate(rates)]


def handled(**extra):
    h = {"window-start-2026-10-08": {"at": FIRE_AT.isoformat(), "result": "continued-in-place",
                                     "reason": "window start, CONTINUE: ...; budget for this run +14.0% (...)",
                                     "usage": {"weekly": {"percent": 40.0}}}}
    h.update(extra)
    return h


def decide(**kw):
    base = dict(now=RESET - timedelta(minutes=5), session_pct=95.0, session_reset=RESET, weekly_pct=53.0,
                handled=handled(), rows=rows(60, 70, 50), ratio=0.14, enabled=True, factor=1.1, paused=False,
                run_active=False, limit_hit=False, in_night=True, in_last_stretch=False, next_start=None,
                user_active=False, user_recheck=None, budget_fallback=lambda: None)
    base.update(kw)
    return fillup.decide(**base)


class Computation(unittest.TestCase):
    def test_rate_median_of_recent_runs(self):
        self.assertEqual(fillup.fill_rate(rows(60, 70, 50))[0], 60.0)
        r, src = fillup.fill_rate(rows(*([10] * 5 + [100] * 10)))     # only the last 10 count
        self.assertEqual(r, 100.0)
        self.assertIn("10 runs", src)

    def test_the_owners_chat_runs_dont_set_the_rate(self):
        """D-417: their pace is the owner's messages (docs/chat_run_plan.md step 3)."""
        self.assertEqual(fillup.fill_rate(rows(60, 70, 50) + [dict(r, kind="chat") for r in rows(5, 5, 5)])[0], 60.0)

    def test_rate_leaves_sprint_runs_out(self):
        sprint = {"kind": "sprint", "rate_pct_per_h": 10.0, "start": "2027-01-01T00:00:00+00:00"}
        self.assertEqual(fillup.fill_rate(rows(60, 70, 50) + [sprint])[0], 60.0)
        self.assertEqual(fillup.fill_rate([sprint])[0], fillup.DEFAULT_RATE)

    def test_rate_fallback(self):
        self.assertEqual(fillup.fill_rate([])[0], fillup.DEFAULT_RATE)
        self.assertEqual(fillup.fill_rate([{"rate_pct_per_h": None}, "junk"])[0], fillup.DEFAULT_RATE)

    def test_formula_with_factor(self):
        # 5% at 60 %/h = 5 min; x 1.1 = 5.5 min before the reset
        self.assertEqual(fillup.start_time(RESET, 5, 60, 1.1), RESET - timedelta(minutes=5.5))
        self.assertEqual(fillup.start_time(RESET, 5, 60, 2.0), RESET - timedelta(minutes=10))
        p = fillup.plan(RESET, 95, rows(60), 1.1, 0.14)
        self.assertAlmostEqual(p["cost"], 0.7)
        self.assertAlmostEqual(p["time_min"], 5.0)

    def test_run_budget(self):
        self.assertEqual(fillup.run_budget({"budget_pct": 3.5}), 3.5)
        self.assertEqual(fillup.run_budget({"reason": "x; budget for this run +14.0% (y)"}), 14.0)
        self.assertIsNone(fillup.run_budget({"reason": "nothing"}))


def traj(*points, **kw):
    """A run row with a trajectory of (minute, session %)."""
    return dict({"kind": "window-start", "start": RESET.isoformat(), "session_start_pct": None,
                 "trajectory": [[m, p, 50.0] for m, p in points]}, **kw)


def steady(rate, minutes=120, step=5, **kw):
    return traj(*((m, rate * m / 60) for m in range(0, minutes + 1, step)), **kw)


class BusyRate(unittest.TestCase):
    """How fast a window fills while many workers run: the best 60 minutes of a run, not its whole average."""

    def test_best_hour_of_a_run_with_pauses(self):
        r = traj(*((m, 0) for m in range(0, 60, 5)), *((m, (m - 60) * 0.8) for m in range(60, 121, 5)),
                 *((m, 48 + (m - 120) * 0.1) for m in range(125, 240, 5)))
        self.assertAlmostEqual(fillup.best_hour(r), 48.0)

    def test_the_window_may_start_between_two_readings(self):
        # the best hour ends at a reading (70) and starts between two (10)
        self.assertAlmostEqual(fillup.best_hour(traj((0, 0), (20, 10), (40, 30), (60, 50), (70, 65), (90, 65))), 60.0)

    def test_too_short_or_too_few_readings(self):
        self.assertIsNone(fillup.best_hour(steady(40, minutes=45)))
        self.assertIsNone(fillup.best_hour(traj((0, 0), (40, 30), (80, 60))))
        self.assertIsNone(fillup.best_hour(traj()))
        self.assertAlmostEqual(fillup.best_hour(steady(40, minutes=55)), 40.0)      # its own 55 minutes
        self.assertAlmostEqual(fillup.best_hour(steady(40, minutes=75, step=15)), 40.0)     # the sampler's readings alone

    def test_the_start_value_counts(self):
        self.assertAlmostEqual(fillup.best_hour(traj((20, 20), (40, 30), (60, 40), session_start_pct=5.0)), 35.0)

    def test_broken_trajectories(self):
        for t in (None, "x", {}, [None, 3, [], [1], ["a", 2], [5, None], [True, True]]):
            self.assertIsNone(fillup.best_hour({"trajectory": t}))
            self.assertIsNone(fillup.best_hour({"trajectory": t, "resumed": t}))
        self.assertIsNone(fillup.best_hour({}))
        r = steady(30)
        r["trajectory"] = [None, ["x", 1, 2], [-3, 90, 1]] + r["trajectory"][::-1]      # junk, before the start, out of order
        self.assertAlmostEqual(fillup.best_hour(r), 30.0)

    def test_a_reset_or_a_drop_is_never_counted_across(self):
        up = [(m, 40 + m / 2) for m in range(0, 31, 5)]                                 # 30 min, then a new window
        self.assertIsNone(fillup.best_hour(traj(*up, *((m, m - 35) for m in range(35, 66, 5)))))
        self.assertAlmostEqual(fillup.best_hour(traj(*up, *((m, (m - 35) / 2) for m in range(35, 126, 5)))), 30.0)

    def test_resumed_work_counts_in_parts_of_its_own(self):
        more = [[m, (m - 200) * 0.75, 50.0] for m in range(200, 281, 5)]
        self.assertAlmostEqual(fillup.best_hour(steady(10, minutes=60, resumed=[more])), 45.0)
        self.assertAlmostEqual(fillup.best_hour(steady(10, minutes=60, resumed=[more[:8], more[8:]])), 10.0)

    def test_median_of_the_last_usable_runs(self):
        day = [(RESET + timedelta(days=i)).isoformat() for i in range(20)]
        runs = [steady(90, start=day[i]) for i in range(5)] + [steady(20 + i, start=day[5 + i]) for i in range(10)]
        short = [steady(80, minutes=20, start=day[16]), traj((0, 5), (30, 5), (60, 5), (90, 5), start=day[17]), "junk"]
        self.assertEqual(fillup.busy_rate(list(reversed(runs + short))), (24.5, 10))
        self.assertEqual(fillup.busy_rate([]), (None, 0))
        # by the time, whatever the offset: 23:30Z is later than 00:10+02:00 of the next day
        self.assertAlmostEqual(fillup.busy_rate([steady(30, start="2026-10-08T23:30:00+00:00"),
                                                 steady(50, start="2026-10-09T00:10:00+02:00")], n=1)[0], 30.0)
        self.assertEqual(fillup.busy_rate(short), (None, 0))

    def test_chat_runs_count_and_sprints_and_going_runs_dont(self):
        got = fillup.busy_rate([steady(30), steady(50, kind="chat"), steady(5, kind="sprint"), steady(5, ongoing=True)])
        self.assertAlmostEqual(got[0], 40.0)
        self.assertEqual(got[1], 2)

    def test_the_summary_shows_it_and_the_starts_keep_the_old_rate(self):
        r = steady(40, rate_pct_per_h=25.0, empty_to_full_min=240.0)
        got = run_metrics.summary([r])
        self.assertEqual((got["busy_rate_pct_per_h"], got["busy_full_min"], got["n_busy"]), (40.0, 150.0, 1))
        self.assertEqual((got["median_empty_to_full_min"], got["recent_empty_to_full_min"]), (240.0, 240.0))
        self.assertEqual(fillup.fill_rate([r])[0], 25.0)
        none = run_metrics.summary([dict(r, trajectory=[])])
        self.assertEqual((none["busy_rate_pct_per_h"], none["busy_full_min"], none["n_busy"]), (None, None, 0))


class Decide(unittest.TestCase):
    def test_wait_then_fire(self):
        d = decide(now=RESET - timedelta(minutes=30))
        self.assertEqual(d["status"], "wait")
        self.assertEqual(d["recheck_at"], RESET - timedelta(minutes=5.5))
        self.assertEqual(decide()["status"], "fire")
        self.assertEqual(decide()["key"], fillup.key(RESET))

    def test_dedup_per_session_window(self):
        h = handled(**{fillup.key(RESET + timedelta(milliseconds=400)): {"result": "continued-in-place"}})
        self.assertEqual(decide(handled=h)["status"], "done")

    def test_skips(self):
        cases = {
            "off": dict(enabled=False),
            "none": dict(handled={}),
        }
        for want, kw in cases.items():
            self.assertEqual(decide(**kw)["status"], want, kw)
        for kw in (dict(limit_hit=True), dict(session_pct=100.0), dict(in_night=False),
                   dict(session_pct=99.5), dict(next_start=RESET - timedelta(hours=2)),
                   dict(weekly_pct=55.0), dict(now=RESET - timedelta(seconds=30))):
            self.assertEqual(decide(**kw)["status"], "skip", kw)
        self.assertEqual(decide(in_night=False, in_last_stretch=True)["status"], "fire")

    def test_last_stretch_week_target(self):
        """D-368: in the last stretch the fill-up's weekly cost must also fit below the week target."""
        h = handled(**{"window-start-2026-10-08": {"at": FIRE_AT.isoformat(), "result": "continued-in-place",
                                                   "reason": "budget for this run +70.0% (...)",
                                                   "usage": {"weekly": {"percent": 40.0}}}})
        kw = dict(handled=h, in_night=False, in_last_stretch=True, session_pct=80.0, weekly_pct=98.5)
        d = decide(week_target=99.0, **kw)                    # cost 20 x 0.14 = 2.8 > 0.5 + slack
        self.assertEqual(d["status"], "skip")
        self.assertIn("week target 99%", d["reason"])
        self.assertEqual(decide(week_target=None, **kw)["status"], "fire")
        self.assertEqual(decide(week_target=99.0, **dict(kw, session_pct=95.0))["status"], "fire")   # 0.7 fits
        self.assertEqual(decide(week_target=99.0, **dict(kw, in_last_stretch=False, in_night=True))["status"],
                         "fire")                              # outside the last stretch: no target

    def test_next_start_skip_rule(self):
        # base: remaining 5%, rate 60 %/h -> fill-up duration (unscaled) 5 min.
        # a start strictly inside the window, well over 5 min before the reset: it would use
        # up the window's own remaining % itself, so the fill-up is skipped.
        self.assertEqual(decide(next_start=RESET - timedelta(hours=2))["status"], "skip")
        # D-219: a start too close to the reset to fill up the window itself (less than the
        # fill-up duration before it) does NOT excuse the fill-up.
        self.assertEqual(decide(next_start=RESET - timedelta(minutes=1))["status"], "fire")
        # a start that coincides with the reset opens a NEW session window, not a continuation
        # of this one -- the fill-up of THIS window still applies (the 23:00 run / 04:00 reset
        # case from D-219: "the 04:00 start" must not cancel the fill-up planned before 04:00).
        self.assertEqual(decide(next_start=RESET)["status"], "fire")
        # a start after the reset is even more clearly a new window.
        self.assertEqual(decide(next_start=RESET + timedelta(minutes=30))["status"], "fire")

    def test_fires_when_run_stopped_early_below_session_stop_pct(self):
        # the task-manager can go idle and stop well short of session_stop_pct (D-014's 95%
        # default); the fill-up must still cover whatever % is actually left, not just the
        # last few points of a run that stopped exactly at session_stop_pct.
        d = decide(now=RESET - timedelta(minutes=10), session_pct=66.0, weekly_pct=41.0)
        self.assertEqual(d["status"], "fire", d)
        self.assertAlmostEqual(d["remaining"], 34.0)

    def test_budget_fallback_when_unknown(self):
        h = {"window-start-x": {"at": FIRE_AT.isoformat(), "result": "continued-in-place", "reason": "?"}}
        self.assertEqual(decide(handled=h, budget_fallback=lambda: 0.7)["status"], "fire")
        self.assertEqual(decide(handled=h, budget_fallback=lambda: None)["status"], "skip")

    def test_a_run_started_in_chat_gets_its_fill_up(self):
        """D-417: like a fired run's, with the week's current headroom as its budget (it was granted none)."""
        chat = {"at": FIRE_AT.isoformat(), "result": "continued-in-place", "kind": "chat", "prompt": "chat",
                "reason": "started in chat by the owner", "usage": {"weekly": {"percent": 40.0}}}
        h = {"chat-run-x": chat}
        for headroom, status in ((5.0, "fire"), (1.0, "skip"), (None, "skip")):          # 20% cost 2.8% of the week
            self.assertEqual(decide(handled=h, session_pct=80.0, budget_fallback=lambda: headroom)["status"], status)
        for kw, status in ((dict(in_night=False), "skip"), (dict(in_last_stretch=True, in_night=False), "fire"),
                           (dict(limit_hit=True), "skip"), (dict(run_active=True), "wait"), (dict(paused=True), "hold"),
                           (dict(user_active=True, user_recheck=RESET - timedelta(minutes=2)), "hold")):
            with self.subTest(**{k: str(v) for k, v in kw.items()}):       # the guards of a fired run's
                self.assertEqual(decide(handled=h, budget_fallback=lambda: 5.0, **kw)["status"], status)
        self.assertEqual(decide(handled=dict(h, **{fillup.key(RESET): {}}), budget_fallback=lambda: 5.0)["status"], "done")
        # the window's latest run counts: a fired one after the chat keeps its own budget
        later = handled(**{"chat-run-x": dict(chat, at=(FIRE_AT - timedelta(hours=1)).isoformat())})
        self.assertEqual(fillup.window_run(later, RESET)[0], fillup.window_run(handled(), RESET)[0])

    def test_run_still_going_waits(self):
        self.assertEqual(decide(run_active=True)["status"], "wait")

    def test_paused_and_owner_active(self):
        self.assertEqual(decide(paused=True)["status"], "hold")
        self.assertEqual(decide(user_active=True, user_recheck=RESET + timedelta(minutes=20))["status"], "skip")
        d = decide(now=RESET - timedelta(minutes=40), session_pct=50, weekly_pct=41.0,
                   user_active=True, user_recheck=RESET - timedelta(minutes=20))
        self.assertEqual(d["status"], "hold")
        self.assertEqual(d["recheck_at"], RESET - timedelta(minutes=20))

    def test_fill_up_fire_is_not_the_window_run(self):
        h = {fillup.key(RESET - timedelta(hours=5)): {"at": FIRE_AT.isoformat(), "result": "continued-in-place"}}
        self.assertIsNone(fillup.window_run(h, RESET))

    def test_run_metrics_kind(self):
        self.assertEqual(run_metrics.fire_kind(fillup.key(RESET)), "fill-up")
        self.assertEqual(run_metrics.fire_kind(fillup.test_key(RESET)), "fill-up")


class Test(unittest.TestCase):
    def test_decide_test(self):
        t = {"key": fillup.test_key(RESET), "start": (RESET - timedelta(minutes=3)).isoformat(),
             "reset": RESET.isoformat(), "remaining": 3}
        dt = fillup.decide_test
        self.assertEqual(dt(now=RESET - timedelta(minutes=4), test=t, handled={}, paused=False)["status"], "wait")
        self.assertEqual(dt(now=RESET - timedelta(minutes=2), test=t, handled={}, paused=False)["status"], "fire")
        self.assertEqual(dt(now=RESET - timedelta(minutes=2), test=t, handled={}, paused=True)["status"], "hold")
        self.assertEqual(dt(now=RESET - timedelta(minutes=2), test=t, handled={t["key"]: {}},
                            paused=False)["status"], "done")
        self.assertEqual(dt(now=RESET, test=t, handled={}, paused=False)["status"], "expired")


class FirePath(unittest.TestCase):
    """keepalive.fillup_pass -> handle_fire with prompt fillup, dedup through the state file."""
    def setUp(self):
        testenv.fresh_db(self)     # not another module's project at this checkout (it has no prompt values)
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (ka.STATE_FILE, ka.FILLUP_FILE, ka.read_usage_cache, ka.fresh_usage, ka.handle_fire,
                    ka.run_active, ka._fillup_user, ka._limit_hit_in, ka.PROGRESS_FILE,
                    ka.compaction_pass)
        ka.compaction_pass = lambda sid, now, args: None    # never compacted here (test_compaction.py)
        ka.STATE_FILE = os.path.join(self.tmp.name, "state.json")
        ka.FILLUP_FILE = os.path.join(self.tmp.name, "fillup.json")
        ka.PROGRESS_FILE = os.path.join(self.tmp.name, "PROGRESS.md")
        ka.save_state({"handled": handled(), "fires": {}})
        u = {"session": {"percent": 95.0, "resets_at": RESET}, "weekly": {"percent": 53.0, "resets_at": RESET
                                                                           + timedelta(days=3)},
             "fetched_at": RESET - timedelta(minutes=7)}
        ka.read_usage_cache = lambda: u
        ka.fresh_usage = lambda now, force=False: u
        ka.run_active = lambda sid, now, st=None: None
        ka._fillup_user = lambda now, ls, s: (False, None)
        ka._limit_hit_in = lambda sid, reset: False
        self.fired = []

        def fake_fire(sid, stall, reason, st, args):
            self.fired.append((stall, reason))
            st["handled"][stall["uuid"]] = {"at": datetime.now(UTC).isoformat(), "result": "continued-in-place"}
            ka.save_state(st)
        ka.handle_fire = fake_fire

    def tearDown(self):
        (ka.STATE_FILE, ka.FILLUP_FILE, ka.read_usage_cache, ka.fresh_usage, ka.handle_fire,
         ka.run_active, ka._fillup_user, ka._limit_hit_in, ka.PROGRESS_FILE,
         ka.compaction_pass) = self.old
        self.tmp.cleanup()

    def test_fires_once_with_fillup_prompt(self):
        import schedule
        old = schedule.next_session_start
        schedule.next_session_start = lambda now, cfg=None: None
        try:
            ka.fillup_pass("s" * 36, RESET - timedelta(minutes=30), None)
            self.assertEqual(self.fired, [])
            self.assertEqual(json.load(open(ka.FILLUP_FILE))["plans"]["s" * 36]["status"], "wait")
            ka.fillup_pass("s" * 36, RESET - timedelta(minutes=5), None)
            ka.fillup_pass("s" * 36, RESET - timedelta(minutes=4), None)
        finally:
            schedule.next_session_start = old
        self.assertEqual(len(self.fired), 1)
        stall, reason = self.fired[0]
        self.assertEqual(stall["prompt"], "fillup")
        self.assertEqual(stall["uuid"], fillup.key(RESET))
        self.assertEqual(stall["fields"]["remaining"], "5")
        msg = ka.session_message("fillup", reason=reason, progress="P.md", **stall["fields"])
        self.assertIn("remaining ~5%", msg)
        # the stop comes from session_stop_pct, in the rules the message names (--rules-for) and the hook's text
        self.assertIn("--rules-for", msg)
        self.assertNotIn("≥95%", msg)
        self.assertIn("≥95%", ka.project_rules())
        self.assertIn("≥95%", ka.standing_rules("afclaude"))
        self.assertNotIn("≥95%", ka.session_message("fillup", reason=reason, progress="P.md", hooked=True, **stall["fields"]))

    def test_test_entry(self):
        t = {"session": "s" * 36, "key": fillup.test_key(RESET), "start": (RESET - timedelta(minutes=3)).isoformat(),
             "reset": RESET.isoformat(), "remaining": 3.0}
        ka.save_fillup({"test": t})
        ka.fillup_pass("s" * 36, RESET - timedelta(minutes=2), None)
        self.assertEqual(len(self.fired), 1)
        self.assertEqual(self.fired[0][0]["uuid"], t["key"])
        self.assertIn("TEST", self.fired[0][1])
        self.assertNotIn("test", ka.load_fillup())      # done: the entry is removed


class Clock:
    """The tests' clock (no real waiting)."""
    def __init__(self, t):
        self.t = t
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += timedelta(seconds=s)


class ExactTiming(unittest.TestCase):
    """Follow-up 1: a fill-up fires at its planned start, on usage refreshed ahead of it (live
    test of the old watcher: fired 37 s late). The runner's side: FillupThroughTheRunner."""
    SID = "f" * 8 + "-0000-0000-0000-" + "0" * 12

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        names = ("STATE_FILE", "FILLUP_FILE", "PROGRESS_FILE", "read_usage_cache",
                 "fresh_usage", "handle_fire", "run_active", "_fillup_user", "_limit_hit_in", "stall_status",
                 "last_mile_pass", "deferred_window_start_pass", "watch_run_usage", "last_mile_next_start",
                 "log", "_now", "_sleep", "compaction_pass")
        self.old = {n: getattr(ka, n) for n in names}
        d = self.tmp.name
        ka.compaction_pass = lambda sid, now, args: None
        ka.STATE_FILE, ka.FILLUP_FILE = os.path.join(d, "state.json"), os.path.join(d, "fillup.json")
        ka.PROGRESS_FILE = os.path.join(d, "PROGRESS.md")
        ka.save_state({"handled": handled(), "fires": {}})
        self.usage = {"session": {"percent": 95.0, "resets_at": RESET},
                      "weekly": {"percent": 53.0, "resets_at": RESET + timedelta(days=3)},
                      "fetched_at": RESET - timedelta(minutes=30)}
        self.refreshes = []

        def fresh(now, force=False):
            self.refreshes.append(now)
            self.usage = dict(self.usage, fetched_at=now)
            return self.usage
        ka.read_usage_cache = lambda: self.usage
        ka.fresh_usage = fresh
        ka.run_active = lambda sid, now, st=None: None
        ka._fillup_user = lambda now, ls, s: (False, None)
        ka._limit_hit_in = lambda sid, reset: False
        ka.stall_status = lambda sid, now: ("NO_STALL", "x", None)
        ka.last_mile_pass = lambda sid, now, st, args: None
        ka.deferred_window_start_pass = lambda sid, now, st, args: None
        ka.watch_run_usage = lambda sid, now: None
        ka.last_mile_next_start = lambda now, usage=None: None
        ka.log = lambda msg: None
        self.fired = []

        def fake_fire(sid, stall, reason, st, args):
            self.fired.append((self.clock.t, stall["uuid"]))
            st["handled"][stall["uuid"]] = {"at": self.clock.t.isoformat(), "result": "continued-in-place"}
            ka.save_state(st)
        ka.handle_fire = fake_fire
        import schedule
        self.old_nss = schedule.next_session_start
        schedule.next_session_start = lambda now, cfg=None: None

    def tearDown(self):
        import schedule
        schedule.next_session_start = self.old_nss
        for n, v in self.old.items():
            setattr(ka, n, v)
        self.tmp.cleanup()

    def test_fillup_pass_returns_the_planned_start(self):
        start = RESET - timedelta(minutes=5.5)          # 5% at 60 %/h x 1.1
        due = ka.fillup_pass(self.SID, RESET - timedelta(minutes=30), None)
        self.assertEqual(due, start)
        self.assertEqual(self.refreshes, [])            # far from the start: the cache is enough

    def test_usage_refreshed_ahead_then_fires_at_start_without_waiting_for_usage(self):
        start = RESET - timedelta(minutes=5.5)
        ka.fillup_pass(self.SID, start - timedelta(seconds=90), None)     # inside FILLUP_PREFETCH
        self.assertEqual(self.refreshes, [start - timedelta(seconds=90)])
        ka.fresh_usage = lambda now, force=False: self.fail("no /usage call at the start: numbers are fresh")
        self.clock = Clock(start)
        ka.fillup_pass(self.SID, start, None)
        self.assertEqual([k for _, k in self.fired], [fillup.key(RESET)])

    def test_stale_usage_at_the_start_is_refreshed_first(self):
        start = RESET - timedelta(minutes=5.5)
        self.clock = Clock(start)
        ka.fillup_pass(self.SID, start, None)
        self.assertEqual(self.refreshes, [start])
        self.assertEqual(len(self.fired), 1)

    def test_last_mile_next_start(self):
        old = ka.last_mile_hours
        ka.last_mile_hours = lambda pct, reset=None, now=None: 10.0
        try:
            u = {"weekly": {"percent": 80.0, "resets_at": RESET}}
            nxt = self.old["last_mile_next_start"]
            self.assertEqual(nxt(RESET - timedelta(hours=12), u), RESET - timedelta(hours=10))   # opens
            self.assertEqual(nxt(RESET - timedelta(hours=9), u), RESET - timedelta(hours=5))     # slot 1
            self.assertIsNone(nxt(RESET - timedelta(hours=1), u))
            self.assertIsNone(nxt(RESET, {"weekly": {}}))
            ka.last_mile_hours = lambda pct, reset=None, now=None: 7.0
            self.assertEqual(nxt(RESET - timedelta(hours=8), u), RESET - timedelta(hours=7))
            self.assertEqual(nxt(RESET - timedelta(hours=6), u), RESET - timedelta(hours=5))
        finally:
            ka.last_mile_hours = old


class FillupThroughTheRunner(ExactTiming):
    """Phase 3a S6: the fill-up with the resident runner as the caller. The `watch` tick plans it
    (the act stored at its start, the tick's next_due at the usage refresh ahead of it); the act
    starts at the start (+ WAKE_SLACK, as the watcher woke) and fires within seconds of the plan,
    on the usage refreshed ahead (no /usage call at the start)."""
    def setUp(self):
        super().setUp()
        self.old_defer = ka.DEFER_FILE
        ka.DEFER_FILE = os.path.join(self.tmp.name, "deferred.json")
        self.addCleanup(setattr, ka, "DEFER_FILE", self.old_defer)
        testenv.clear_watch()
        self.addCleanup(testenv.clear_watch)
        self.start = RESET - timedelta(minutes=5.5)

    # ExactTiming's direct tests of fillup_pass / last_mile_next_start are not repeated here
    test_fillup_pass_returns_the_planned_start = None
    test_usage_refreshed_ahead_then_fires_at_start_without_waiting_for_usage = None
    test_stale_usage_at_the_start_is_refreshed_first = test_last_mile_next_start = None

    def tick(self, now):
        self.clock = Clock(now)
        return testenv.runner_pass(ka, "watch", now=now, session=self.SID)

    def act(self, now):
        self.clock = Clock(now)
        return testenv.runner_act(ka, "fillup", now=now, session=self.SID)

    def test_planned_then_fired_at_its_start_on_usage_refreshed_ahead(self):
        res = self.tick(self.start - timedelta(minutes=30))
        a = testenv.act_of(ka, "fillup", self.SID)
        self.assertEqual((a["key"], ka.parse_ts(a["at"])), (fillup.key(RESET), self.start + ka.WAKE_SLACK))
        self.assertEqual(ka.parse_ts(res["next_due"]), self.start - ka.FILLUP_PREFETCH)
        self.assertEqual(self.refreshes, [])                           # far from the start: the cache
        self.tick(self.start - ka.FILLUP_PREFETCH + timedelta(seconds=15))
        self.assertEqual(self.refreshes, [self.start - ka.FILLUP_PREFETCH + timedelta(seconds=15)])
        self.assertEqual(testenv.act_of(ka, "fillup", self.SID), a)              # the same act
        ka.fresh_usage = lambda now, force=False: self.fail("no /usage call at the start: numbers are fresh")
        self.act(ka.parse_ts(a["at"]))
        self.assertEqual([k for _, k in self.fired], [fillup.key(RESET)])
        late = (self.fired[0][0] - self.start).total_seconds()
        self.assertTrue(0 <= late <= 2, late)
        self.assertIsNone(testenv.act_of(ka, "fillup", self.SID))

    def test_the_owner_busy_retry_is_stored(self):
        t = self.start + timedelta(seconds=10)
        self.tick(t)
        a = testenv.act_of(ka, "fillup", self.SID)
        self.assertLessEqual(ka.parse_ts(a["at"]), t)                  # due: at once
        fire, recheck = ka.handle_fire, ka.OWNER_BUSY_RECHECK
        ka.handle_fire = lambda *x: ka.OWNER_BUSY
        ka.OWNER_BUSY_RECHECK = timedelta(minutes=1)         # retried before the session reset is too close
        self.addCleanup(setattr, ka, "OWNER_BUSY_RECHECK", recheck)
        try:
            self.act(t)
        finally:
            ka.handle_fire = fire
        retry = testenv.act_of(ka, "fillup", self.SID)
        self.assertEqual(ka.parse_ts(retry["at"]), t + ka.OWNER_BUSY_RECHECK)
        self.tick(t + timedelta(seconds=30))                           # the memory of the busy owner: kept
        self.assertEqual(testenv.act_of(ka, "fillup", self.SID), retry)
        self.act(ka.parse_ts(retry["at"]))
        self.assertEqual(len(self.fired), 1)

    def test_a_test_fillup_fires_at_its_start(self):
        start = RESET - timedelta(minutes=3, seconds=1)
        ka.save_fillup({"test": {"session": self.SID, "key": fillup.test_key(RESET), "start": start.isoformat(),
                                 "reset": RESET.isoformat(), "remaining": 3.0}})
        self.tick(start - timedelta(minutes=35))
        a = testenv.act_of(ka, "fillup", self.SID)
        self.assertEqual(ka.parse_ts(a["at"]), start + ka.WAKE_SLACK)
        self.act(start + ka.WAKE_SLACK)
        self.assertEqual([k for _, k in self.fired], [fillup.test_key(RESET)])
        self.assertNotIn("test", ka.load_fillup())


class StopSetting(unittest.TestCase):
    def test_manager_prompt_reads_setting(self):
        testenv.fresh_db(self)     # as in FirePath
        testenv.set_setting("session_stop_pct", 90)
        try:
            self.assertIn("≥90%", ka.project_rules())               # what the message's --rules-for command prints
            self.assertIn("≥90%", ka.standing_rules("afclaude"))    # and the hook's text for a session in the repo root
            self.assertNotIn("≥90%", ka.session_message("continue", reason="r", progress="p"))
        finally:
            testenv.set_setting("session_stop_pct", None)


class LastStretchPace(unittest.TestCase):
    """D-389: the last stretch's pace: the weekly % still to fill, by the reset - 15 min, as weekly %/h,
    compared with a typical past run (median session-%/h x ratio); and its wording (keepalive)."""
    WRESET = datetime(2026, 12, 17, 17, 0, tzinfo=UTC)              # 18:00 Berlin, the 17.12. weekly reset

    def pace(self, at, pct, **kw):
        base = dict(now=at, weekly_pct=pct, weekly_reset=self.WRESET, target=99.0, ratio=0.1, rows=rows(40, 60, 50))
        base.update(kw)
        return fillup.last_stretch_pace(**base)

    def test_the_17_12_case(self):
        # 13:00, 89%: +10% by 17:45 (4.75 h) = 2.105 %/h; a typical run 50 x 0.1 = 5 %/h -> 0.42x
        p = self.pace(self.WRESET - timedelta(hours=5), 89.0)
        self.assertEqual((p["state"], p["fill"], p["aim"]), ("pace", 10.0, self.WRESET - timedelta(minutes=15)))
        self.assertAlmostEqual(p["hours"], 4.75)
        self.assertAlmostEqual(p["pace"], 10 / 4.75)
        self.assertEqual((p["run_rate"], p["run_weekly"]), (50.0, 5.0))
        self.assertAlmostEqual(p["load"], 10 / 4.75 / 5)
        self.assertFalse(p["session_short"])
        # 14:48 at 96%: +3% in 2h57m = 1.02 %/h, half of the start's pace: slow down, not stop
        p = self.pace(self.WRESET - timedelta(hours=3, minutes=12), 96.0)
        self.assertAlmostEqual(p["pace"], 3 / (2 + 57 / 60))
        self.assertEqual(p["state"], "pace")

    def test_reached_late_unknown(self):
        p = self.pace(self.WRESET - timedelta(hours=2), 99.0)
        self.assertEqual((p["state"], p["fill"], p["pace"]), ("reached", 0.0, 0.0))
        self.assertEqual(self.pace(self.WRESET - timedelta(hours=2), 100.0)["state"], "reached")
        p = self.pace(self.WRESET - timedelta(minutes=10), 97.0)       # past 17:45, 2% short
        self.assertEqual((p["state"], p["fill"], p["pace"]), ("late", 2.0, None))
        self.assertEqual(self.pace(self.WRESET - timedelta(minutes=15), 97.0)["state"], "late")   # the aim itself
        self.assertEqual(self.pace(self.WRESET, 97.0, weekly_pct=None)["state"], "unknown")
        self.assertEqual(self.pace(self.WRESET, 97.0, weekly_reset=None)["state"], "unknown")

    def test_typical_run_and_session_window(self):
        p = self.pace(self.WRESET - timedelta(hours=5), 89.0, rows=[])          # no runs: DEFAULT_RATE
        self.assertEqual(p["run_weekly"], fillup.DEFAULT_RATE * 0.1)
        self.assertIsNone(self.pace(self.WRESET - timedelta(hours=5), 89.0, ratio=0.0)["load"])
        # 21 session %/h until a reset 4 h ahead = 84%: from 10% it ends at 94% (fits), from 20% at 104%
        at = self.WRESET - timedelta(hours=5)
        sr = at + timedelta(hours=4)
        self.assertFalse(self.pace(at, 89.0, session_pct=10.0, session_reset=sr)["session_short"])
        self.assertTrue(self.pace(at, 89.0, session_pct=20.0, session_reset=sr)["session_short"])
        self.assertFalse(self.pace(at, 89.0, session_pct=20.0, session_reset=at)["session_short"])  # no live window

    def test_wording(self):
        u = {"weekly": {"percent": 89.0, "resets_at": self.WRESET}, "session": {"percent": 30.0, "resets_at": self.WRESET}}
        with mock.patch.object(ka, "_fillup_ratio", return_value=0.1), \
                mock.patch.object(ka, "_fillup_rows", return_value=rows(40, 60, 50)):
            t = ka.last_stretch_pace_text(self.WRESET - timedelta(hours=5), u)
            self.assertEqual(t, "Pace: +10% (89% to 99%) by 17:45 CET (4h45m) = 2.1 weekly %/h ~0.4x a typical run: "
                                "one worker at a time, Sonnet, keep-warm turns. Session (30%, resets 18:00 CET) too "
                                "small: full load short of its limit.")
            t = ka.last_stretch_pace_text(self.WRESET - timedelta(hours=5), u, detail=True)
            self.assertIn("~0.4x a typical run (5.0 weekly %/h = 50 session %/h, median of the last 3 runs, x ratio 0.1)", t)
            u2 = dict(u, weekly={"percent": 80.0, "resets_at": self.WRESET}, session={})
            self.assertIn("= 4.0 weekly %/h ~0.8x a typical run: a normal run's load.",
                          ka.last_stretch_pace_text(self.WRESET - timedelta(hours=5), u2))
            u3 = dict(u2, weekly={"percent": 60.0, "resets_at": self.WRESET})
            self.assertIn("~1.6x a typical run: more parallel workers than a normal run.",
                          ka.last_stretch_pace_text(self.WRESET - timedelta(hours=5), u3))
            self.assertEqual(ka.last_stretch_pace_text(self.WRESET - timedelta(hours=1), dict(u, weekly={
                "percent": 99.0, "resets_at": self.WRESET})),
                "Pace: the week is at 99%, the target 99% is reached: no new work, stop cleanly.")
            self.assertEqual(ka.last_stretch_pace_text(self.WRESET - timedelta(minutes=5), u),
                             "Pace: behind, the target time 17:45 CET has passed with +10% left before the reset "
                             "at 18:00 CET: full load until 99% or a session limit.")
            self.assertIn("Pace: unknown", ka.last_stretch_pace_text(self.WRESET, {}))


if __name__ == "__main__":
    unittest.main()
