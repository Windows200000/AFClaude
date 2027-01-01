import unittest
from datetime import datetime, timezone

import testenv  # noqa: F401  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import usage_sampler as us
REAL_HAIKU = us.haiku_judgement          # Main's setUp stubs it

UTC = timezone.utc
TEXT = """Current session: 52% used
What's contributing to your limits usage?

Last 24h · 251 requests · 1 session
  100% of your usage came from subagent-heavy sessions
  66% of your usage was at >150k context
  Top subagents: general-purpose 53%

Last 7d · 2933 requests · 41 sessions
  88% of your usage came from subagent-heavy sessions
  68% of your usage was at >150k context
  58% of your usage came from sessions active for 8+ hours
  Top subagents: general-purpose 19%, workflow-subagent 10%
"""
R = datetime(2026, 10, 1, 17, 0, 0, 189650, tzinfo=UTC)


def usage(w=94.0, s=52.0, wr=R, sr=R):
    return {"weekly": {"percent": w, "resets_at": wr}, "session": {"percent": s, "resets_at": sr},
            "limits_raw": [{"kind": "weekly_all"}, {"kind": "session"}], "text": TEXT}


Calls_OUT = {"usage": {"input_tokens": 2, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 4000,
                       "output_tokens": 30}, "modelUsage": {"claude-haiku-5-5": {"costUSD": 0.01}}}


class T(unittest.TestCase):
    def test_limits_kinds(self):
        self.assertEqual(us.limits_kinds(usage()), ["session", "weekly_all"])
        self.assertEqual(us.limits_kinds({}), [])

    def test_token_totals(self):
        act = {"own": {"tokens": {"claude-opus-4": {"out": 10, "think": 10, "cache_r": 5, "cache_w": 7}}},
               "other": {"tokens": {"claude-haiku": {"out": 100, "think": 0, "cache_r": 1, "cache_w": 2},
                                    "claude-sonnet": {"out": 10, "think": 0, "cache_r": 1, "cache_w": 2}}}}
        t = us.token_totals(act)
        self.assertEqual(t["own_w_tokens"], 60.0)
        self.assertAlmostEqual(t["other_w_tokens"], 40.0)
        self.assertEqual((t["own_cache_read"], t["own_cache_write"]), (5, 7))
        self.assertEqual((t["other_cache_read"], t["other_cache_write"]), (2, 4))
        idle = us.token_totals(None)
        self.assertEqual(set(idle.values()), {0})
        self.assertEqual(len(idle), 6)

    def test_deltas(self):
        prev = us.pct_state(usage(w=93.0, s=50.0))
        d = us.pct_deltas(usage(w=94.0, s=52.0), prev)
        self.assertEqual((d["weekly_pct_delta"], d["session_pct_delta"], d["pct_step"]), (1.0, 2.0, True))
        d = us.pct_deltas(usage(w=93.5, s=52.0), us.pct_state(usage(w=93.0, s=50.0)))
        self.assertFalse(d["pct_step"])
        self.assertEqual(d["weekly_pct_delta"], 0.5)

    def test_deltas_none(self):
        d = us.pct_deltas(usage(), None)
        self.assertEqual((d["weekly_pct_delta"], d["session_pct_delta"], d["pct_step"]), (None, None, False))
        # session reset in between: resets_at moved 5h, pct dropped
        prev = us.pct_state(usage(w=90.0, s=99.0, sr=R.replace(hour=12)))
        d = us.pct_deltas(usage(w=91.0, s=2.0), prev)
        self.assertIsNone(d["session_pct_delta"])
        self.assertEqual(d["weekly_pct_delta"], 1.0)
        # weekly reset
        prev = us.pct_state(usage(w=99.0, wr=R.replace(day=24)))
        self.assertIsNone(us.pct_deltas(usage(w=1.0), prev)["weekly_pct_delta"])

    def test_session_start(self):
        self.assertEqual(us.session_start(usage()), "2026-10-01T12:00:00.189650+00:00")
        self.assertIsNone(us.session_start({}))
        self.assertEqual(us.session_start({"session": {"resets_at": "2026-10-01 17:00:00+00:00"}}),
                         "2026-10-01T12:00:00+00:00")

    def test_breakdown(self):
        b = us.parse_breakdown(TEXT)
        self.assertEqual((b["requests_7d"], b["sessions_7d"], b["requests_24h"], b["sessions_24h"]), (2933, 41, 251, 1))
        self.assertEqual((b["over_ctx_pct_7d"], b["over_ctx_pct_24h"], b["over_ctx_threshold_k"]), (68, 66, 150))
        self.assertEqual((b["subagent_heavy_pct_7d"], b["subagent_heavy_pct_24h"]), (88, 100))
        self.assertEqual(b["long_session_pct_7d"], 58)
        self.assertNotIn("long_session_pct_24h", b)
        self.assertEqual(b["top_subagents_7d"], {"general-purpose": 19, "workflow-subagent": 10})

    def test_breakdown_robust(self):
        self.assertEqual(us.parse_breakdown(""), {})
        self.assertEqual(us.parse_breakdown(None), {})
        self.assertEqual(us.parse_breakdown("garbage · text"), {})

    def test_derived_fields(self):
        out = us.derived_fields({"limits_raw": [], "text": None}, None, None)
        self.assertEqual((out["breakdown"], out["own_w_tokens"], out["limits_kinds"]), ({}, 0, []))

    def test_derived_failure_raises(self):
        """D-234/D-235: no silently missing field; the sample run is aborted instead."""
        with self.assertRaises(TypeError):
            us.derived_fields({"limits_raw": 5, "text": None}, None, None)

    def test_series_line(self):
        row = {"at": "x", "usage": usage(), "own_w_tokens": 1, "other_w_tokens": 2,
               "activity": {"own": {"human_prompts": 1}, "other": {"human_prompts": 3}}}
        l = us.series_line(row)
        self.assertEqual((l["weekly_pct"], l["session_pct"], l["human_prompts"]), (94.0, 52.0, 4))
        self.assertNotIn("human_prompts", us.series_line({"at": "x", "usage": {}}))


