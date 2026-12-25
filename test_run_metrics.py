#!/usr/bin/env python3
"""Offline tests for run_metrics.py (D-207: how long an AFClaude run takes to fill the session
limit): the pure compute_run() (full fill, early end with extrapolation, stale rows, a run
crossing the session reset, an ongoing run), fires -> runs, readings, update() on temp files
(backfill, final rows kept), the summary, the watcher's extra readings and the hooks in
keepalive.py / usage_sampler.py / export_quickview.py. Never touches the live data/."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import run_metrics as rm  # noqa: E402
import keepalive as ka  # noqa: E402
import afclaude_config  # noqa: E402

UTC = timezone.utc
F = datetime(2026, 10, 8, 2, 0, 5, tzinfo=UTC)          # a fire at the 04:00 Berlin session-window start
WEND = datetime(2026, 10, 8, 7, 0, tzinfo=UTC)          # its session window ends 5 h later
WRESET = datetime(2026, 10, 8, 17, 0, tzinfo=UTC)       # the weekly reset
SID = "00000000-0000-4000-8000-000000000001"


def M(m):
    return F + timedelta(minutes=m)


def rd(minute, session, weekly, wend=WEND, stale=False, src="sampler", own=None, other=None, fetched=None):
    t = M(minute)
    return {"t": fetched or t, "at": t, "src": src, "session": session,
            "session_resets_at": wend if session else None, "weekly": weekly, "weekly_resets_at": WRESET,
            "stale": stale, "own": own, "other": other, "since": t - timedelta(minutes=15)}


def run(at=F, usage=None, kind="window-start", rid="window-start-2026-10-08-s2"):
    return {"run_id": rid, "at": at, "kind": kind, "session": SID, "usage": usage, "fires": [rid]}


def every(a, b, step=2):
    return [M(x) for x in range(a, b + 1, step)]


class ComputeRun(unittest.TestCase):
    def test_full_fill_ends_at_the_limit_notice(self):
        reads = [rd(-5, 0, 70)] + [rd(m, p, w) for m, p, w in
                                   ((15, 20, 73), (30, 41, 76), (45, 62, 79), (60, 84, 82), (75, 98, 85))]
        reads.append(rd(90, 100, 85.5))                      # the reading after the notice
        hit = M(80)
        r = rm.compute_run(run(), reads, every(0, 80), [(hit, "session")], now=M(200))
        self.assertEqual((r["end_reason"], r["limit_kind"], r["final"], r["ongoing"]), ("limit", "session", True, False))
        self.assertEqual(r["end"], hit.isoformat())
        self.assertEqual((r["session_start_pct"], r["session_end_pct"], r["session_delta"]), (0.0, 100.0, 100.0))
        self.assertEqual((r["t100_min"], r["t100_source"], r["fill_min"]), (80.0, "limit-notice", 80.0))
        # 95% between 84% at 60 min and 98% at 75 min: 60 + 15 * 11/14
        self.assertAlmostEqual(r["t95_min"], 60 + 15 * 11 / 14, places=1)
        self.assertEqual(r["rate_pct_per_h"], 75.0)          # 100 % in 80 min
        self.assertEqual(r["empty_to_full_min"], 80.0)
        self.assertIsNone(r["fill_min_est"])
        self.assertEqual((r["weekly_start_pct"], r["weekly_end_pct"], r["weekly_delta"]), (70, 85.5, 15.5))
        self.assertEqual(r["window_end"], WEND.isoformat())
        self.assertFalse(r["window_end_estimated"])
        self.assertEqual(r["trajectory"][0], [15.0, 20, 73])
        self.assertEqual(r["readings"], 6)

    def test_weekly_delta_across_a_one_off_reset(self):
        """§3.5: the weekly meter drops 90 -> 3 during the run with its reset time unchanged:
        the delta = 80 -> 90 plus 0 -> 6, the end % = the meter at the end."""
        reads = [rd(-5, 0, 80), rd(15, 20, 85), rd(30, 40, 90), rd(45, 60, 3), rd(60, 70, 6)]
        r = rm.compute_run(run(), reads, every(0, 60), [], now=M(300))
        self.assertEqual((r["weekly_start_pct"], r["weekly_end_pct"], r["weekly_delta"]), (80, 6, 16))

    def test_full_fill_from_readings_without_a_notice(self):
        reads = [rd(-5, 0, 70), rd(30, 50, 76), rd(60, 90, 82), rd(75, 100, 84)]
        r = rm.compute_run(run(), reads, None, [], now=M(300))
        self.assertEqual((r["end_reason"], r["limit_kind"], r["t100_source"]), ("limit", "session", "readings"))
        self.assertEqual(r["fill_min"], 75.0)                # the first reading at 100%
        self.assertAlmostEqual(r["t95_min"], 67.5, places=1)

    def test_early_end_is_extrapolated(self):
        """Idle after its last turn at 40 min with 30%: the reading after the end still counts
        (the meter lags), the rate is 30 %/40 min = 45 %/h, full ~ 133 min, 95% ~ 127 min."""
        reads = [rd(-3, 0, 60), rd(15, 12, 62), rd(30, 25, 64), rd(45, 30, 65), rd(60, 30, 65), rd(120, 55, 70)]
        r = rm.compute_run(run(), reads, every(0, 40), [], now=M(300))
        self.assertEqual((r["end_reason"], r["end"]), ("idle", M(40).isoformat()))
        self.assertEqual(r["duration_min"], 40.0)
        self.assertEqual((r["session_end_pct"], r["weekly_end_pct"], r["weekly_delta"]), (30, 65, 5))
        self.assertEqual(r["rate_pct_per_h"], 45.0)
        self.assertIsNone(r["fill_min"])
        self.assertAlmostEqual(r["fill_min_est"], 133.3, places=1)
        self.assertAlmostEqual(r["t95_min_est"], 126.7, places=1)
        self.assertAlmostEqual(r["empty_to_full_min"], 133.3, places=1)
        self.assertEqual([p[0] for p in r["trajectory"]], [15.0, 30.0, 45.0])   # later user use: not the run's
        self.assertTrue(r["final"])

    def test_stale_rows_are_skipped_and_counted(self):
        """A frozen cache (usage_stale) at 90% must neither fill the run nor end it."""
        reads = [rd(-3, 0, 60), rd(15, 90, 95, stale=True), rd(30, 20, 63), rd(45, 99, 99, stale=True),
                 rd(60, 40, 66)]
        r = rm.compute_run(run(), reads, every(0, 60), [], now=M(120))
        self.assertEqual(r["stale_skipped"], 2)
        self.assertEqual(r["end_reason"], "idle")
        self.assertEqual(r["session_end_pct"], 40)
        self.assertIsNone(r["t95_min"])
        self.assertEqual(r["rate_pct_per_h"], 40.0)
        self.assertEqual([p[1] for p in r["trajectory"]], [20, 40])

    def test_run_crossing_the_session_reset(self):
        """A run that starts in an older window (35% at the fire, window ends at 90 min) and keeps
        working: it is measured up to the window end; the readings of the next window are not
        part of it (the % drops), the rate covers the in-window part only."""
        wend = datetime(2026, 10, 8, 3, 30, tzinfo=UTC)      # 90 min after the fire, a whole minute
        reads = [rd(-2, 35, 50, wend=wend), rd(30, 55, 54, wend=wend), rd(60, 75, 58, wend=wend),
                 rd(85, 92, 61, wend=wend), rd(105, 8, 63, wend=M(390)), rd(120, 15, 64, wend=M(390))]
        r = rm.compute_run(run(), reads, every(0, 200), [], now=M(400))
        self.assertEqual((r["end_reason"], r["end"]), ("window-end", wend.isoformat()))
        self.assertTrue(r["active_after_window_end"])
        self.assertEqual((r["session_start_pct"], r["session_end_pct"]), (35, 92))
        self.assertEqual(r["readings"], 3)
        self.assertEqual(r["rate_pct_per_h"], 40.2)          # 57 % in 85 min
        self.assertAlmostEqual(r["fill_min_est"], 97.0, places=0)   # (100-35) at 40.2 %/h
        self.assertEqual(r["weekly_delta"], 11)
        self.assertIsNone(r["fill_min"])

    def test_reading_before_the_reset_counts_as_zero(self):
        """The last reading before the fire still shows the old window (reset at the fire): 0%."""
        reads = [rd(-10, 80, 50, wend=M(-1)), rd(30, 20, 53, wend=M(299))]
        r = rm.compute_run(run(), reads, every(0, 30), [], now=M(100))
        self.assertEqual(r["session_start_pct"], 0.0)
        self.assertEqual(r["window_end"], datetime(2026, 10, 8, 6, 59, tzinfo=UTC).isoformat())   # to the minute

    def test_fire_snapshot_and_ongoing_run(self):
        usage = {"fetched_at": (F - timedelta(seconds=20)).isoformat(),
                 "session": {"percent": 4.0, "resets_at": None},
                 "weekly": {"percent": 70.0, "resets_at": WRESET.isoformat()}}
        reads = [rd(-14, 0, 69), rd(15, 24, 73), rd(20, 30, 74, src="watcher")]
        r = rm.compute_run(run(usage=usage), reads, every(0, 22), [], now=M(25))
        self.assertTrue(r["ongoing"])
        self.assertFalse(r["final"])
        self.assertEqual((r["end_reason"], r["duration_min"]), ("ongoing", 25.0))
        self.assertEqual((r["session_start_pct"], r["weekly_start_pct"]), (4.0, 70.0))   # the fire's snapshot
        self.assertEqual(r["rate_pct_per_h"], 78.0)          # 26 % in 20 min
        self.assertAlmostEqual(r["fill_min_est"], 73.8, places=1)
        self.assertTrue(r["window_end_estimated"] is False)  # from the 15-min reading

    def test_no_reply_and_no_data(self):
        r = rm.compute_run(run(), [], [], [], now=M(60))
        self.assertEqual((r["end_reason"], r["duration_min"], r["rate_pct_per_h"]), ("idle", 0.0, None))
        self.assertTrue(r["window_end_estimated"])
        r = rm.compute_run(run(), [], None, [], now=M(60))   # no transcript: ongoing until the window end
        self.assertTrue(r["ongoing"])
        r = rm.compute_run(run(), [], None, [], now=M(301))
        self.assertEqual(r["end_reason"], "window-end")

    def test_weekly_limit_and_next_run(self):
        reads = [rd(-2, 0, 96), rd(15, 30, 99), rd(25, 40, 100)]
        r = rm.compute_run(run(), reads, every(0, 24), [(M(24), "weekly")], now=M(120))
        self.assertEqual((r["end_reason"], r["limit_kind"], r["weekly_end_pct"], r["weekly_delta"]),
                         ("limit", "weekly", 100.0, 4.0))
        self.assertIsNone(r["t100_min"])
        r = rm.compute_run(run(), [rd(-2, 0, 50)], every(0, 300), [], now=M(400), next_fire=M(100))
        self.assertEqual((r["end_reason"], r["end"]), ("next-run", M(100).isoformat()))

    def test_clean_stop_ends_the_run_while_the_owner_chats_on(self):
        """D-224: the task-manager's --run-stopped at 60 min ends the run there, although the
        session is written until 120 min (the owner chatting); a stop before the fire is the
        previous run's; the reading right after the stop still counts (the meter lags)."""
        reads = [rd(-2, 0, 50), rd(30, 40, 55), rd(55, 80, 60), rd(70, 85, 61), rd(110, 90, 63)]
        r = rm.compute_run(run(), reads, every(0, 120), [], now=M(200), stops=[M(-30), M(60)])
        self.assertEqual((r["end_reason"], r["end"], r["ongoing"]), ("stopped", M(60).isoformat(), False))
        self.assertEqual(r["session_end_pct"], 85)                            # not the owner's 90
        r = rm.compute_run(run(), reads, every(0, 120), [], now=M(50), stops=[M(60)])
        self.assertTrue(r["ongoing"])                                          # not stopped yet
        r = rm.compute_run(run(), reads, every(0, 120), [], now=M(200), stops=[M(-30)])
        self.assertEqual((r["end_reason"], r["end"]), ("idle", M(120).isoformat()))
        r = rm.compute_run(run(), reads, every(0, 40), [], now=M(200), stops=[M(60)])
        self.assertEqual((r["end_reason"], r["end"]), ("idle", M(40).isoformat()))   # the earliest end wins


