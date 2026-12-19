#!/usr/bin/env python3
"""Offline tests for D-259: the last stretch before the weekly reset runs regardless of the
owner's activity (no yield), but a last-stretch start (a slot, a window start or a fill-up in
it) still never types into a session the owner is typing in or holds: handle_fire's owner check
returns OWNER_BUSY (not handled, no pause) and the caller retries it OWNER_BUSY_RECHECK later.
Normal starts keep the yield and their old preflight handling. The fake tmux / session comes
from test_compaction.Env; the pacing decision itself is in test_pacing (test_yield_and_holds)."""
import json
import os
import sys
import types
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import afclaude_config  # noqa: E402
import compact_timing as ct  # noqa: E402
import keepalive as ka  # noqa: E402
import pacing  # noqa: E402
from test_compaction import NEW, NIGHT, SID, Armed, Env, assistant, owner  # noqa: E402

TYPING = "a draft in afc-abcdef01's input box (5 characters)"
HELD = f"{ka.RC_HELD} thread (pid [7]); a take-over would fork the user's Remote Control thread"


class Defaults(unittest.TestCase):
    def test_no_last_stretch_yield_by_default(self):
        testenv.clear_settings()
        self.assertFalse(afclaude_config.setting("pacing_last_mile_yield"))
        self.assertFalse(pacing.DEFAULTS["last_mile_yield"])
        self.assertFalse(pacing.load_params()[0]["last_mile_yield"])

    def test_fillup_owner_activity(self):
        """The fill-up's D-018 yield: gone in the last stretch, kept outside it."""
        testenv.clear_settings()
        s = afclaude_config.settings("pacing_idle_min", "pacing_last_mile_yield")
        old = pacing.minutes_since_user
        pacing.minutes_since_user = lambda now, rows=None: 5.0          # the owner was active 5 min ago
        try:
            self.assertEqual(ka._fillup_user(NIGHT, True, s), (False, None))
            self.assertEqual(ka._fillup_user(NIGHT, False, s), (True, NIGHT + timedelta(minutes=55)))
            s["pacing_last_mile_yield"] = True
            self.assertTrue(ka._fillup_user(NIGHT, True, s)[0])
        finally:
            pacing.minutes_since_user = old