class RatioSnapshot(unittest.TestCase):
    def rows(self):
        from datetime import timedelta
        end = datetime(2026, 9, 26, 17, 0, tzinfo=UTC)
        rows = [{"at": (end - timedelta(hours=5, minutes=10)).isoformat(),
                 "usage": {"session": {"percent": 0.0, "resets_at": None},
                           "weekly": {"percent": 30.0, "resets_at": R}}}]
        for i in range(1, 20):
            rows.append({"at": (end - timedelta(hours=5) + timedelta(minutes=15 * i)).isoformat(),
                         "usage": {"session": {"percent": float(2 * i), "resets_at": end},   # datetimes, as in memory
                                   "weekly": {"percent": 30.0 + (6 * i) // 19, "resets_at": R}}})
        return rows, end

    def test_records_completed_window_once_and_keeps_old_fields(self):
        import os
        import tempfile
        from datetime import timedelta
        rows, end = self.rows()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "session_windows.jsonl")
            t = end - timedelta(minutes=20)
            snap = us.ratio_snapshot(rows, t, windows_path=path)     # window still open
            self.assertFalse(os.path.exists(path))
            self.assertIn("ratio", snap)
            t = end + timedelta(minutes=5)
            snap = us.ratio_snapshot(rows, t, windows_path=path)
            snap = us.ratio_snapshot(rows, t, windows_path=path)     # second run: no duplicate
            with open(path) as fh:
                self.assertEqual(len(fh.readlines()), 1)
            self.assertEqual(snap["ratio_windows"]["n"], 1)
            self.assertAlmostEqual(snap["ratio_windows"]["weighted"], 6 / 38)
            for k in ("ratio", "windows_per_week", "windows_left_this_week", "weekly_pct_now",
                      "attribution", "preferred_ratio"):
                self.assertIn(k, snap)

    def test_window_file_failure_raises(self):
        """D-234/D-235: no snapshot from the rows alone when the window store fails."""
        from datetime import timedelta
        rows, end = self.rows()
        old = us.limit_ratio.append_new_windows

        def boom(*a, **k):
            raise OSError("window store broken")
        us.limit_ratio.append_new_windows = boom
        try:
            with self.assertRaises(OSError):
                us.ratio_snapshot(rows, end + timedelta(minutes=5), windows_path="/nonexistent/dir/w.jsonl")
        finally:
            us.limit_ratio.append_new_windows = old

    def test_time_split_uses_the_run_spans(self):
        import os
        import tempfile
        from datetime import timedelta
        rows, end = self.rows()
        old = us.limit_ratio.load_autonomous_spans
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "session_windows.jsonl")
            try:
                us.limit_ratio.load_autonomous_spans = lambda rows, now=None, runs_path=None: []
                snap = us.ratio_snapshot(rows, end + timedelta(minutes=5), windows_path=path)
                share = snap["attribution"]["week_share"]
                self.assertEqual((share["method"], share["status"], share["other_share"]), ("time", "ok", 1.0))

                def boom(*a, **k):
                    raise OSError("x")
                us.limit_ratio.load_autonomous_spans = boom      # an error now (D-234/D-235)
                with self.assertRaises(OSError):
                    us.ratio_snapshot(rows, end + timedelta(minutes=5), windows_path=path)
            finally:
                us.limit_ratio.load_autonomous_spans = old


class Main(unittest.TestCase):
    """D-234/D-235: a failure before the sample row aborts the run (no row, no state); one after
    it still saves the state, then is an error; both alert and pause automation."""
    def setUp(self):
        import json
        import os
        import tempfile
        import keepalive as ka
        self.ka = ka
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(d, "projects"))
        cj = os.path.join(d, "claude.json")
        with open(cj, "w") as fh:
            json.dump({"cachedUsageUtilization": {"utilization": {"limits": []}}}, fh)
        self.now = datetime.now(UTC)
        self.refresh = {"ok": True, "rc": 0, "out": "ok", "poke": None, "retried": False,
                        "usage": {"fetched_at": self.now, "session": {"percent": 5.0, "resets_at": None},
                                  "weekly": {"percent": 20.0, "resets_at": None}}}
        self.alerts, self.lines, self.saved = [], [], []
        names = {(us, "PROJECTS"): os.path.join(d, "projects"), (us, "STATE"): os.path.join(d, "sampler_state.json"),
                 (us, "SAMPLES"): os.path.join(d, "samples.jsonl"), (us, "SERIES"): os.path.join(d, "weekly_series.jsonl"),
                 (us, "HAIKU_LOG"): os.path.join(d, "haiku.jsonl"), (ka, "CLAUDE_JSON"): cj,
                 (ka, "refresh_usage_checked"): lambda cwd=None, now=None: self.refresh,
                 (us, "agents_snapshot"): lambda: {}, (us, "ratio_snapshot"): lambda rows, t: {},
                 (us, "track_cycle"): lambda u, t, tag: None, (us, "update_runs"): lambda t: 0,
                 (us, "haiku_judgement"): lambda st, t: [], (us, "log"): self.lines.append,
                 (us.failstop, "_notify"): lambda s, b="": self.alerts.append(s)}
        old = {k: getattr(*k) for k in names}
        for (obj, n), v in names.items():
            setattr(obj, n, v)

        def restore():
            for (obj, n), v in old.items():
                setattr(obj, n, v)
        self.addCleanup(restore)
        self.addCleanup(testenv.unpause)
        self.d = d

    def rows(self):
        import os
        p = os.path.join(self.d, "samples.jsonl")
        if not os.path.exists(p):
            return []
        with open(p) as fh:
            return fh.read().splitlines()

    def test_ok(self):
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.alerts, [])

    def test_failed_usage_reading_aborts_the_run(self):
        import os
        import afclaude_config
        self.refresh = dict(self.refresh, ok=False, rc=1, out="Total cost: $0", poke="rc=0")
        self.assertEqual(us.main(["--no-haiku"]), 1)
        self.assertEqual(self.rows(), [])                                  # no row from the old cache
        self.assertFalse(os.path.exists(us.STATE))                         # nothing consumed
        self.assertEqual(self.alerts, ["AFClaude STOPPED: " + self.ka.USAGE_FAILED])
        self.assertTrue(any(ln.startswith("ERROR: sampler: usage reading failed") for ln in self.lines))
        p = afclaude_config.automation_pause()
        self.assertTrue(p["paused"])
        self.assertEqual(p["by"], "runner:sampler")
        self.assertEqual(us.main(["--no-haiku"]), 1)                       # every 15 min: logged,
        self.assertEqual(len(self.alerts), 1)                              # alerted once per pause

    def test_failure_after_the_row_saves_the_state_then_errors(self):
        import os

        def boom(t):
            raise RuntimeError("runs broken")
        us.update_runs = boom
        self.assertEqual(us.main(["--no-haiku"]), 1)
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(os.path.exists(us.STATE))                         # no double count next run
        self.assertEqual(self.alerts, ["AFClaude STOPPED: run metrics update failed"])

    def test_a_missed_typed_message_is_counted_not_an_error(self):
        """Usage split S2 (D-235): a keep-alive-prefixed prompt with no typed_messages row (a send around
        keepalive.fire) is logged and counted in the session's state (S3 decides on it later): no alert, no pause."""
        import json
        import os
        import afclaude_config
        import runner_state
        import store
        testenv.fresh_db(self)                       # its own DB: the typed row stays out of the shared one
        conn = store.connect()
        try:          # the record has started (an older row), but nothing matches the prompt below
            with store.transaction(conn):
                store.add_typed_message(conn, "cccccccc-3333-4333-8333-cccccccccccc", "auto", "task_manager",
                                        "continue", "0" * 64, "keepalive")
        finally:
            conn.close()
        proj = os.path.join(self.d, "projects", "-p")
        os.makedirs(proj)
        sid = "dddddddd-4444-4444-8444-dddddddddddd"
        with open(os.path.join(proj, sid + ".jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "user", "uuid": "k1", "timestamp": store.now_iso(), "origin": {"kind": "human"},
                                 "message": {"role": "user", "content": "[keep-alive] sent around fire"}}) + "\n")
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(os.path.exists(us.STATE))
        self.assertEqual(self.alerts, [])
        self.assertFalse(afclaude_config.automation_pause()["paused"])
        self.assertEqual(runner_state.load("sampler", us.STATE)["sessions"][sid]["missed_sends"], 1)

    # ---- usage split S3: per-request costs in the sample row's `split` (docs/usage_split_plan.md §3.2)

    SA = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"      # AFClaude's session (its cwd), has a subagent
    SB = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"      # the owner's session AFClaude continues (a stall)
    SC = "cccccccc-3333-4333-8333-cccccccccccc"      # the owner's own session

    def entry_at(self, sec, kind, **kw):
        from datetime import timedelta
        import store
        t0 = self._t0
        e = {"type": kind, "uuid": f"{kind}{sec}", "timestamp": (t0 + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")}
        e.update(kw)
        return e

    def test_the_context_sizes_are_remembered_across_partial_reads(self):
        """The clearing point's cap: what the sampler reads anyway; a compaction whose model only the next read
        shows is kept until then."""
        testenv.fresh_db(self)
        self._t0 = datetime.now(UTC)
        rel, v = self.SA + "/subagents/agent-1.jsonl", {"version": "2.1.312"}
        first = [self.entry_at(1, "system", subtype="compact_boundary", compactMetadata={"trigger": "auto", "preTokens": 166_000}, **v)]
        self.write(rel, first, "/home/o/p")
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(us.compact_timing.context_sizes(), {})
        self.write(rel, first + [dict(self.reply_at(2, 5, read=90_000), **v)], "/home/o/p")
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(us.compact_timing.context_sizes(), {"claude-opus-5-5 2.1.312": {"high": 90_001, "auto": 166_000}})
        self.assertEqual(us.runner_state.load("sampler", us.STATE).get("sizes_open"), {})

    def prompt_at(self, sec, text):
        return self.entry_at(sec, "user", origin={"kind": "human"}, message={"role": "user", "content": text})

    def reply_at(self, sec, out, model="claude-opus-5-5", read=10_000):
        return self.entry_at(sec, "assistant", message={"id": f"m{sec}{out}", "model": model, "usage": {
            "input_tokens": 1, "output_tokens": out, "cache_read_input_tokens": read, "cache_creation_input_tokens": 0}})

    def write(self, rel, entries, cwd):
        import json
        import os
        path = os.path.join(self.d, "projects", "-p", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            for e in entries:
                fh.write(json.dumps(dict(e, cwd=cwd)) + "\n")

    def split_setup(self):
        """A baseline run first (the sampler's first run reads everything and counts nothing), then the
        transcripts of one interval: every class x driver, a subagent in each driver, typed rows for the
        stall and the run's start."""
        import store
        import usage_split
        testenv.fresh_db(self)
        self._t0 = datetime.now(UTC)
        self.write("eeeeeeee-5555-4555-8555-eeeeeeeeeeee.jsonl", [self.prompt_at(0, "old")], "/home/o/other")
        self.assertEqual(us.main(["--no-haiku"]), 0)          # baseline: reads what is there, counts nothing
        self._t0 = datetime.now(UTC)
        conn = store.connect()
        try:
            with store.transaction(conn):
                store.add_typed_message(conn, self.SA, "auto", "task_manager", "manager_first_start",
                                        usage_split.text_hash("start the run"), "keepalive")
                store.add_typed_message(conn, self.SB, "auto", "stall", "continue",
                                        usage_split.text_hash("please continue"), "dispatcher")
        finally:
            conn.close()
        own = "/mnt/x/work/AFClaude"
        self.write(self.SA + ".jsonl", [self.prompt_at(1, "start the run"), self.reply_at(2, 100),
                                        self.prompt_at(60, "owner chats in the run's session"), self.reply_at(61, 400)], own)
        self.write(f"{self.SA}/subagents/agent-1.jsonl", [self.reply_at(5, 200), self.reply_at(62, 300)], own)
        self.write(self.SB + ".jsonl", [self.prompt_at(1, "please continue"), self.reply_at(3, 500)], "/home/o/project")
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), self.reply_at(4, 700),
                                        self.reply_at(9, 50, model="claude-haiku-5-5")], "/home/o/other")
        self.model = us.compact_timing.load()

    def pct(self, out, read=10_000, model="claude-opus-5-5"):
        import compact_timing
        return us.usage_split.cost_of(self.model, compact_timing.Request(ts=self._t0, model=model, input=1 if read else 0,
                                                                         output=out, read=read))

    def last_row(self):
        import json
        return json.loads(self.rows()[-1])

    def test_split_every_class_and_driver(self):
        self.split_setup()
        self.assertEqual(us.main(["--no-haiku"]), 0)
        sp = self.last_row()["split"]
        run = self.pct(100) + self.pct(200)
        design = self.pct(400) + self.pct(300)
        continued = self.pct(500)
        user = self.pct(700) + self.pct(50, model="claude-haiku-5-5")
        self.assertEqual(sp["session_pct"], {c: round(v, 4) for c, v in (("run", run), ("continued", continued),
                                                                             ("design", design), ("user_local", user))})
        self.assertEqual(sp["requests"], {"run": 2, "continued": 1, "design": 2, "user_local": 2})
        self.assertEqual(sp["unattributed"], {"session_pct": 0.0, "requests": 0})
        self.assertEqual(sp["driver_source"], "typed")
        self.assertEqual(sp["cost_model"], us.usage_split.cost_model_id(self.model))
        self.assertEqual(sp["calls"], {"n": 0, "session_pct": 0.0, "unlogged": {}})
        self.assertEqual(self.alerts, [])

    # ---- a run started in chat (D-417): the owner's message that started it turns the driver to AFClaude

    def chat_record(self, sec, reason=None, session=None):
        from datetime import timedelta
        import chat_run
        import keepalive as ka
        import runner_state
        at, sid = self._t0 + timedelta(seconds=sec), session or self.SA
        path = runner_state.live_path("keepalive")          # of this test's own DB (fresh_db)
        st = ka.load_state(path)
        st["handled"][chat_run.key_of(at, sid)] = {"at": at.isoformat(), "result": "continued-in-place", "session": sid,
                                                   "kind": chat_run.KIND, "reason": reason or chat_run.BY_OWNER}
        self.assertTrue(ka.save_state(st, path))

    def chat_setup(self):
        self.split_setup()
        for sid in (self.SB, self.SC):
            self.write(sid + ".jsonl", [], "/home/o/other")
        self.write(f"{self.SA}/subagents/agent-1.jsonl", [], "/mnt/x/work/AFClaude")

    def add(self, *entries):
        self.write(self.SA + ".jsonl", entries, "/mnt/x/work/AFClaude")

    def pcts(self):
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(self.alerts, [])
        p = self.last_row()["split"]["session_pct"]
        return p["run"], p["design"]

    def test_a_run_started_in_chat_is_afclaudes_from_the_owners_message_on(self):
        self.chat_setup()
        self.add(self.prompt_at(1, "how is it going"), self.reply_at(2, 100), self.prompt_at(5, "please build it"),
                 self.reply_at(6, 200), self.prompt_at(60, "and now?"), self.reply_at(61, 400))
        self.chat_record(5)
        run, design = self.pcts()
        self.assertEqual(run, round(self.pct(200), 4))
        self.assertEqual(design, round(self.pct(100) + self.pct(400), 4))     # as after a fired start

    def test_a_chat_run_noted_after_the_scan_that_read_its_message(self):
        """The record comes minutes later: from the next sample on the run is AFClaude's, once; the
        owner's next prompt is chat again, also one that was read before the record."""
        self.chat_setup()
        first = [self.prompt_at(5, "please build it"), self.reply_at(6, 200)]
        self.add(*first)
        self.assertEqual(self.pcts(), (0.0, round(self.pct(200), 4)))
        self.chat_record(5)
        first.append(self.reply_at(30, 300))
        self.add(*first)
        self.assertEqual(self.pcts(), (round(self.pct(300), 4), 0.0))
        first += [self.prompt_at(40, "one question"), self.reply_at(41, 400)]
        self.add(*first)
        self.assertEqual(self.pcts(), (0.0, round(self.pct(400), 4)))
        first.append(self.reply_at(50, 500))
        self.add(*first)
        self.assertEqual(self.pcts(), (0.0, round(self.pct(500), 4)))          # the start isn't applied again

    def test_the_owners_prompt_between_the_start_and_its_record_is_kept(self):
        self.chat_setup()
        es = [self.prompt_at(5, "please build it"), self.reply_at(6, 200), self.prompt_at(20, "one question"), self.reply_at(21, 100)]
        self.add(*es)
        self.pcts()
        self.chat_record(5)
        self.add(*es, self.reply_at(30, 300))
        self.assertEqual(self.pcts(), (0.0, round(self.pct(300), 4)))
        import runner_state
        meta = runner_state.load("sampler", us.STATE)["sessions"][self.SA]
        self.assertEqual([r["driver"] for r in meta["drivers"]][-2:], ["auto", "owner"])

    def test_a_state_from_before_the_owners_prompts_were_kept_books_no_old_start(self):
        """The deploy: a run noted, ended and followed by design chat before the first scan of the new code."""
        import runner_state
        self.chat_setup()
        es = [self.prompt_at(5, "please build it"), self.reply_at(6, 100), self.prompt_at(20, "and the plan?"), self.reply_at(21, 100)]
        self.add(*es)
        self.pcts()
        st = runner_state.load("sampler", us.STATE)
        del st["sessions"][self.SA]["owner_at"]
        runner_state.save("sampler", st, us.STATE)
        self.chat_record(5)
        es.append(self.reply_at(30, 200))
        self.add(*es)
        self.assertEqual(self.pcts(), (0.0, round(self.pct(200), 4)))
        es += [self.prompt_at(40, "build the next one"), self.reply_at(41, 100)]         # from here on as usual
        self.add(*es)
        self.pcts()
        self.chat_record(40)
        es.append(self.reply_at(42, 200))
        self.add(*es)
        self.assertEqual(self.pcts(), (round(self.pct(200), 4), 0.0))

    def test_a_run_that_went_on_by_itself_leaves_the_driver(self):
        import chat_run
        self.chat_setup()
        self.add(self.prompt_at(5, "please build it"), self.reply_at(6, 200))
        self.chat_record(5, reason=chat_run.WENT_ON)
        self.assertEqual(self.pcts(), (0.0, round(self.pct(200), 4)))

    def test_a_chat_runs_start_message_stays_the_owners_prompt(self):
        """Haiku judges the owner's prompts (D-131): the start's text is one of them."""
        import usage_split
        starts = [self.at_(5)]
        typed = type("T", (), {"record_since": lambda s: self.at_(0).isoformat(), "rows": lambda s, sid, since: [],
                               "chat_starts": lambda s, sid: starts})()
        meta, problems = {}, []
        auto = us.track_driver(self.SA, meta, [self.prompt_at(5, "please build it")], typed, self.at_(9), problems)
        self.assertEqual((auto, problems, meta["driver"]), (set(), [], "auto"))
        self.assertEqual(meta["drivers"][0]["via"], usage_split.VIA_CHAT_RUN)

    def queued_at(self, sec, text):
        """A message typed while a turn was running: Claude Code writes no user entry for it."""
        return self.entry_at(sec, "attachment", attachment={"type": "queued_command", "commandMode": "prompt",
                                                            "origin": {"kind": "human"}, "prompt": text})

    def test_a_message_typed_while_a_turn_is_running_counts(self):
        import json
        import runner_state
        self.chat_setup()
        self.add(self.prompt_at(1, "start the run"), self.reply_at(2, 100), self.queued_at(5, "one question"), self.reply_at(6, 200))
        self.assertEqual(self.pcts(), (round(self.pct(100), 4), round(self.pct(200), 4)))
        meta = runner_state.load("sampler", us.STATE)["sessions"][self.SA]
        self.assertEqual([p["text"] for p in meta["prompts"]], ["one question"])     # Haiku's; AFClaude's typed one isn't
        own = json.loads(self.rows()[-1])["activity"]["own"]
        self.assertEqual((own["human_prompts"], own["auto_prompts"]), (1, 1))

    def test_a_queued_notice_of_afclaudes_is_no_human_prompt(self):
        """It would end a fired run's span in the forecast (pacing.autonomous_spans) and count as the owner's activity."""
        import json
        import store
        import usage_split
        self.chat_setup()
        notice = "[AFClaude] a worker of this project proposed something: look at it"
        conn = store.connect()
        try:
            with store.transaction(conn):
                store.add_typed_message(conn, self.SA, "auto", "task_manager", "proposal_notice", usage_split.text_hash(notice), "inbox")
        finally:
            conn.close()
        self.add(self.reply_at(2, 100), self.queued_at(5, notice), self.reply_at(6, 200))
        self.pcts()
        own = json.loads(self.rows()[-1])["activity"]["own"]
        self.assertEqual((own["human_prompts"], own["auto_prompts"]), (0, 1))

    def at_(self, sec):
        from datetime import timedelta
        if not hasattr(self, "_t0"):
            self._t0 = datetime.now(UTC)
        return self._t0 + timedelta(seconds=sec)

    def test_the_baseline_row_has_no_split_and_a_quiet_interval_is_all_zero(self):
        self.split_setup()
        import json
        self.assertIsNone(json.loads(self.rows()[0])["split"])
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(us.main(["--no-haiku"]), 0)         # nothing new: a split of zeros
        sp = self.last_row()["split"]
        self.assertEqual(sp["session_pct"], {"run": 0.0, "continued": 0.0, "design": 0.0, "user_local": 0.0})
        self.assertEqual(sp["driver_source"], "none")

    def test_a_request_before_any_known_prompt_is_unattributed_not_an_error(self):
        self.split_setup()
        sid = "dddddddd-4444-4444-8444-dddddddddddd"
        self.write(sid + ".jsonl", [self.reply_at(7, 250)], "/home/o/other")     # a tool turn, its prompt long gone
        self.assertEqual(us.main(["--no-haiku"]), 0)
        sp = self.last_row()["split"]
        self.assertEqual(sp["unattributed"], {"session_pct": round(self.pct(250), 4), "requests": 1})
        self.assertEqual(self.alerts, [])

    def notices(self):
        import store
        conn = store.connect()
        try:
            return store.list_notices(conn, include_dismissed=True)
        finally:
            conn.close()

    def test_an_unpriced_model_keeps_the_row_and_the_raw_tokens_and_only_warns(self):
        """Usage split §3.2 / D-382: the sample is stored and the offsets advance; the unpriced tokens stay in
        split.unpriced per category and model; no alert, no pause: a log warning and one notice for the owner."""
        import os
        import actions
        import afclaude_config
        import runner_state
        self.split_setup()
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), self.reply_at(4, 700, model="claude-mystery-9")],
                   "/home/o/other")
        before = len(self.rows())
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(len(self.rows()), before + 1)                       # the row is stored
        offs = runner_state.load("sampler", us.STATE).get("offsets") or {}
        self.assertIn(os.path.join(self.d, "projects", "-p", self.SC + ".jsonl"), offs)   # and the bytes are consumed
        sp = self.last_row()["split"]
        self.assertFalse(sp["complete"])
        self.assertEqual(sp["unpriced"], {"claude-mystery-9": {"user_local": {
            "input": 1, "write": 0, "write_5m": 0, "read": 10_000, "output": 700, "requests": 1}}})
        self.assertEqual(sp["requests"]["user_local"], 0)
        self.assertEqual(self.alerts, [])
        self.assertFalse(afclaude_config.automation_pause()["paused"])
        self.assertTrue(any(ln.startswith("WARNING: " + us.UNPRICED_SUBJECT) and "claude-mystery-9: 1 request" in ln
                            for ln in self.lines))
        [n] = self.notices()
        self.assertEqual(n["source"], us.UNPRICED_SOURCE + "claude-mystery-9")
        self.assertEqual((n["title"], n["project_id"], n["created_by"]), (us.unpriced_notice("x")[0], None, "runner:sampler"))
        self.assertIn("(claude-mystery-9)", n["text"])
        self.assertEqual(actions.notice_unreadable(n["title"], n["text"]), [])
        self.assertEqual(us.main(["--no-haiku"]), 0)                         # the next sample runs normally
        self.assertTrue(self.last_row()["split"]["complete"])

    def test_the_unpriced_notice_comes_once_per_model_even_when_dismissed(self):
        import actions
        import store
        self.split_setup()
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), self.reply_at(4, 700, model="claude-mystery-9")],
                   "/home/o/other")
        self.assertEqual(us.main(["--no-haiku"]), 0)
        [n] = self.notices()
        conn = store.connect()
        try:
            actions.perform(conn, "notice.dismiss", {"notice_id": n["id"]}, actor="cli", via="cli")
        finally:
            conn.close()
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), self.reply_at(4, 700, model="claude-mystery-9"),
                                        self.reply_at(20, 70, model="claude-mystery-9"),
                                        self.reply_at(21, 80, model="claude-other-10")], "/home/o/other")
        self.assertEqual(us.main(["--no-haiku"]), 0)                         # the same model again: no new notice
        self.assertEqual(sorted(x["source"] for x in self.notices()),
                         [us.UNPRICED_SOURCE + "claude-mystery-9", us.UNPRICED_SOURCE + "claude-other-10"])
        self.assertEqual(self.alerts, [])
        self.assertEqual(sum("owner notice" in ln for ln in self.lines), 2)

    def test_a_model_name_that_is_not_plain_words_is_left_out_of_the_notice(self):
        import actions
        title, text = us.unpriced_notice("claude_weird.py")
        self.assertNotIn("claude_weird", text)
        self.assertEqual(actions.notice_unreadable(title, text), [])

    def test_a_notice_that_cannot_be_posted_is_an_error_after_the_row(self):
        from unittest import mock
        import afclaude_config
        import store
        self.split_setup()
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), self.reply_at(4, 700, model="claude-mystery-9")],
                   "/home/o/other")
        before = len(self.rows())
        with mock.patch.object(store, "notice_by_source", side_effect=RuntimeError("db gone")):
            self.assertEqual(us.main(["--no-haiku"]), 1)
        self.assertEqual(len(self.rows()), before + 1)
        self.assertEqual(self.alerts, ["AFClaude STOPPED: usage split: the notice about a model without a price "
                                       "could not be posted"])
        self.assertTrue(afclaude_config.automation_pause()["paused"])

    def test_the_failure_switch_can_only_warn(self):
        import afclaude_config
        self.split_setup()
        e = self.reply_at(4, 700)
        e["message"]["model"] = None
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), e], "/home/o/other")
        old = us.SPLIT_FAILURES_PAUSE
        us.SPLIT_FAILURES_PAUSE = False
        self.addCleanup(setattr, us, "SPLIT_FAILURES_PAUSE", old)
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertFalse(self.last_row()["split"]["complete"])
        self.assertEqual(self.alerts, [])
        self.assertFalse(afclaude_config.automation_pause()["paused"])
        self.assertTrue(any(ln.startswith("WARNING: usage split: the split of a sample is incomplete") for ln in self.lines))

    def test_an_entry_with_usage_but_no_model_marks_the_split_and_pauses(self):
        self.split_setup()
        e = self.reply_at(4, 700)
        e["message"]["model"] = None
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), e], "/home/o/other")
        before = len(self.rows())
        self.assertEqual(us.main(["--no-haiku"]), 1)
        self.assertEqual(len(self.rows()), before + 1)
        sp = self.last_row()["split"]
        self.assertFalse(sp["complete"])
        self.assertIn("no model or time", sp["problems"][0])
        self.assertEqual(self.alerts, ["AFClaude STOPPED: usage split: the split of a sample is incomplete"])

    def test_unreadable_call_state_marks_the_split_not_the_run(self):
        from unittest import mock
        self.split_setup()
        p = mock.patch.object(self.ka, "auto_calls_pending", side_effect=RuntimeError("state gone"))
        p.start()
        self.addCleanup(p.stop)
        before = len(self.rows())
        self.assertEqual(us.main(["--no-haiku"]), 1)
        self.assertEqual(len(self.rows()), before + 1)
        sp = self.last_row()["split"]
        self.assertFalse(sp["complete"])
        self.assertIn("state gone", sp["problems"][0])
        self.assertEqual(sp["requests"]["run"], 2)                           # the transcripts are still costed

    def test_a_streamed_repeat_counts_only_its_growth_also_across_runs(self):
        """compact_timing.scan keeps the largest output of a repeated message id: so does the split, by adding
        the growth; an equal repeat (a message straddling two runs) adds nothing."""
        self.split_setup()
        t0 = self._t0
        first = self.reply_at(4, 100)                       # the same message id, streamed: 100 then 700 out
        grown = dict(self.reply_at(5, 700), message=dict(self.reply_at(5, 700)["message"], id=first["message"]["id"]))
        self.write(self.SC + ".jsonl", [self.prompt_at(2, "hello"), first, grown], "/home/o/other")
        self.assertEqual(us.main(["--no-haiku"]), 0)
        sp = self.last_row()["split"]
        self.assertEqual(sp["requests"]["user_local"], 1)        # the growth adds cost, not a request
        total = self.pct(100) + (self.pct(700, read=0) - self.pct(100, read=0))
        self.assertAlmostEqual(sp["session_pct"]["user_local"], round(total, 4), places=3)
        # the next run sees the same id again (a straddling message) with the same output: nothing more
        with open(self.d + "/projects/-p/" + self.SC + ".jsonl", "a") as fh:
            import json
            fh.write(json.dumps(dict(grown, cwd="/home/o/other")) + "\n")
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(self.last_row()["split"]["session_pct"]["user_local"], 0.0)

    def test_calls_without_a_transcript_go_to_run(self):
        """The Haiku call the sampler made after the last row (its state) and the pings and token-refresh
        requests not consumed yet (by identity): costed from their usage into `run`; one without usage is listed
        as unlogged; each is consumed once."""
        import runner_state
        from unittest import mock
        self.split_setup()
        st = runner_state.load("sampler", us.STATE)
        haiku = us.usage_split.call_record("haiku", datetime.now(UTC), Calls_OUT)
        st["calls"] = [haiku, {"kind": "haiku", "at": haiku["at"], "unlogged": True}]
        runner_state.save("sampler", st, us.STATE)
        ids = [("ping:k1", us.usage_split.call_record("window_ping", datetime.now(UTC), Calls_OUT)),
               ("poke:p1", {"kind": "token_refresh", "at": "x", "unlogged": True})]
        seen_args = []

        def pending(seen):
            seen_args.append(set(seen))
            return [(i, r) for i, r in ids if i not in seen]
        p = mock.patch.object(self.ka, "auto_calls_pending", pending)
        p.start()
        self.addCleanup(p.stop)
        self.assertEqual(us.main(["--no-haiku"]), 0)
        sp = self.last_row()["split"]
        [cr] = us.usage_split.call_requests(haiku)
        call = us.usage_split.cost_of(self.model, cr)
        self.assertEqual(sp["calls"], {"n": 2, "session_pct": round(2 * call, 4), "unlogged": {"haiku": 1, "token_refresh": 1}})
        self.assertAlmostEqual(sp["session_pct"]["run"], round(self.pct(100) + self.pct(200) + 2 * call, 4), places=3)
        st = runner_state.load("sampler", us.STATE)
        self.assertEqual(st["calls"], [])                                  # costed once
        self.assertEqual(set(st["calls_seen"]), {"ping:k1", "poke:p1"})
        self.assertEqual(us.main(["--no-haiku"]), 0)                       # consumed: not counted again
        self.assertEqual(self.last_row()["split"]["calls"]["n"], 0)

    def test_the_history_before_the_first_run_with_calls_seen_is_seeded_not_counted(self):
        from unittest import mock
        self.split_setup()
        import runner_state
        st = runner_state.load("sampler", us.STATE)
        del st["calls_seen"]                                               # a state from before this field
        runner_state.save("sampler", st, us.STATE)
        old = [("ping:old", {"kind": "window_ping", "at": "x", "unlogged": True})]
        p = mock.patch.object(self.ka, "auto_calls_pending", lambda seen: [x for x in old if x[0] not in seen])
        p.start()
        self.addCleanup(p.stop)
        self.assertEqual(us.main(["--no-haiku"]), 0)
        self.assertEqual(self.last_row()["split"]["calls"]["unlogged"], {})
        self.assertEqual(runner_state.load("sampler", us.STATE)["calls_seen"], ["ping:old"])

    def test_a_haiku_call_that_printed_no_json_is_listed_unlogged(self):
        import types
        import runner_state
        self.split_setup()
        self.assertEqual(us.main(["--no-haiku"]), 0)
        st = runner_state.load("sampler", us.STATE)
        st["sessions"][self.SC].update(last_activity=datetime.now(UTC).isoformat(), own=False,
                                       prompts=[{"ts": "x", "text": "hello"}])
        old = us.host.run_on_host
        us.host.run_on_host = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="not json", stderr="")
        try:
            REAL_HAIKU(st, datetime.now(UTC))
        finally:
            us.host.run_on_host = old
        self.assertTrue(st["calls"])                       # one per session judged
        self.assertTrue(all(c["kind"] == "haiku" and c["unlogged"] for c in st["calls"]))

    def test_agents_snapshot_failure_aborts(self):
        def roh(*a, **k):
            import subprocess
            raise subprocess.TimeoutExpired("claude agents", 60)
        old = us.host.run_on_host, us.agents_snapshot
        us.host.run_on_host = roh
        us.agents_snapshot = type(self).real_agents
        try:
            self.assertEqual(us.main(["--no-haiku"]), 1)
        finally:
            us.host.run_on_host, us.agents_snapshot = old
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.alerts, ["AFClaude STOPPED: `claude agents` snapshot failed"])



