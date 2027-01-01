#!/usr/bin/env python3
"""Offline tests for the window-start ping (D-277): a session-window start whose run starts later
(planned late, D-274; postponed) or is held sends one tiny context-free request while no Claude
session window is open, so the session window opens on the schedule; recorded per start in the
keepalive state's "window_pings" with the session reset read after it. No real claude call: the
host call, the sleep and the usage refresh are stubbed."""
import os
import subprocess
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import failstop  # noqa: E402
import keepalive as ka  # noqa: E402
import runner_state  # noqa: E402
import schedule  # noqa: E402

UTC = timezone.utc
SID = "00000000-0000-4000-8000-000000000077"
NIGHT = datetime(2026, 10, 4, 21, 0, tzinfo=UTC)         # Sun 23:00 Berlin, the night's first start
S2 = NIGHT + timedelta(hours=5)                           # Mon 04:00 Berlin, its second start
FIVE = timedelta(hours=5)
OK_JSON = '{"type": "result", "is_error": false, "result": "OK", "total_cost_usd": 0.0004}'


def armed(**kw):
    return types.SimpleNamespace(**{"arm": True, "now": False, **kw})


class Floor(unittest.TestCase):
    def test_floor_to_ten_minutes(self):
        self.assertEqual(ka.floor_ping(NIGHT + timedelta(seconds=30)), NIGHT)
        self.assertEqual(ka.floor_ping(NIGHT + timedelta(minutes=19, seconds=59, microseconds=5)),
                         NIGHT + timedelta(minutes=10))
        self.assertEqual(ka.floor_ping(NIGHT), NIGHT)