class OwnerCheck(Env):
    KEY = "last-mile-2026-10-08T17:00:00+00:00-s1"
    NAMES = Env.NAMES + ("_fillup_ratio", "_fillup_rows")

    def start(self, owner_check=True, args=Armed()):
        at = NIGHT + timedelta(days=1)
        r = ka.handle_fire(SID, {"uuid": self.KEY, "timestamp": at, "prompt": "last_mile", "budget": "b",
                                 "headroom": 14.0, "start_at": at, "owner_check": owner_check},
                           "last stretch, CONTINUE: test", ka.load_state(), args)
        return r, ka.load_state()["handled"].get(self.KEY)

    def test_typing_waits_then_fires(self):
        self.typing = TYPING
        r, rec = self.start()
        self.assertEqual((r, rec, self.sent), (ka.OWNER_BUSY, None, []))
        self.assertFalse(self.paused()["paused"])
        self.typing = None                                    # the owner stopped: the retry fires
        r, rec = self.start()
        self.assertEqual(rec["result"], "continued-in-place")
        self.assertEqual(len(self.sent), 1)

    def test_owner_holds_waits_instead_of_dropping_the_slot(self):
        ka.preflight = lambda sid: (False, [HELD], None)
        r, rec = self.start()
        self.assertEqual((r, rec, self.sent), (ka.OWNER_BUSY, None, []))
        self.assertFalse(self.paused()["paused"])
        r, rec = self.start(owner_check=False)                # a normal start: skipped (handled) as before
        self.assertIsNone(r)
        self.assertEqual((rec["result"], rec["held"]), ("preflight-failed", True))

    def test_the_slot_message_carries_the_pace(self):
        """D-389 (as on 17.12.): a slot 4h50m before the reset with the week at 89%: the message names
        +10% by the reset - 15 min (4h35m) = 2.2 weekly %/h and what that means for the load,
        compared with a typical past run (here 30 session %/h x ratio 0.1 = 3 weekly %/h), and not the
        old "no new worker load at 98%" nor run_pace.md's "fill this session window"."""
        reset = ka.datetime.now(ka.UTC) + timedelta(hours=4, minutes=50, seconds=20)
        self.usage = dict(self.usage, weekly={"percent": 89.0, "resets_at": reset},
                          session={"percent": 5.0, "resets_at": reset})
        ka._fillup_ratio, ka._fillup_rows = (lambda: 0.1), (lambda: [{"start": "a", "rate_pct_per_h": 30}])
        r, rec = self.start(owner_check=False)
        self.assertEqual(rec["result"], "continued-in-place")
        msg = self.sent[-1][1]
        self.assertIn(f"Pace: +10% (89% to 99%) by {ka._hm(reset - timedelta(minutes=15))} (4h35m) = "
                      f"2.2 weekly %/h ~0.7x a typical run: a normal run's load.", msg)
        self.assertIn("ahead, slow down", msg)
        self.assertNotIn("worker load once", msg)
        self.assertNotIn("fills this session window", msg)

    def test_normal_start_unchanged(self):
        calls = []
        ka.owner_typing = lambda sid, now: calls.append(sid) or TYPING
        r, rec = self.start(owner_check=False)
        self.assertEqual((calls, rec["result"]), ([], "continued-in-place"))

    def test_no_tmux_pane_no_typing_check(self):
        """A resume (the session is not live in tmux) has no pane to type into: owner_typing is
        not asked (it would fail on tmux), the start goes ahead."""
        calls = []
        ka.preflight = lambda sid: (True, [], "resume")
        ka.owner_typing = lambda sid, now: calls.append(sid) or TYPING
        r, rec = self.start()
        self.assertEqual((calls, rec["result"]), ([], "continued-in-place"))

    def test_unreadable_pane_aborts_the_start(self):
        """owner_typing failing (tmux, an unknown screen) is an error, not a go (D-235)."""
        def boom(sid, now):
            raise RuntimeError("can't read afc-abcdef01's pane")
        ka.owner_typing = boom
        r, rec = self.start()
        self.assertEqual((r, rec["result"], self.sent), ("failed", "start-failed", []))
        self.assertTrue(self.paused()["paused"])

    def test_dry_run_waits_too(self):
        self.typing = TYPING
        self.assertEqual(self.start(args=types.SimpleNamespace(arm=False, now=False))[0], ka.OWNER_BUSY)


class Callers(Env):
    """The callers mark a last-stretch start with owner_check and retry an OWNER_BUSY later."""
    NAMES = Env.NAMES + ("handle_fire", "fillup_decision", "stall_status")

    def setUp(self):
        super().setUp()
        self.stalls, self.result = [], ka.OWNER_BUSY

        def hf(sid, stall, reason, st, args):
            self.stalls.append(stall)
            return self.result
        ka.handle_fire = hf
        ka.fresh_usage = lambda now, force=False: self.usage
        ka.stall_status = lambda sid, now: ("NO_STALL", "x", None)

    def test_last_mile_pass(self):
        now = self.now
        self.usage["weekly"] = {"percent": 95.0, "resets_at": now + timedelta(hours=2)}
        ka.budget_eval = lambda u, n: {"go": True, "reason": "CONTINUE: last stretch", "text": "b",
                                       "headroom": 5.0, "last_mile": True}
        st = {"handled": {}, "fires": {}}
        self.assertEqual(ka.last_mile_pass(SID, now, st, Armed()), now + ka.OWNER_BUSY_RECHECK)
        self.assertTrue(self.stalls[-1]["owner_check"])
        self.result = None
        self.assertIsNone(ka.last_mile_pass(SID, now + ka.OWNER_BUSY_RECHECK, st, Armed()))
        self.assertEqual(len(self.stalls), 2)

    def test_window_start_in_the_last_stretch(self):
        decision = {"go": True, "reason": "CONTINUE: last stretch", "text": "b", "headroom": 5.0, "last_mile": True}
        ka.budget_eval = lambda u, n: dict(decision)
        args = types.SimpleNamespace(arm=False, now=False)
        ka.window_start_pass(SID, NIGHT, args)
        self.assertTrue(self.stalls[-1]["owner_check"])
        defs = ka.load_deferred()
        self.assertEqual(list(defs), [ka.schedule.start_key(NIGHT)])
        self.assertEqual(ka.parse_ts(defs[ka.schedule.start_key(NIGHT)]["recheck_at"]),
                         NIGHT + ka.OWNER_BUSY_RECHECK)
        decision["last_mile"] = False                         # a night-gate start: no owner check
        testenv.set_setting("run_start_factor", 0)            # (fires at the start, not late: D-274)
        self.result = None
        ka.save_deferred({})
        ka.window_start_pass(SID, NIGHT, args)
        self.assertFalse(self.stalls[-1]["owner_check"])

    def test_fillup_in_the_last_stretch(self):
        now = self.now
        calls = []
        d = {"status": "fire", "reason": "due", "key": "fillup-x", "remaining": 10.0, "cost": 1.0,
             "reset": now + timedelta(minutes=30), "start": now - timedelta(minutes=1), "in_last_stretch": True,
             "rate": 20.0, "rate_src": "test", "time_min": 30.0, "factor": 1.1, "ratio": 0.1}
        ka.fillup_decision = lambda sid, n, u=None: dict(d)
        ka.fresh_usage = lambda n, force=False: calls.append(n) or self.usage
        self.usage["fetched_at"] = now                        # young: no refresh needed
        self.assertEqual(ka.fillup_pass(SID, now, Armed()), now + ka.OWNER_BUSY_RECHECK)
        self.assertTrue(self.stalls[-1]["owner_check"])
        self.assertEqual(ka.fillup_pass(SID, now + timedelta(minutes=1), Armed()), now + ka.OWNER_BUSY_RECHECK)
        self.assertEqual((len(self.stalls), calls), (1, []))  # not retried (no /usage call) before then
        self.result = None
        self.usage["fetched_at"] = now + ka.OWNER_BUSY_RECHECK
        self.assertIsNone(ka.fillup_pass(SID, now + ka.OWNER_BUSY_RECHECK, Armed()))
        self.assertEqual(len(self.stalls), 2)
        d["in_last_stretch"], d["key"] = False, "fillup-y"    # outside the last stretch: no owner check
        ka.fillup_pass(SID, now + ka.OWNER_BUSY_RECHECK, Armed())
        self.assertFalse(self.stalls[-1]["owner_check"])