class MarkOwn(unittest.TestCase):
    """D-328 fix round 3: after a /clear a task-manager goes on under a new id whose transcript may
    carry no title: any driven session (any kind, ended too) and its "cleared" chain count as own."""
    def test_driven_and_cleared_sessions_are_own(self):
        import json
        import store
        testenv.fresh_db(self)
        old, new, newer = ("eeeeeeee-0000-4000-8000-00000000000%d" % i for i in (1, 2, 3))
        other, review = "ffffffff-0000-4000-8000-000000000001", "ffffffff-0000-4000-8000-000000000002"
        stall = "ffffffff-0000-4000-8000-000000000003"
        testenv.tmux_row(review, kind="review")
        testenv.tmux_row(stall, kind="stall")                 # the user's session, continued: stays theirs
        testenv.tmux_row(old)
        conn = store.connect()
        try:
            with store.transaction(conn):
                store.upsert_driven_session(conn, old, ended_at=store.now_iso())     # ended at its /clear
                for a, b in ((old, new), (new, newer)):
                    store.state_set(conn, "keepalive", json.dumps(["cleared", a]), json.dumps({"to": b, "at": "t"}),
                                    "keepalive", "runner")
        finally:
            conn.close()
        sessions = {s: {"cwd": "/srv/elsewhere", "title": None} for s in (old, new, newer, other, review, stall)}
        us.mark_own(sessions)
        self.assertEqual({s for s, m in sessions.items() if m["own"]}, {old, new, newer, review})


Main.real_agents = staticmethod(us.agents_snapshot)


if __name__ == "__main__":
    unittest.main()