class WindowPing(unittest.TestCase):
    """keepalive.window_start_pass -> window_ping_after -> window_ping."""

    def setUp(self):
        testenv.clear_settings()                                         # window_ping on, run_start_factor 1.5
        testenv.unpause()
        testenv.notes_project(os.path.dirname(os.path.abspath(ka.PROGRESS_FILE)))
        self.fired, self.calls, self.alerts, self.sleeps = [], [], [], []
        self.usage = {"session": {"percent": 0.0, "resets_at": None}, "weekly": {"percent": 30.0}}
        self.decision = {"go": True, "postpone": False, "recheck_at": None, "reason": "CONTINUE: test",
                         "text": "budget t", "headroom": 20.0}
        self.ping_at = NIGHT + timedelta(seconds=30)
        self.after = None                                                # the session reset read after the ping
        self.reply = subprocess.CompletedProcess([], 0, OK_JSON, "")
        names = ("budget_eval", "fresh_usage", "handle_fire", "_fillup_rows", "_fillup_ratio", "run_active",
                 "DEFER_FILE", "STATE_FILE", "_now", "_sleep", "refresh_usage_checked", "alert")
        old = {n: getattr(ka, n) for n in names}
        self.addCleanup(lambda: [setattr(ka, n, v) for n, v in old.items()])
        self.addCleanup(testenv.clear_settings)
        ka.DEFER_FILE = runner_state.live_path("keepalive.deferred")
        ka.STATE_FILE = runner_state.live_path("keepalive")
        ka.save_deferred({})
        ka.save_state({"handled": {}, "fires": {}})
        st = ka.load_state()                                             # earlier tests' pings out
        st["window_pings"] = {}
        ka.save_state(st)
        us_ = ka._load_usage_state()                                     # earlier tests' token-refresh requests out
        us_["pokes"] = []
        us_.pop("auth", None)                                            # ... and an expired login: it holds pings
        ka._save_usage_state(us_)
        ka.budget_eval = lambda u, now: dict(self.decision)
        ka.fresh_usage = lambda now, force=False: self.usage
        ka._fillup_rows = lambda: []
        ka._fillup_ratio = lambda: 0.15
        ka.run_active = lambda sid, now, st=None: None
        ka._now = lambda: self.ping_at
        ka._sleep = self.sleeps.append
        ka.alert = lambda s, b="": self.alerts.append((s, b))
        ka.refresh_usage_checked = lambda cwd=ka.HERE, now=None: {
            "ok": True, "rc": 0, "out": "", "usage": {"fetched_at": now,
                                                     "session": {"percent": 1.0, "resets_at": self.after}}}

        def hf(sid, stall, reason, st, args):
            self.fired.append((stall, reason))
            st["handled"][stall["uuid"]] = {"result": "test", "at": "x"}
        ka.handle_fire = hf

        def host_call(argv, input=None, cwd=None, env=None, timeout=None):
            self.calls.append((argv, input, env, timeout))
            if isinstance(self.reply, BaseException):
                raise self.reply
            return self.reply
        p = mock.patch.object(ka.host, "run_on_host", side_effect=host_call)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("pacing.record_forecast")                       # armed starts log the forecast
        p.start()
        self.addCleanup(p.stop)

    def pings(self):
        return ka.load_state().get("window_pings") or {}

    def start(self, at=NIGHT + timedelta(seconds=5), args=None):
        return ka.window_start_pass(SID, at, args or armed())

    def test_planned_late_start_pings_and_records_the_match(self):
        self.after = NIGHT + FIVE                                        # 23:00:30 floored to 23:00 + 5 h
        d = self.start()
        self.assertTrue(d["go"])
        self.assertIn("planned", d)
        self.assertEqual(self.fired, [])
        key = schedule.start_key(NIGHT)
        self.assertIn(key, ka.load_deferred())                          # the planned start stays stored
        self.assertEqual(len(self.calls), 1)
        argv, prompt, env, timeout = self.calls[0]
        self.assertEqual(argv, ka.POKE_ARGV)                             # the bridge-whitelisted Haiku shape
        self.assertIn("--no-session-persistence", argv)
        self.assertEqual(prompt, ka.POKE_PROMPT)
        self.assertIs(env, ka.SCRUBBED_ENV)
        self.assertEqual(timeout, ka.WINDOW_PING_TIMEOUT)
        self.assertEqual(self.sleeps, [ka.WINDOW_PING_VERIFY_AFTER.total_seconds()])
        rec = self.pings()[key]
        self.assertEqual(rec["status"], "ok")
        self.assertTrue(rec["matched"])
        self.assertTrue(rec["on_schedule"])
        self.assertEqual(ka.parse_ts(rec["at"]), self.ping_at)
        self.assertEqual(ka.parse_ts(rec["resets_at"]), NIGHT + FIVE)
        self.assertEqual(rec["cost_usd"], 0.0004)
        self.assertEqual(self.alerts, [])
        self.assertIn("window-ping", testenv.notes(os.path.dirname(os.path.abspath(ka.PROGRESS_FILE))))
        self.assertFalse(failstop.paused()["paused"])

    def test_held_start_pings(self):
        self.decision = {"go": False, "postpone": False, "recheck_at": None, "reason": "HOLD: test", "text": "t"}
        self.after = NIGHT + FIVE
        self.start()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.pings()[schedule.start_key(NIGHT)]["why"], "the gate held")

    def test_postponed_start_pings(self):
        self.decision = {"go": False, "postpone": True, "recheck_at": NIGHT + timedelta(hours=1),
                         "reason": "POSTPONE: test", "text": "t"}
        self.after = NIGHT + FIVE
        self.start()
        self.assertEqual(len(self.calls), 1)
        self.assertIn(schedule.start_key(NIGHT), ka.load_deferred())

    def test_setting_off(self):
        testenv.set_setting("window_ping", False)
        self.start()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.pings(), {})

    def test_open_session_window_no_ping(self):
        self.usage["session"] = {"percent": 12.0, "resets_at": NIGHT + timedelta(hours=2)}
        self.start()
        self.assertEqual(self.calls, [])

    def test_a_reset_in_the_past_is_no_open_window(self):
        self.usage["session"] = {"percent": 40.0, "resets_at": NIGHT - timedelta(minutes=20)}
        self.after = NIGHT + FIVE
        self.start()
        self.assertEqual(len(self.calls), 1)

    def test_run_firing_at_once_no_ping(self):
        testenv.set_setting("run_start_factor", 0)                       # fires at the session-window start
        self.start()
        self.assertEqual(len(self.fired), 1)
        self.assertEqual(self.calls, [])

    def test_manual_now_and_dry_run_no_ping(self):
        self.start(args=armed(now=True, arm=False))
        self.start(args=armed(arm=False))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.pings(), {})

    def test_paused_no_ping(self):
        import actions
        import store
        c = store.connect()
        try:
            actions.perform(c, "automation.set", {"paused": True, "reason": "owner looks"}, actor="cli", via="cli")
        finally:
            c.close()
        self.addCleanup(testenv.unpause)
        self.start()
        self.assertEqual(self.calls, [])

    def test_once_per_session_window_start(self):
        self.after = NIGHT + FIVE
        self.start()
        ka.save_deferred({})
        self.start(at=NIGHT + timedelta(minutes=1))                       # a second pass of the same start
        self.assertEqual(len(self.calls), 1)
        self.ping_at = S2 + timedelta(seconds=30)                         # the night's next start pings again
        self.after = S2 + FIVE
        self.start(at=S2 + timedelta(seconds=5))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(set(self.pings()), {schedule.start_key(NIGHT), schedule.start_key(S2)})

    def test_failed_request_only_logged(self):
        self.reply = subprocess.CompletedProcess([], 1, "", "boom")
        d = self.start()
        self.assertTrue(d["go"])
        self.assertIn(schedule.start_key(NIGHT), ka.load_deferred())     # the planned run is kept
        rec = self.pings()[schedule.start_key(NIGHT)]
        self.assertEqual(rec["status"], "request-failed")
        self.assertIn("rc=1", rec["error"])
        self.assertEqual(self.alerts, [])                                # D-280: a log line only
        self.assertEqual(self.sleeps, [])
        self.assertFalse(failstop.paused()["paused"])

    def test_timeout_only_logged(self):
        self.reply = subprocess.TimeoutExpired(["claude"], ka.WINDOW_PING_TIMEOUT)
        self.start()
        self.assertEqual(self.pings()[schedule.start_key(NIGHT)]["status"], "request-failed")
        self.assertEqual(self.alerts, [])

    def test_unexpected_error_never_blocks_the_start(self):
        self.reply = RuntimeError("bridge exploded")
        with mock.patch.object(ka, "log", wraps=ka.log) as logged:
            d = self.start()
        self.assertTrue(any("ERROR: window-start ping failed" in c.args[0] and "RuntimeError" in c.args[0]
                            for c in logged.call_args_list))
        self.assertTrue(d["go"])
        self.assertIn(schedule.start_key(NIGHT), ka.load_deferred())
        self.assertEqual(self.alerts, [])
        self.assertFalse(failstop.paused()["paused"])

    def test_window_not_opened_only_logged(self):
        self.after = None                                                # still no session window after it
        self.start()
        rec = self.pings()[schedule.start_key(NIGHT)]
        self.assertEqual(rec["status"], "unmatched")
        self.assertFalse(rec["matched"])
        self.assertEqual(self.alerts, [])
        self.assertFalse(failstop.paused()["paused"])

    def test_verify_reading_failed_only_logged(self):
        ka.refresh_usage_checked = lambda cwd=ka.HERE, now=None: {"ok": False, "rc": 1, "out": "x",
                                                                     "usage": {"fetched_at": NIGHT}}
        self.start()
        self.assertEqual(self.pings()[schedule.start_key(NIGHT)]["status"], "verify-failed")
        self.assertEqual(self.alerts, [])

    def test_late_ping_matches_its_floor_but_not_the_schedule(self):
        self.ping_at = NIGHT + timedelta(minutes=12)
        self.after = NIGHT + timedelta(minutes=10) + FIVE
        self.start(at=NIGHT + timedelta(minutes=11))
        rec = self.pings()[schedule.start_key(NIGHT)]
        self.assertTrue(rec["matched"])
        self.assertFalse(rec["on_schedule"])
        self.assertEqual(self.alerts, [])

    # ---- usage split S3: the ping's usage is kept for the sampler (docs/usage_split_plan.md §3.2)

    USAGE_JSON = ('{"type": "result", "is_error": false, "result": "OK", "total_cost_usd": 0.0004, '
                  '"usage": {"input_tokens": 2, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 4000, '
                  '"output_tokens": 5}, "modelUsage": {"claude-haiku-5-5": {"costUSD": 0.0004}}}')

    def test_the_ping_keeps_its_usage_and_the_sampler_reads_it_by_identity(self):
        self.reply = subprocess.CompletedProcess([], 0, self.USAGE_JSON, "")
        self.after = NIGHT + FIVE
        self.start()
        key = schedule.start_key(NIGHT)
        rec = self.pings()[key]
        self.assertEqual(rec["call"]["models"]["claude-haiku-5-5"], {"input": 2, "write": 100, "write_5m": 0, "read": 4000, "output": 5})
        self.assertEqual(ka.auto_calls_pending(set()), [(f"ping:{key}", rec["call"])])
        self.assertEqual(ka.auto_calls_pending({f"ping:{key}"}), [])                  # consumed once

    def test_a_ping_is_read_as_soon_as_its_request_is_done_not_after_the_verify_wait(self):
        """The record is stored with the call right after the request; while the verify wait runs (the 90-s
        sleep) a sampler reading in between already finds it, and a ping still without a call waits."""
        self.reply = subprocess.CompletedProcess([], 0, self.USAGE_JSON, "")
        self.after = NIGHT + FIVE
        key = schedule.start_key(NIGHT)
        seen = []
        ka._sleep = lambda secs: seen.append(ka.auto_calls_pending(set()))            # the sampler reads during the wait
        self.start()
        self.assertEqual([[i for i, _ in got] for got in seen], [[f"ping:{key}"]])
        self.assertNotIn("unlogged", seen[0][0][1])
        # a ping that is still "sending" (no call yet) is not listed, nor consumed
        rec = dict(self.pings()[key])
        rec.pop("call")
        rec["status"] = "sending"
        rec["at"] = datetime.now(timezone.utc).isoformat()
        st = ka.load_state()
        st["window_pings"][key] = rec
        ka.save_state(st)
        self.assertEqual(ka.auto_calls_pending(set()), [])
        rec["at"] = (datetime.now(timezone.utc) - ka.PING_SENDING_STALE - timedelta(minutes=1)).isoformat()   # lost
        st["window_pings"][key] = rec
        ka.save_state(st)
        self.assertEqual([(i, c.get("unlogged")) for i, c in ka.auto_calls_pending(set())], [(f"ping:{key}", True)])

    def test_a_ping_without_usage_is_listed_as_unlogged(self):
        self.after = NIGHT + FIVE
        self.start()                                                     # OK_JSON carries no usage
        got = ka.auto_calls_pending(set())
        self.assertEqual([(c["kind"], c.get("unlogged")) for _i, c in got], [("window_ping", True)])
        self.reply = subprocess.TimeoutExpired(["claude"], ka.WINDOW_PING_TIMEOUT)   # a timeout: no call, still listed
        self.ping_at = S2 + timedelta(seconds=30)
        self.start(at=S2 + timedelta(seconds=5))
        got = ka.auto_calls_pending({i for i, _c in got})
        self.assertEqual([(i, c.get("unlogged")) for i, c in got], [(f"ping:{schedule.start_key(S2)}", True)])