class WorkEnd(unittest.TestCase):
    """D-310: the run's work (work_end) goes on after its end while a worker the run started is in
    flight and through the task-manager's turns on it; the run's end itself (the dashboard's
    "stopped", D-224) stays."""
    READS = [rd(-2, 0, 50), rd(30, 40, 55), rd(55, 80, 60)]

    def compute(self, acts, work, now, **kw):
        return rm.compute_run(run(), self.READS, acts, [], now=now, work=work, **kw)

    def test_a_worker_in_flight_after_the_stop_keeps_the_work_going(self):
        """Stopped at 60 while a background worker launched at 30 runs until 100 (no write from
        70 to 100: a long command); the turn on its notification ends at 102."""
        work = {"tasks": [(M(30), M(100), False)], "prompts": [(F, False), (M(100), False)]}
        acts = every(0, 70) + [M(100), M(101), M(102)]
        r = self.compute(acts, work, M(90), stops=[M(60)])
        self.assertEqual((r["end_reason"], r["end"]), ("stopped", M(60).isoformat()))
        self.assertEqual((r["work_ongoing"], r["final"]), (True, False))
        r = self.compute(acts[:-3], dict(work, tasks=[(M(30), None, False)]), M(90), stops=[M(60)])
        self.assertEqual((r["work_end"], r["work_ongoing"]), (M(90).isoformat(), True))   # still running now
        r = self.compute(acts, work, M(200), stops=[M(60)])
        self.assertEqual((r["end_reason"], r["work_end"], r["work_ongoing"], r["final"]),
                         ("stopped", M(102).isoformat(), False, True))
        r = self.compute(acts, work, M(120), stops=[M(60)])
        self.assertFalse(r["final"])                          # final only FINAL_AFTER after the work's end

    def test_all_idle_ends_the_work_with_the_run(self):
        work = {"tasks": [(M(10), M(20), False)], "prompts": [(F, False)]}
        r = self.compute(every(0, 40), work, M(200))
        self.assertEqual((r["end_reason"], r["end"], r["work_end"], r["work_ongoing"]),
                         ("idle", M(40).isoformat(), M(40).isoformat(), False))
        r = self.compute(every(0, 70) + [M(80)], {"tasks": [], "prompts": [(F, False), (M(75), True)]},
                         M(200), stops=[M(60)])
        self.assertEqual(r["work_end"], M(70).isoformat())   # the owner's prompt after the stop: their chat
        r = self.compute(every(0, 40), None, M(200))
        self.assertEqual(r["work_end"], r["end"])            # no workers known: the run's end

    def test_the_owners_workers_and_a_silent_one_do_not_count(self):
        """A worker launched in the owner's turn after the stop is the owner's chat; a worker with
        no transcript write for WORK_SILENCE (a dead process) ends the work at the last write."""
        work = {"tasks": [(M(65), M(150), True)], "prompts": [(F, False), (M(64), True)]}
        r = self.compute(every(0, 60) + [M(64), M(65), M(150)], work, M(300), stops=[M(60)])
        self.assertEqual(r["work_end"], M(60).isoformat())
        work = {"tasks": [(M(30), M(200), False)], "prompts": [(F, False)]}
        r = self.compute(every(0, 70) + [M(200)], work, M(300), stops=[M(60)])
        self.assertEqual(r["work_end"], M(70).isoformat())
        r = self.compute(every(0, 70), {"tasks": [(M(30), None, False)], "prompts": []}, M(300), stops=[M(60)])
        self.assertEqual((r["work_end"], r["work_ongoing"]), (M(70).isoformat(), False))

    def test_a_timer_does_not_make_the_owners_chat_the_runs(self):
        """D-309's keep-warm timer (re-armed after the stop, finishing at 90 and re-armed until
        120) carries the work through the task-manager's own turns, but the owner's prompt at 95
        ends it; a real worker in flight would carry the owner's turn too."""
        timer = [(M(30), M(90), False, True), (M(91), M(120), False, True)]
        work = {"tasks": timer, "prompts": [(F, False), (M(90), False), (M(95), True)]}
        acts = every(0, 70) + [M(90), M(91), M(95), M(96), M(110)]
        r = self.compute(acts, work, M(300), stops=[M(60)])
        self.assertEqual(r["work_end"], M(91).isoformat())
        r = self.compute(acts, dict(work, tasks=[(M(30), M(90), False, True), (M(91), M(120), False, False)]),
                         M(300), stops=[M(60)])
        self.assertEqual(r["work_end"], M(110).isoformat())   # a real worker: the owner's chat is the run's
        self.assertTrue(rm.is_timer("t=$(( $(date -d '12:00 UTC' +%s) - $(date +%s) )); sleep $t; echo \"a; b\""))
        self.assertTrue(rm.is_timer('while [ "$(date +%H%M)" -lt 0901 ]; do sleep 30; done; TZ=Europe/Berlin date +%H:%M'))
        self.assertFalse(rm.is_timer("sleep 660 && python3 tools/deploy.py"))
        self.assertFalse(rm.is_timer("pytest -q"))

    def test_the_next_run_caps_the_work(self):
        work = {"tasks": [(M(30), None, False)], "prompts": []}
        r = self.compute(every(0, 120), work, M(200), stops=[M(60)], next_fire=M(90))
        self.assertEqual((r["work_end"], r["work_ongoing"]), (M(90).isoformat(), False))