class Refire(Env):
    """D-368: a last-stretch slot whose run stopped below the week target gets up to
    LAST_STRETCH_REFIRES top-up starts (<slot key>-r<n>), never after a limit hit (D-204)."""
    NAMES = Env.NAMES + ("handle_fire", "stall_status", "run_active", "transcript_path", "last_turn_message",
                         "stall_info")

    def setUp(self):
        super().setUp()
        self.case()

    def case(self):
        """A fresh case: slot 1 started a run an hour ago, which is over (Env restores the patches)."""
        testenv.clear_settings()
        now = self.now
        self.reset = ka._round_reset(now + timedelta(hours=3))     # 90%, ratio 0.2: a 5-h stretch, slot 1
        self.usage["weekly"] = {"percent": 90.0, "resets_at": self.reset}
        self.key = ka.last_mile_key(self.reset, 1)
        self.st = {"handled": {self.key: self.rec(now - timedelta(hours=1))}, "fires": {}}
        self.stalls = []

        def hf(sid, stall, reason, st, args):
            self.stalls.append(stall)
            st["handled"][stall["uuid"]] = self.rec(now)
        ka.handle_fire = hf
        ka.fresh_usage = lambda n, force=False: self.usage
        ka.stall_status = lambda sid, n: ("NO_STALL", "x", None)
        ka.run_active = lambda sid, n, st=None: None
        ka.transcript_path = lambda sid: None
        ka.budget_eval = lambda u, n: {"go": True, "reason": "CONTINUE: last stretch", "text": "b",
                                       "headroom": 9.0, "last_mile": True}

    def rec(self, at, result="continued-in-place"):
        return {"at": at.isoformat(), "result": result, "session": SID}

    def plan(self, now=None):
        return ka.last_stretch_plan(SID, now or self.now, self.st)

    def test_tops_up_a_stopped_slot_three_times(self):
        now = self.now
        for n in (1, 2, 3):
            p = self.plan(now)
            self.assertEqual((p["key"], p["refire"], p["slot"]), (f"{self.key}-r{n}", n, 1))
            self.assertIsNone(ka.last_mile_pass(SID, now, self.st, Armed()))
            self.assertEqual((self.stalls[-1]["uuid"], self.stalls[-1]["refire"]), (p["key"], n))
            self.assertEqual(self.stalls[-1]["prompt"], "last_mile")
            self.st["handled"][p["key"]] = self.rec(now)
            self.assertIsNone(self.plan(now + ka.LAST_STRETCH_REFIRE_GAP - timedelta(minutes=1)))   # the gap
            now += ka.LAST_STRETCH_REFIRE_GAP
        self.assertIsNone(self.plan(now))                     # the cap
        self.assertEqual(len(self.stalls), 3)

    def test_no_top_up(self):
        cases = {
            "the run is going": lambda: setattr(ka, "run_active", lambda sid, n, st=None: n),
            "the slot start was no run": lambda: self.st["handled"].update(
                {self.key: self.rec(self.now - timedelta(hours=1), "preflight-failed")}),
            "a limit hit in the slot": lambda: self.st.update(limit_hits={"k": self.now.isoformat()}),
            "the run ended on a limit notice": lambda: (
                setattr(ka, "transcript_path", lambda sid: "/t.jsonl"),
                setattr(ka, "last_turn_message", lambda path: {"x": 1}),
                setattr(ka, "stall_info", lambda e: {"timestamp": self.now})),
            "the week is at the target - 1 (cached)": lambda: self.usage["weekly"].update(percent=98.0),
        }
        for what, setup in cases.items():
            with self.subTest(what):
                self.case()
                setup()
                self.assertIsNone(self.plan(), what)
        self.case()
        self.assertIsNone(self.plan(self.reset - ka.LAST_STRETCH_REFIRE_TAIL))    # the slot's tail
        self.assertIsNotNone(self.plan(self.reset - ka.LAST_STRETCH_REFIRE_TAIL - timedelta(minutes=1)))
        self.st["limit_hits"] = {"k": (self.now - timedelta(hours=2)).isoformat()}  # before the slot: no matter
        self.assertIsNotNone(self.plan())

    def real_transcripts(self):
        """The real run checks on transcripts in the projects dir (the fixture fakes them). -> a writer
        (session id, last turn entry, age of the transcript)."""
        for n in ("run_active", "transcript_path", "last_turn_message", "stall_info"):
            setattr(ka, n, self.old[n])

        def put(sid, last, age):
            path = os.path.join(self.proj, f"{sid}.jsonl")
            with open(path, "w") as fh:
                fh.write("\n".join(json.dumps(e) for e in (owner(self.now - age - timedelta(minutes=1)), last)) + "\n")
            t = (self.now - age).timestamp()
            os.utime(path, (t, t))
            ct._CACHE.clear()
        return put

    def test_no_top_up_into_a_run_cleared_mid_run(self):
        """D-328: the run fired into SID goes on in NEW after a mid-run /clear; SID's quiet
        transcript doesn't make it over (review last-stretch-99, finding 1)."""
        put = self.real_transcripts()
        put(SID, assistant(self.now - timedelta(hours=1)), timedelta(hours=1))
        put(NEW, assistant(self.now - timedelta(minutes=5)), timedelta(minutes=5))
        self.st["cleared"] = {SID: {"to": NEW, "at": (self.now - timedelta(minutes=40)).isoformat()}}
        self.assertIsNone(self.plan())
        put(NEW, assistant(self.now - timedelta(minutes=20)), timedelta(minutes=20))    # NEW's run is over too
        p = self.plan()
        self.assertEqual((p["key"], p["session"]), (f"{self.key}-r1", SID))

    def test_no_top_up_while_a_turn_runs(self):
        """A turn still running (a long foreground tool call) blocks a top-up, though the transcript
        has been quiet for longer than RUN_IDLE (review last-stretch-99, finding 2)."""
        put = self.real_transcripts()
        tool = [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "sleep 1"}}]
        put(SID, assistant(self.now - timedelta(minutes=20), stop="tool_use", content=tool), timedelta(minutes=20))
        self.assertIsNone(self.plan())
        put(SID, assistant(self.now - timedelta(minutes=20)), timedelta(minutes=20))    # the turn ended
        self.assertIsNotNone(self.plan())

    def test_pending_top_up_for_the_quickview(self):
        """D-224: last_stretch_topup_at shows when a top-up could start (what refire_plan checks without
        the run itself); None when none can follow."""
        now = self.now
        self.assertEqual(ka.last_stretch_topup_at(now, self.st), now)           # the gap has passed
        soon = now - timedelta(minutes=10)
        self.st["handled"][self.key] = self.rec(soon)
        self.assertEqual(ka.last_stretch_topup_at(now, self.st), soon + ka.LAST_STRETCH_REFIRE_GAP)
        self.assertIsNone(self.plan(now))                                         # not due yet
        self.assertIsNone(ka.last_stretch_topup_at(self.reset - ka.LAST_STRETCH_REFIRE_TAIL, self.st))
        cases = {
            "the slot start is still due": lambda: self.st["handled"].clear(),
            "the cap": lambda: self.st["handled"].update({f"{self.key}-r{n}": self.rec(now) for n in (1, 2, 3)}),
            "the slot start was no run": lambda: self.st["handled"].update(
                {self.key: self.rec(now - timedelta(hours=1), "preflight-failed")}),
            "a limit hit in the slot": lambda: self.st.update(limit_hits={"k": now.isoformat()}),
            "the week is at the target": lambda: self.usage["weekly"].update(percent=98.0),
            "the run ended on a limit notice": lambda: (
                setattr(ka, "transcript_path", lambda sid: "/t.jsonl"),
                setattr(ka, "last_turn_message", lambda path: {"x": 1}),
                setattr(ka, "stall_info", lambda e: {"timestamp": now})),
        }
        for what, setup in cases.items():
            with self.subTest(what):
                self.case()
                setup()
                self.assertIsNone(ka.last_stretch_topup_at(now, self.st), what)
        self.case()
        ka.run_active = lambda sid, n, st=None: n                                 # a going run: the page says so
        self.assertEqual(ka.last_stretch_topup_at(now, self.st), now)

    def test_the_act_checks_the_fresh_usage(self):
        now = self.now
        for weekly, session in ((98.0, 50.0), (90.0, 100.0)):
            fresh = {"weekly": {"percent": weekly, "resets_at": self.reset},
                     "session": {"percent": session, "resets_at": now + timedelta(hours=1)}}
            ka.fresh_usage = lambda n, force=False: fresh
            self.assertEqual(ka.last_mile_pass(SID, now, self.st, Armed()), now + ka.LAST_MILE_RECHECK)
        ka.fresh_usage = lambda n, force=False: self.usage
        ka.stall_status = lambda sid, n: ("WAIT_RESET", "session limit 100%", {"reset": now + timedelta(hours=1)})
        self.assertEqual(ka.last_mile_pass(SID, now, self.st, Armed()), now + ka.LAST_MILE_RECHECK)  # D-204
        self.assertEqual(self.stalls, [])
        self.assertNotIn(f"{self.key}-r1", self.st["handled"])
        testenv.set_setting("last_stretch_target_pct", 100)   # a higher target: 98% is below it - 1
        try:
            ka.stall_status = lambda sid, n: ("NO_STALL", "x", None)
            self.usage["weekly"]["percent"] = 98.0
            self.assertIsNone(ka.last_mile_pass(SID, now, self.st, Armed()))
            self.assertEqual(len(self.stalls), 1)
        finally:
            testenv.clear_settings()


class RefireFireCap(Env):
    """A top-up is not one of the night's capped starts (its own cap is LAST_STRETCH_REFIRES)."""
    KEY = OwnerCheck.KEY
    start = OwnerCheck.start

    def test_refire_ignores_the_night_cap(self):
        st = ka.load_state()
        st["fires"][ka.schedule.night(ka.datetime.now(ka.UTC))] = ka.MAX_FIRES_PER_WINDOW
        ka.save_state(st)
        r, rec = self.start()
        self.assertEqual((r, rec), (None, None))                # a slot start: the cap holds
        at = NIGHT + timedelta(days=1)
        r = ka.handle_fire(SID, {"uuid": self.KEY + "-r1", "timestamp": at, "prompt": "last_mile", "budget": "b",
                             "headroom": 4.0, "start_at": at, "owner_check": True, "refire": 1},
                       "last stretch top-up", ka.load_state(), Armed())
        st = ka.load_state()
        self.assertIsNone(r)
        self.assertEqual(st["handled"][self.KEY + "-r1"]["result"], "continued-in-place")
        self.assertEqual(st["fires"][ka.schedule.night(ka.datetime.now(ka.UTC))], ka.MAX_FIRES_PER_WINDOW)


if __name__ == "__main__":
    unittest.main()