class PokeUsage(unittest.TestCase):
    """The token-refresh request's usage (keepalive.poke_auth -> record_poke) for the sampler's split."""

    def test_poke_records_usage_or_unlogged(self):
        testenv.clear_settings()
        now = datetime(2026, 11, 5, 3, 0, tzinfo=timezone.utc)
        usage = ('{"is_error": false, "result": "OK", "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0, '
                 '"cache_read_input_tokens": 3000, "output_tokens": 4}, "modelUsage": {"claude-haiku-5-5": {}}}')
        st = ka._load_usage_state()
        st.pop("poke_at", None)
        st["pokes"] = []
        ka._save_usage_state(st)
        with mock.patch.object(ka.host, "run_on_host", return_value=subprocess.CompletedProcess([], 0, usage, "")):
            ka.poke_auth(now=now)
        with mock.patch.object(ka.host, "run_on_host", side_effect=subprocess.TimeoutExpired(["claude"], 180)):
            ka.poke_auth(now=now + timedelta(hours=1))
        got = [(i, c) for i, c in ka.auto_calls_pending(set()) if i.startswith("poke:")]
        self.assertEqual([c["kind"] for _i, c in got], ["token_refresh", "token_refresh"])
        self.assertEqual(got[0][1]["models"]["claude-haiku-5-5"], {"input": 1, "write": 0, "write_5m": 0, "read": 3000, "output": 4})
        self.assertTrue(got[1][1]["unlogged"])
        self.assertEqual([i for i, _c in ka.auto_calls_pending({i for i, _c in got}) if i.startswith("poke:")], [])


if __name__ == "__main__":
    unittest.main()