class MainWork(unittest.TestCase):
    """D-310: main_work() reads the background workers and the prompts' kinds from a transcript."""
    def test_launches_completions_and_owner_turns(self):
        def user(m, content, **kw):
            return {"type": "user", "timestamp": M(m).isoformat(), "message": {"role": "user", "content": content}, **kw}
        res = [{"type": "tool_result", "content": "x"}]
        entries = [
            user(0, "[keep-alive] continue"),
            user(1, res, toolUseResult={"backgroundTaskId": "b1"}),
            user(2, res, toolUseResult={"status": "async_launched", "agentId": "a1"}),
            {"type": "assistant", "timestamp": M(3).isoformat(), "message": {"content": [
                {"type": "tool_use", "id": "u1", "name": "Bash", "input": {"command": "sleep 1800; date", "run_in_background": True}}]}},
            user(3, [{"type": "tool_result", "tool_use_id": "u1", "content": "x"}], toolUseResult={"backgroundTaskId": "b2"}),
            {"type": "queue-operation", "operation": "enqueue", "timestamp": M(10).isoformat(),
             "content": "<task-notification> <task-id>b1</task-id> done"},
            user(11, "<task-notification> <task-id>b1</task-id> done", origin={"kind": "task-notification"}),
            user(20, 'Another Claude session sent a message: <agent-message from="a1"> report', origin={"kind": "peer"}),
            user(30, "what about X?", origin={"kind": "human"}),
            user(31, res, toolUseResult={"backgroundTaskId": "b3"}),
            {"type": "assistant", "timestamp": M(40).isoformat(),
             "message": {"content": [{"type": "tool_use", "name": "TaskStop", "input": {"task_id": "b2"}}]}},
            user(41, res, toolUseResult={"backgroundTaskId": "s1"}, isSidechain=True),
        ]
        w = rm.main_work(entries, F, M(100))
        self.assertEqual(w["tasks"], [(M(1), M(10), False, False), (M(2), M(20), False, False),
                                      (M(3), M(40), False, True), (M(31), None, True, False)])   # b2: a timer
        self.assertEqual(w["prompts"], [(M(0), False), (M(11), False), (M(20), False), (M(30), True)])

    def test_a_message_typed_during_a_turn_is_the_owners(self):
        def queued(m, prompt, **origin):
            return {"type": "attachment", "timestamp": M(m).isoformat(),
                    "attachment": {"type": "queued_command", "prompt": prompt, "origin": origin}}
        entries = [
            {"type": "user", "timestamp": M(0).isoformat(), "message": {"role": "user", "content": "[keep-alive] go on"}},
            queued(1, "<task-notification> <task-id>b0</task-id>", kind="task-notification"),
            queued(2, '<agent-message from="a0"> report', kind="peer"),
            queued(5, [{"type": "text", "text": "build that too"}], kind="human"),
            {"type": "user", "timestamp": M(6).isoformat(), "toolUseResult": {"status": "async_launched", "agentId": "a1"},
             "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}}]
        w = rm.main_work(entries, F, M(100))
        self.assertEqual(w["prompts"], [(M(0), False), (M(5), True)])
        self.assertEqual(w["turns"], [(M(0), "keepalive"), (M(5), "owner")])
        self.assertEqual(w["tasks"], [(M(6), None, True, False)])


class FiresAndReadings(unittest.TestCase):
    def test_fire_kind(self):
        self.assertEqual(rm.fire_kind("window-start-2026-10-08-s2"), "window-start")
        self.assertEqual(rm.fire_kind("window-start-2026-10-08", {"reason": "window start (postponed), X"}),
                         "postponed-start")
        self.assertEqual(rm.fire_kind("last-mile-2026-10-08T17:00:00+00:00-s2"), "last-stretch")
        self.assertEqual(rm.fire_kind("manual-now-2026-09-29T09:23:01+00:00"), "manual")
        self.assertEqual(rm.fire_kind("window-start-2026-09-29-manualtest"), "manual")

    def test_fires_and_grouping(self):
        st1 = {"handled": {
            "a": {"at": "2026-10-01T12:00:32+00:00", "result": "continued-in-place", "reason": "x"},
            "b": {"at": "2026-10-01T12:01:48+00:00", "result": "continued-in-place"},   # the duplicate slot fire
            "c": {"at": "2026-10-01T23:00:00+00:00", "result": "dry-run"},
            "d": {"at": "2026-10-01T23:05:00+00:00", "result": "preflight-failed"},
            "e": {"at": "2026-10-02T02:00:00+00:00", "result": "no-reply-within-timeout", "session": "s2"}}}
        st2 = {"handled": {"a": {"at": "2026-10-01T12:00:32+00:00", "result": "continued-in-place"}}}
        fires = rm.fires_from_states([st1, st2], default_session="s1")
        self.assertEqual([f["key"] for f in fires], ["a", "b", "e"])
        self.assertEqual(fires[2]["session"], "s2")
        runs = rm.group_fires(fires)
        self.assertEqual([(r["run_id"], r["fires"]) for r in runs], [("a", ["a", "b"]), ("e", ["e"])])

    def test_readings_stale_and_dedup(self):
        row = {"at": "2026-10-08T02:15:00+00:00",
               "usage": {"fetched_at": "2026-10-08 02:15:03+00:00", "session": {"percent": 20.0, "resets_at": "2026-10-08 07:00:00.3+00:00"},
                         "weekly": {"percent": 73.0, "resets_at": "2026-10-08 17:00:00+00:00"}},
               "own_w_tokens": 100, "other_w_tokens": 5}
        r = rm.reading_from_sample(row)
        self.assertEqual((r["session"], r["weekly"], r["stale"], r["own"]), (20.0, 73.0, False, 100.0))
        old = dict(row, usage=dict(row["usage"], fetched_at="2026-10-07 22:00:00+00:00"))
        self.assertTrue(rm.reading_from_sample(old)["stale"])          # older rows: the age test
        flagged = dict(row, usage=dict(row["usage"], stale=True))
        self.assertTrue(rm.reading_from_sample(flagged)["stale"])
        self.assertIsNone(rm.reading_from_sample({"at": "2026-10-08T02:15:00+00:00", "usage": {}}))
        w = rm.reading_from_watch({"at": "2026-10-08T02:15:30+00:00", "fetched_at": "2026-10-08T02:15:03+00:00",
                                   "session_pct": 20.0, "session_resets_at": "2026-10-08T07:00:00+00:00",
                                   "weekly_pct": 73.0, "stale": False})
        w2 = rm.reading_from_watch({"at": "2026-10-08T02:20:00+00:00", "fetched_at": "2026-10-08T02:20:01+00:00",
                                    "session_pct": 22.0, "weekly_pct": 73.0})
        merged = rm.merge_readings([w, r, w2])
        self.assertEqual([(x["src"], x["session"]) for x in merged], [("sampler", 20.0), ("watcher", 22.0)])


def _write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def sample_row(minute, session, weekly, wend=WEND, stale=False):
    t = M(minute)
    u = {"rc": 0, "fetched_at": str(t + timedelta(seconds=3)),
         "session": {"percent": session, "resets_at": str(wend) if session else None},
         "weekly": {"percent": weekly, "resets_at": str(WRESET)}, "stale": stale}
    return {"at": t.isoformat(), "tag": "cron", "usage": u, "own_w_tokens": 1000, "other_w_tokens": 10}


class ChatRuns(unittest.TestCase):
    """A run started in chat (D-417, chat_run.py) is booked like a fired one: a row of kind "chat"."""
    def rec(self, at, chat=None, session=SID, **kw):
        r = dict({"at": at.isoformat(), "result": "continued-in-place", "session": session}, **kw)
        return dict(r, kind="chat", reason=chat) if chat else r

    def fires(self, **handled):
        return [(f["key"], f["kind"], f["by_owner"]) for f in rm.fires_from_states([{"handled": handled}])]

    def test_kinds_and_who_started_it(self):
        import chat_run
        self.assertEqual(rm.fire_kind("chat-run-x", {"kind": "chat"}), "chat")
        self.assertEqual(self.fires(**{
            "chat-run-a": self.rec(F, chat_run.BY_OWNER), "window-start-b": self.rec(M(400)),
            "chat-run-c": self.rec(M(700), chat_run.WENT_ON), "chat-run-d": self.rec(M(1000), chat_run.WENT_ON),
            "chat-run-e": self.rec(M(1300), chat_run.BY_OWNER), "chat-run-f": self.rec(M(1600), chat_run.WENT_ON)}),
            [("chat-run-a", "chat", True), ("window-start-b", "window-start", False),
             ("chat-run-c", "chat", False), ("chat-run-d", "chat", False),       # went on after the fired run
             ("chat-run-e", "chat", True), ("chat-run-f", "chat", True)])        # went on after the owner's

    def test_went_on_looks_at_its_own_session_and_without_a_run_before_is_the_owners(self):
        import chat_run
        self.assertEqual(self.fires(**{"window-start-b": self.rec(F, session="other"),
                                       "chat-run-c": self.rec(M(400), chat_run.WENT_ON)})[1], ("chat-run-c", "chat", True))

    def test_an_owners_run_first_seen_late_is_not_the_fired_ones(self):
        import chat_run
        got = self.fires(**{"window-start-b": self.rec(F), "chat-run-c": self.rec(M(700), chat_run.BY_OWNER_EARLIER),
                            "chat-run-d": self.rec(M(1000), chat_run.WENT_ON)})
        self.assertEqual([by for *_, by in got], [False, True, True])

    def test_the_fill_time_line_leaves_them_out_as_the_fill_up_does(self):
        import fillup
        rows = [{"kind": k, "start": M(i).isoformat(), "rate_pct_per_h": r, "empty_to_full_min": 6000 / r, "fill_min": 6000 / r}
                for i, (k, r) in enumerate((("window-start", 25), ("chat", 80), ("chat", 90)))]
        got = rm.summary(rows)
        self.assertEqual((got["n"], got["n_rated"], got["median_empty_to_full_min"], got["median_fill_min"], got["n_fills"]),
                         (3, 1, 240, 240, 1))
        self.assertEqual(fillup.fill_rate(rows)[0], 25.0)
        self.assertEqual(got["last"]["kind"], "chat")
        self.assertIsNone(rm.summary(rows[1:])["median_empty_to_full_min"])

    def test_went_on_across_a_clear_keeps_the_origin(self):
        """Fired, cleared mid-run at 150k (D-328), still going past its session length: AFClaude's own run."""
        import chat_run
        cleared = {"old": {"to": "mid", "at": M(100).isoformat()}, "mid": {"to": SID, "at": M(200).isoformat()}}
        for first, by_owner in ((self.rec(F, session="old"), False), (self.rec(F, chat_run.BY_OWNER, session="old"), True)):
            handled = {"first": first, "chat-run-c": self.rec(M(320), chat_run.WENT_ON),
                       "chat-run-d": self.rec(M(620), chat_run.WENT_ON, session="other")}
            for states in ([{"handled": handled, "cleared": cleared}], [{"handled": handled}, {"cleared": cleared}]):
                got = {f["key"]: f["by_owner"] for f in rm.fires_from_states(states)}
                self.assertEqual(got, {"first": by_owner, "chat-run-c": by_owner, "chat-run-d": True})

    def test_a_chat_run_is_never_merged_with_another_fire(self):
        import chat_run
        fires = rm.fires_from_states([{"handled": {"chat-run-a": self.rec(F, chat_run.BY_OWNER),
                                                   "window-start-b": self.rec(M(5)), "chat-run-c": self.rec(M(9), chat_run.BY_OWNER)}}])
        self.assertEqual([g["fires"] for g in rm.group_fires(fires)], [["chat-run-a"], ["window-start-b"], ["chat-run-c"]])

    def test_the_snapshot_taken_when_it_was_noted_is_no_start_value(self):
        """The record comes minutes after the owner's message: its reading already has the run's use."""
        usage = {"fetched_at": M(16).isoformat(), "session": {"percent": 30.0, "resets_at": WEND.isoformat()},
                 "weekly": {"percent": 75.0, "resets_at": WRESET.isoformat()}}
        r = rm.compute_run(dict(run(), kind="chat", by_owner=True, usage=usage), [rd(-3, 10, 70), rd(30, 40, 77)],
                           every(0, 40), [], now=M(300))
        self.assertEqual((r["kind"], r["by_owner"], r["session_start_pct"], r["weekly_start_pct"]), ("chat", True, 10, 70))
        early = dict(usage, fetched_at=M(-1).isoformat())
        r = rm.compute_run(dict(run(), kind="chat", by_owner=True, usage=early), [rd(30, 40, 77)], every(0, 40), [], now=M(300))
        self.assertEqual(r["session_start_pct"], 30.0)
        self.assertFalse(rm.compute_run(run(), [], None, [], now=M(300))["by_owner"])


class ChatRunAfterAFiredOne(unittest.TestCase):
    """A run AFClaude started works on while the owner orders work in chat (independent review of D-417's booking):
    its own work stays AFClaude's in the forecast (D-325), and the split counts nothing twice. The meter rises by 2 % per
    15 min for 4 h, the run's worker reports after 3 h 55 min."""
    T = datetime(2026, 10, 6, 8, tzinfo=UTC)                # Tue 10:00 Berlin
    RESET = datetime(2026, 10, 8, 7, tzinfo=UTC)
    A, B = "a" * 8 + "-1", "b" * 8 + "-1"

    def at(self, minutes):
        return self.T + timedelta(minutes=minutes)

    def book(self, chat=None, stop=None, worker=235, other=None):
        """The fired run of session A at 08:00, stopped after `stop` min; the owner's run at 09:00 in session `chat`;
        `other`: the tokens of the owner's other use in each sample.
        -> (the rows, the forecast's user and design part, the booked run and design part)."""
        import chat_run
        import limit_ratio
        import pacing as pm
        own = {"tokens": {"claude-sonnet-5": {"out": 100, "think": 0}}}
        samples = [{"at": self.at(15 * i).isoformat(), "activity": {"own": own if i else {}, "other": other or {}},
                    "usage": {"weekly": {"percent": 2.0 * i, "resets_at": self.RESET.isoformat()}}} for i in range(17)]
        handled = {"window-start-a": {"at": self.T.isoformat(), "result": "continued-in-place", "session": self.A}}
        if chat:
            handled["chat-run-b"] = {"at": self.at(60).isoformat(), "result": "continued-in-place", "session": chat,
                                     "kind": "chat", "reason": chat_run.BY_OWNER}
        state = {"handled": handled, "run_stops": {self.at(stop).isoformat(): self.A} if stop else {}}

        def activity(sid, lo, hi):
            tasks = [(self.at(20), self.at(worker), False, False)] if sid == self.A else []
            prompts = [(self.T, False)] if sid == self.A else []
            if sid == chat:
                prompts.append((self.at(60), True))
            return [t for t in map(self.at, range(0, 241, 5)) if lo <= t <= hi], [], {"tasks": tasks, "prompts": prompts}
        with tempfile.TemporaryDirectory() as d:
            sp, sa = os.path.join(d, "state.json"), os.path.join(d, "samples.jsonl")
            with open(sp, "w") as fh:
                json.dump(state, fh)
            _write(sa, samples)
            rows = rm.update(now=self.at(540), out_path=os.path.join(d, "runs.jsonl"), state_paths=[sp], samples_path=sa,
                             watch_path=os.path.join(d, "none"), projects_dir=d, session="x", activity_fn=activity)
        split = pm.cycle_split(samples, limit_ratio.combine_spans(rows, [], self.RESET), self.RESET)
        return (rows, sum(v for *_, v in pm.user_intervals(samples, [], rows)),
                sum(v for *_, v in pm.clean_design_intervals(samples, [], rows)), split["run_pct"], split["design_pct"])

    def test_the_fired_runs_work_stays_its_own_in_the_forecast(self):
        for name, args in (("no chat", {}), ("no chat, stopped", {"stop": 50}),
                           ("the owner's run in another session", {"chat": self.B}),
                           ("in the same session, the workers go on", {"chat": self.A, "stop": 50})):
            with self.subTest(name):
                rows, user, design, run, booked = self.book(**args)
                self.assertEqual((user, design), (0.0, 0.0))
                self.assertEqual((run, booked), (32.0, 0.0))                     # of 32 %: nothing counted twice
                self.assertTrue(all(r["final"] for r in rows))

    def test_the_owners_other_use_beside_it_counts_as_without_the_chat(self):
        """The booked row ends at the owner's run; in the forecast the fired run itself goes on to its own end, not
        only its workers (whose tail is split with the owner's other use)."""
        other = {"tokens": {"claude-sonnet-5": {"out": 100, "think": 0}}}
        alone = self.book(other=other)[1:3]
        rows, *got = self.book(other=other, chat=self.A)
        self.assertEqual((rows[0]["end_reason"], rows[0]["forecast_end"]), ("next-run", rm.iso(self.at(240))))
        self.assertEqual(tuple(got[:2]), alone)

    def test_the_booked_rows(self):
        (fired, chat), *_ = self.book(chat=self.A, stop=50)
        self.assertEqual((fired["end"], fired["work_end"]), (rm.iso(self.at(50)), rm.iso(self.at(60))))
        self.assertEqual(fired["forecast_work_end"], rm.iso(self.at(235)))        # its worker's report
        self.assertNotIn("forecast_work_end", chat)
        (fired, chat), *_ = self.book(chat=self.B)
        self.assertEqual((fired["end"], fired["end_reason"]), (rm.iso(self.at(240)), "idle"))
        self.assertNotIn("forecast_work_end", fired)

    def test_the_owners_run_after_it_stays_in_the_owners_part(self):
        """The fired run is over when the owner writes: the forecast sees chat from 09:00 on, the booking a run."""
        rows, user, design, run, booked = self.book(chat=self.A, stop=45, worker=30)
        self.assertEqual(rows[0]["forecast_work_end"], rm.iso(self.at(55)))
        self.assertEqual((user, design), (24.0, 24.0))
        self.assertEqual((run, booked), (32.0, 0.0))


class Update(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.state = os.path.join(d, "keepalive_state.json")
        self.samples = os.path.join(d, "samples.jsonl")
        self.watch = os.path.join(d, "run_usage.jsonl")
        self.out = os.path.join(d, "afclaude_runs.jsonl")
        self.projects = os.path.join(d, "projects")
        with open(self.state, "w") as fh:
            json.dump({"handled": {
                "window-start-2026-10-08-s2": {"at": F.isoformat(), "result": "continued-in-place", "session": SID},
                "window-start-2026-10-07": {"at": (F - timedelta(hours=5)).isoformat(), "result": "dry-run"}},
                "fires": {}}, fh)
        _write(self.samples, [sample_row(-15, 0, 70), sample_row(0, 0, 70)] +
               [sample_row(m, p, w) for m, p, w in ((15, 25, 74), (30, 50, 78), (45, 75, 82), (60, 95, 85))] +
               [sample_row(75, 100, 86), sample_row(90, 100, 86)])
        _write(self.watch, [{"at": M(50).isoformat(), "fetched_at": M(50).isoformat(), "session_pct": 83.0,
                             "session_resets_at": WEND.isoformat(), "weekly_pct": 83.0,
                             "weekly_resets_at": WRESET.isoformat(), "stale": False}])
        entries = [{"type": "user", "timestamp": F.isoformat(), "message": {"role": "user", "content": "go"}}]
        entries += [{"type": "assistant", "timestamp": M(m).isoformat(),
                     "message": {"model": "claude-opus-5-5", "content": [{"type": "text", "text": "x"}]}}
                    for m in range(1, 70, 3)]
        entries.append({"type": "assistant", "uuid": "lim", "timestamp": M(70).isoformat(), "error": "rate_limit",
                        "isApiErrorMessage": True, "message": {"model": "<synthetic>", "content": [
                            {"type": "text", "text": "You've hit your session limit · resets 7am (UTC)"}]}})
        _write(os.path.join(self.projects, "-proj", f"{SID}.jsonl"), entries)
        _write(os.path.join(self.projects, "-proj", SID, "subagents", "agent-1.jsonl"),
               [{"type": "assistant", "isSidechain": True, "timestamp": M(68).isoformat(), "message": {}}])
        for f in (os.path.join(self.projects, "-proj", f"{SID}.jsonl"),
                  os.path.join(self.projects, "-proj", SID, "subagents", "agent-1.jsonl")):
            os.utime(f, (M(71).timestamp(), M(71).timestamp()))   # written during the run (mtime >= the fire)

    def tearDown(self):
        self.tmp.cleanup()

    def up(self, now, **kw):
        return rm.update(now=now, out_path=self.out, state_paths=[self.state], samples_path=self.samples,
                         watch_path=self.watch, projects_dir=self.projects, session="fallback", **kw)

    def test_backfill_then_keep_final_rows(self):
        rows = self.up(M(30))                                 # while the run goes
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ongoing"])
        rows = self.up(M(200))                                # after it: final, from the transcript notice
        r = rows[0]
        self.assertEqual((r["end_reason"], r["limit_kind"], r["t100_min"], r["t100_source"], r["final"]),
                         ("limit", "session", 70.0, "limit-notice", True))
        self.assertEqual(r["kind"], "window-start")
        self.assertIn([50.0, 83.0, 83.0], r["trajectory"])   # the watcher's extra reading
        self.assertEqual(r["own_w_tokens"], 5000)            # sampler intervals 15..75 min
        self.assertEqual(r["user_share"], 0.01)
        with open(self.out) as fh:
            self.assertEqual(len(fh.readlines()), 1)
        kept = {k: v for k, v in r.items() if k != "resumed_final"}
        rows = self.up(M(330))                                # its 5 h are over: closed for good
        self.assertEqual((rows[0]["resumed"], rows[0]["resumed_final"]), ([], True))
        self.assertEqual({k: v for k, v in rows[0].items() if k != "resumed_final"}, kept)
        mtime = os.path.getmtime(self.out)
        calls = []
        rows2 = self.up(M(400), activity_fn=lambda *a: calls.append(a) or (None, [], None))
        self.assertEqual(rows2, rows)                         # final: not recomputed, file not rewritten
        self.assertEqual(calls, [])
        self.assertEqual(os.path.getmtime(self.out), mtime)

    def watched(self, *points, start=F, **kw):
        """Adds watcher readings (minute, session %) of the run fired at `start`."""
        with open(self.watch, "a") as fh:
            for m, p in points:
                fh.write(json.dumps(dict({"at": M(m).isoformat(), "fetched_at": M(m).isoformat(), "run_start": start.isoformat(),
                                          "session": SID, "session_pct": p, "session_resets_at": WEND.isoformat(),
                                          "weekly_pct": 90.0, "weekly_resets_at": WRESET.isoformat(), "stale": False}, **kw)) + "\n")

    def idle_at_thirty(self):
        """The run's transcript stops at 30, so its row ends idle there."""
        main = os.path.join(self.projects, "-proj", f"{SID}.jsonl")
        _write(main, [{"type": "user", "timestamp": F.isoformat(), "message": {"role": "user", "content": "go"}}] +
               [{"type": "assistant", "timestamp": M(m).isoformat(), "message": {"content": "x"}} for m in range(0, 31, 3)])
        os.remove(os.path.join(self.projects, "-proj", SID, "subagents", "agent-1.jsonl"))
        _write(self.samples, [sample_row(m, p, 70) for m, p in ((-15, 0), (0, 0), (15, 5), (30, 10))])
        _write(self.watch, [])

    def test_work_after_an_idle_end_joins_the_final_row(self):
        """The row is final long before the work goes on: it gets the readings, nothing else changes."""
        import fillup
        self.idle_at_thirty()
        first = self.up(M(70))[0]
        self.assertEqual((first["end_reason"], first["final"], first["resumed"]), ("idle", True, []))
        self.watched(*((m, 10 + (m - 100)) for m in range(100, 171, 5)))
        self.watched((175, 99), start=M(174))                 # another run's reading
        _write(self.samples, [sample_row(m, p, 70) for m, p in ((-15, 0), (0, 0), (15, 5), (30, 10), (120, 30))])  # one seen by both
        calls = []
        r = self.up(M(180), activity_fn=lambda *a: calls.append(a) or (None, [], None))[0]
        self.assertEqual({k: v for k, v in r.items() if k != "resumed"}, {k: v for k, v in first.items() if k != "resumed"})
        self.assertEqual((len(r["resumed"]), len(r["resumed"][0]), r["resumed"][0][0], r["resumed"][0][-1]),
                         (1, 15, [100.0, 10, 90.0], [170.0, 80, 90.0]))
        self.assertEqual((calls, r["resumed_final"]), ([], False))
        self.assertIsNone(fillup.best_hour(first))            # half an hour alone is too short
        self.assertAlmostEqual(fillup.best_hour(r), 60.0)

    def test_a_final_row_from_before_gets_its_resumed_work_once(self):
        self.idle_at_thirty()
        self.watched((100, 10), start=F.astimezone(rm.BERLIN))       # the same fire, written with another offset
        self.watched((105, 15))
        row = {k: v for k, v in self.up(M(400))[0].items() if not k.startswith("resumed")}
        _write(self.out, [row])
        r = self.up(M(5000))[0]
        self.assertEqual((r["resumed"], r["resumed_final"]), ([[[100.0, 10, 90.0], [105.0, 15, 90.0]]], True))

    def test_the_resumed_work_is_cut_at_pauses_and_session_resets(self):
        self.idle_at_thirty()
        self.watched((100, 20), (105, 25), (130, 26), (135, 30))
        self.watched((140, 40), session_resets_at=(WEND + timedelta(hours=5)).isoformat())     # a new window, above the old %
        self.watched((145, 0), (150, 4), session_resets_at=None)
        self.watched((155, 50), stale=True)
        self.watched((156, None))
        self.assertEqual([[p[1] for p in part] for part in self.up(M(400))[0]["resumed"]], [[20, 25], [26, 30], [40], [0, 4]])

    def test_a_chat_record_gets_a_row_and_the_final_rows_stay(self):
        import chat_run
        first = self.up(M(400))
        with open(self.state) as fh:
            st = json.load(fh)
        st["handled"]["chat-run-x"] = {"at": M(420).isoformat(), "result": "continued-in-place", "session": SID,
                                       "kind": "chat", "reason": chat_run.BY_OWNER}
        with open(self.state, "w") as fh:
            json.dump(st, fh)
        rows = self.up(M(430))
        self.assertEqual(rows[0], first[0])
        self.assertEqual((rows[1]["run_id"], rows[1]["kind"], rows[1]["by_owner"], rows[1]["start"]),
                         ("chat-run-x", "chat", True, M(420).isoformat()))

    def test_stop_marks_from_the_state(self):
        """The keepalive state's run_stops (--run-stopped, D-224) end the run of their session."""
        with open(self.state) as fh:
            st = json.load(fh)
        st["run_stops"] = {M(40).isoformat(): "another-session", M(50).isoformat(): SID}
        with open(self.state, "w") as fh:
            json.dump(st, fh)
        r = self.up(M(200))[0]
        self.assertEqual((r["end_reason"], r["end"]), ("stopped", M(50).isoformat()))

    def test_rows_are_never_dropped(self):
        _write(self.out, [{"run_id": "old-run", "start": "2026-09-01T00:00:00+00:00", "final": True}])
        rows = self.up(M(200))
        self.assertEqual([r["run_id"] for r in rows], ["old-run", "window-start-2026-10-08-s2"])

    def test_session_activity(self):
        acts, hits, work = rm.session_activity(SID, F - timedelta(minutes=1), M(300), self.projects)
        self.assertEqual(hits, [(M(70), "session")])
        self.assertIn(M(68), acts)                            # a subagent entry counts as activity
        self.assertNotIn(M(70), acts)
        self.assertEqual(work, {"tasks": [], "prompts": [(F, False)]})   # "go" has no human origin
        self.assertEqual(rm.session_activity("nope", F, M(300), self.projects), (None, [], None))

    def test_a_background_worker_after_the_stop_extends_the_work(self):
        """D-310 end to end: stopped at 30 while a background command launched at 20 runs until
        its notification at 120; the turn on it ends at 121. The run row says "stopped" at 30, the
        split (limit_ratio.combine_spans) counts the run until 121."""
        import limit_ratio
        main = os.path.join(self.projects, "-proj", f"{SID}.jsonl")
        entries = [{"type": "user", "timestamp": F.isoformat(), "message": {"role": "user", "content": "go"}}]
        entries += [{"type": "assistant", "timestamp": M(m).isoformat(), "message": {"content": "x"}} for m in range(1, 32, 3)]
        entries += [{"type": "user", "timestamp": M(20).isoformat(), "toolUseResult": {"backgroundTaskId": "b1"},
                     "message": {"content": [{"type": "tool_result", "content": "started"}]}},
                    {"type": "user", "timestamp": M(120).isoformat(), "origin": {"kind": "task-notification"},
                     "message": {"content": "<task-notification> <task-id>b1</task-id> </task-notification>"}},
                    {"type": "assistant", "timestamp": M(121).isoformat(), "message": {"content": "done"}}]
        _write(main, entries)
        os.utime(main, (M(121).timestamp(), M(121).timestamp()))
        with open(self.state) as fh:
            st = json.load(fh)
        st["run_stops"] = {M(30).isoformat(): SID}
        with open(self.state, "w") as fh:
            json.dump(st, fh)
        r = self.up(M(300))[0]
        self.assertEqual((r["end_reason"], r["end"], r["work_end"], r["final"]),
                         ("stopped", M(30).isoformat(), M(121).isoformat(), True))
        self.assertEqual(limit_ratio.combine_spans([r], [], M(300)), [(F, M(121))])

    def test_a_run_goes_on_in_the_session_a_clear_made(self):
        """D-328: a mid-run /clear moves the task-manager to a new session id (state "cleared": old ->
        new); the run's activity, work end and stop mark follow the chain. Without the link the new
        session's stop and transcript are not the run's."""
        new = "11111111-2222-4333-8444-555555555555"
        t = os.path.join(self.projects, "-proj", f"{new}.jsonl")
        _write(t, [{"type": "user", "timestamp": M(31).isoformat(), "message": {"role": "user", "content": "go on"}},
                   {"type": "assistant", "timestamp": M(45).isoformat(), "message": {"content": "x"}}])
        os.utime(t, (M(46).timestamp(), M(46).timestamp()))
        with open(self.state) as fh:
            st = json.load(fh)
        st["run_stops"] = {M(50).isoformat(): new}
        with open(self.state, "w") as fh:
            json.dump(st, fh)
        r = self.up(M(200))[0]
        self.assertNotEqual((r["end_reason"], r["end"]), ("stopped", M(50).isoformat()))   # not linked: another session's
        os.remove(self.out)
        st["cleared"] = {SID: {"to": new, "at": M(30).isoformat()}}
        with open(self.state, "w") as fh:
            json.dump(st, fh)
        r = self.up(M(200))[0]
        self.assertEqual((r["end_reason"], r["end"]), ("stopped", M(50).isoformat()))
        acts, hits, work = rm._merge_activity(
            rm.session_activity(SID, F - timedelta(minutes=1), M(300), self.projects),
            rm.session_activity(new, F - timedelta(minutes=1), M(300), self.projects))
        self.assertIn(M(45), acts)
        self.assertIn(M(68), acts)
        self.assertEqual(hits, [(M(70), "session")])
        self.assertEqual(sorted(p[0] for p in work["prompts"]), [F, M(31)])
        self.assertEqual(rm._merge_activity((None, [], None), (None, [], None)), (None, [], None))

    def test_a_transcript_read_failure_raises(self):
        """D-235: no run end from part of the session's writes; a transcript removed since the
        glob listed it is skipped."""
        from unittest import mock
        with mock.patch.object(ka, "iter_entries", side_effect=PermissionError("denied")):
            with self.assertRaises(OSError):
                rm.session_activity(SID, F - timedelta(minutes=1), M(300), self.projects)
            with self.assertRaises(OSError):
                self.up(M(200))
        with mock.patch.object(ka, "iter_entries", side_effect=FileNotFoundError("cleaned up")):
            self.assertEqual(rm.session_activity(SID, F - timedelta(minutes=1), M(300), self.projects),
                             ([], [], {"tasks": [], "prompts": []}))   # gone since the glob: skipped

    def test_load_readings_range(self):
        r = rm.load_readings(M(10), M(40), self.samples, self.watch)
        self.assertEqual([x["session"] for x in r], [25, 50])


class Summary(unittest.TestCase):
    def test_summary_leaves_sprint_runs_out_of_the_medians(self):
        """Sprint S5: a sprint's run can be the last run shown, but no median counts it."""
        night = {"run_id": "a", "kind": "window-start", "start": "2026-10-01T00:00:00+00:00", "empty_to_full_min": 80.0,
                 "fill_min": 80.0, "session_start_pct": 0.0}
        sprint = {"run_id": "s", "kind": "sprint", "start": "2026-10-02T00:00:00+00:00", "empty_to_full_min": 400.0,
                  "fill_min": 400.0, "session_start_pct": 0.0}
        s = rm.summary([night, sprint])
        self.assertEqual((s["n"], s["n_rated"], s["median_empty_to_full_min"], s["median_fill_min"], s["n_fills"]),
                         (2, 1, 80.0, 80.0, 1))
        self.assertEqual(s["last"]["kind"], "sprint")

    def test_summary(self):
        self.assertEqual(rm.summary([]), {"n": 0})
        rows = [{"run_id": "a", "start": "2026-10-01T00:00:00+00:00", "empty_to_full_min": 80.0, "fill_min": 80.0,
                 "session_start_pct": 0.0},
                {"run_id": "b", "start": "2026-10-02T00:00:00+00:00", "empty_to_full_min": 100.0, "fill_min": None,
                 "fill_min_est": 100.0},
                {"run_id": "c", "start": "2026-10-03T00:00:00+00:00", "empty_to_full_min": None},
                {"run_id": "d", "start": "2026-10-04T00:00:00+00:00", "empty_to_full_min": 120.0, "fill_min": 70.0,
                 "session_start_pct": 40.0, "ongoing": True}]
        s = rm.summary(rows)
        self.assertEqual((s["n"], s["n_rated"], s["median_empty_to_full_min"]), (4, 3, 100.0))
        self.assertEqual(len(s["p25_p75_empty_to_full_min"]), 2)
        self.assertEqual((s["median_fill_min"], s["n_fills"]), (80.0, 1))   # only fills from ~empty
        self.assertEqual((s["last"]["run_id"], s["last"]["ongoing"]), ("d", True))


class WatcherReadings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "run_usage.jsonl")
        self.olds = (ka.run_active, ka.read_usage_cache, ka.refresh_usage_checked)

    def tearDown(self):
        ka.run_active, ka.read_usage_cache, ka.refresh_usage_checked = self.olds
        self.tmp.cleanup()

    def test_only_during_a_run_and_refresh_only_if_old(self):
        now, refreshed = M(30), []
        cache = {"fetched_at": M(29), "session": {"percent": 40.0, "resets_at": WEND},
                 "weekly": {"percent": 75.0, "resets_at": WRESET}}
        ka.read_usage_cache = lambda: cache
        ka.refresh_usage_checked = lambda now=None, **k: refreshed.append(now) or {"ok": True,
                                                                                   "usage": dict(cache, fetched_at=now)}
        ka.run_active = lambda sid, now, st=None: None
        self.assertIsNone(rm.watch_sample(SID, now, path=self.path))
        self.assertFalse(os.path.exists(self.path))
        ka.run_active = lambda sid, now, st=None: F
        row = rm.watch_sample(SID, now, path=self.path)
        self.assertEqual((row["session_pct"], row["stale"], row["run_start"]), (40.0, False, F.isoformat()))
        self.assertEqual(refreshed, [])                      # the cache was fresh: no /usage call
        rm.watch_sample(SID, M(40), path=self.path)          # 11 min old: one /usage
        self.assertEqual(refreshed, [M(40)])
        with open(self.path) as fh:
            rows = [json.loads(x) for x in fh]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rm.reading_from_watch(rows[1])["t"], M(40))

    def test_a_failed_refresh_raises_no_row_from_the_old_cache(self):
        """D-234/D-235: /usage did not refresh: no reading from the old cache, an error."""
        import failstop
        cache = {"fetched_at": M(29), "session": {"percent": 40.0, "resets_at": WEND},
                 "weekly": {"percent": 75.0, "resets_at": WRESET}}
        ka.read_usage_cache = lambda: cache
        ka.refresh_usage_checked = lambda now=None, **k: {"ok": False, "usage": cache, "rc": 1, "out": "x",
                                                          "poke": "rc=0"}
        ka.run_active = lambda sid, now, st=None: F
        with self.assertRaises(failstop.Failed) as cm:
            rm.watch_sample(SID, M(40), path=self.path)
        self.assertEqual(cm.exception.why, ka.USAGE_FAILED)
        self.assertFalse(os.path.exists(self.path))

    def test_watcher_hook_reports_an_error_and_pauses(self):
        """The watcher goes on, but a failed reading is an error (D-234/D-235): ERROR line, alert,
        automation paused."""
        def boom(*a, **k):
            raise RuntimeError("x")
        ka.run_active = boom
        logs, alerts, old = [], [], (ka.log, ka.alert)
        ka.log, ka.alert = logs.append, (lambda subject, body="": alerts.append(subject))
        try:
            ka.watch_run_usage(SID, M(1))
            self.assertTrue(any(ln.startswith("ERROR: keepalive: run usage reading failed") for ln in logs), logs)
            self.assertEqual(alerts, ["AFClaude STOPPED: run usage reading failed"])
            self.assertTrue(afclaude_config.automation_pause()["paused"])
        finally:
            ka.log, ka.alert = old
            testenv.unpause()


class Hooks(unittest.TestCase):
    def test_handle_fire_records_session_and_usage(self):
        # handle_fire stamps the fire with the real clock: the cache must be fresh against it
        cache = {"fetched_at": datetime.now(UTC), "session": {"percent": 3.0, "resets_at": None},
                 "weekly": {"percent": 70.0, "resets_at": WRESET}}
        names = ("STATE_FILE", "PROGRESS_FILE", "PROJECTS_DIR", "preflight", "fire", "verify_reply", "agent_entries",
                 "read_usage_cache", "log", "budget_headroom", "datetime")
        old = {n: getattr(ka, n) for n in names}
        with tempfile.TemporaryDirectory() as d:
            ka.STATE_FILE, ka.PROGRESS_FILE, ka.PROJECTS_DIR = os.path.join(d, "st.json"), os.path.join(d, "P.md"), d
            _write(os.path.join(d, "-proj", f"{SID}.jsonl"), [{"type": "user", "timestamp": F.isoformat(), "cwd": d,
                                                               "message": {"role": "user", "content": "x"}}])
            ka.preflight = lambda sid: (True, [], "send-keys")
            ka.fire = lambda *a, **k: (0, "sent-keys", "")
            ka.verify_reply = lambda path, since, timeout=None: {"message": {"model": "claude-opus-5-5"}}
            ka.agent_entries = lambda s: []
            ka.read_usage_cache = lambda: cache
            ka.log = lambda *a: None
            ka.budget_headroom = lambda u, now: (None, "budget t")

            class FakeDT(datetime):              # the fire happens at F (handle_fire reads the clock):
                @classmethod                     # without it the cache from F is stale a while after F
                def now(cls, tz=None):
                    return F + timedelta(seconds=5)
            ka.datetime = FakeDT

            class A:
                arm = True
            try:
                st = {"handled": {}, "fires": {}}
                ka.handle_fire(SID, {"uuid": "window-start-x", "timestamp": F, "budget": "b"}, "window start, r", st, A())
            finally:
                for n, v in old.items():
                    setattr(ka, n, v)
            rec = st["handled"]["window-start-x"]
        self.assertEqual(rec["result"], "continued-in-place")
        self.assertEqual(rec["session"], SID)
        self.assertEqual(rec["usage"]["session"], {"percent": 3.0, "resets_at": None})
        self.assertEqual(rec["usage"]["weekly"]["resets_at"], WRESET.isoformat())
        f = rm.fires_from_states([st])[0]
        r = rm.compute_run(rm.group_fires([f])[0], [], [], [], now=f["at"] + timedelta(minutes=1))
        self.assertEqual((r["session_start_pct"], r["weekly_start_pct"]), (3.0, 70.0))

    def test_sampler_hook_raises(self):
        """A failure is an error (D-234/D-235); the sampler reports it after saving its state."""
        import usage_sampler as us
        old = rm.update

        def boom(**k):
            raise RuntimeError("x")
        rm.update = boom
        try:
            with self.assertRaises(RuntimeError):
                us.update_runs(F)
        finally:
            rm.update = old
        seen = {}
        rm.update = lambda **k: seen.update(k) or [1, 2]
        try:
            self.assertEqual(us.update_runs(F), 2)
        finally:
            rm.update = old
        self.assertEqual((seen["samples_path"], seen["out_path"]), (us.SAMPLES, us.RUNS))

    def test_quickview_fill_block_and_tile(self):
        import export_quickview as qv
        with tempfile.TemporaryDirectory() as d:
            old = qv.RUNS_FILE
            qv.RUNS_FILE = os.path.join(d, "runs.jsonl")
            try:
                self.assertEqual(qv.fill_block(), {"n": 0})
                _write(qv.RUNS_FILE, [{"run_id": "a", "start": "x", "empty_to_full_min": 90.0, "fill_min": 90.0,
                                       "session_start_pct": 0.0}])
                b = qv.fill_block()
            finally:
                qv.RUNS_FILE = old
        self.assertEqual((b["n"], b["median_empty_to_full_min"], b["last"]["fill_min"]), (1, 90.0, 90.0))
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        for needle in ("fillTile(k.fill)", "Session fill time", "busy_full_min", "with many workers"):
            self.assertIn(needle, page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
