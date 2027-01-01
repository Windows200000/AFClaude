#!/usr/bin/env python3
"""Offline tests for compact_timing.py (D-237/D-238): the break-even from the cost model, the model
in the DB (cost_model.set, audited; the built-in one without a stored one; never a silent fall back
on a bad one), the transcript reading (requests, re-reads, owner prompts, compactions), the
trigger decision, the quickview block and the re-fit from the /usage samples."""
import io
import json
import os
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB)
import actions  # noqa: E402
import compact_timing as ct  # noqa: E402
import prompts  # noqa: E402
import store  # noqa: E402

UTC = timezone.utc
T0 = datetime(2026, 10, 13, 8, 0, tzinfo=UTC)
_N = [0]
SEEN = {ct.size_key("claude-opus-5-5", ""): {"high": 500_000}}      # these transcripts name no version: nothing caps them


def req(ts, ctx, write=0, out=400, model="claude-opus-5-5", rid=None, sidechain=False, version=""):
    _N[0] += 1
    return {"version": version, "type": "assistant", "timestamp": ts.isoformat(), "requestId": rid or f"r{_N[0]}", "isSidechain": sidechain,
            "message": {"model": model, "usage": {"input_tokens": 2, "cache_creation_input_tokens": write,
                                                  "cache_read_input_tokens": ctx - write - 2, "output_tokens": out,
                                                  "cache_creation": {"ephemeral_1h_input_tokens": write}}}}


def prompt(ts, text, kind="human", **kw):
    e = {"type": "user", "timestamp": ts.isoformat(), "message": {"role": "user", "content": text}, **kw}
    if kind:
        e["origin"] = {"kind": kind}
    return e


def write(path, entries):
    with open(path, "w") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")


def reset_model():
    conn = store.connect()
    try:
        with store.transaction(conn):
            conn.execute("UPDATE cost_model SET payload=? WHERE doc_key='model'", (json.dumps(ct.BUILTIN),))
    finally:
        conn.close()


class BreakEven(unittest.TestCase):
    def test_the_builtin_break_even(self):
        """D-328: ≈111k with the evaluation's weights (hand-off + /clear: the save turn reads the context
        SAVE_READS times, the new base is 45k); at C* the flow costs exactly what one later re-read of
        C* instead of the new base saves (the formula's definition)."""
        m = ct.builtin()
        be = ct.break_even(m)
        self.assertAlmostEqual(be, 111_284, delta=50)
        base = m["compaction"]["base_tokens"]
        self.assertAlmostEqual(ct.compaction_cost(m, be), ct.reread_cost(m, be - base), places=4)
        self.assertAlmostEqual(ct.compaction_cost(m, be), 1.01, places=2)          # "≈1 session-%"
        self.assertAlmostEqual(ct.reread_cost(m, 650_000), 9.945, places=3)        # the eval: 650k ≈ 10 %
        self.assertAlmostEqual(ct.weekly(m, 10.0), 1.57)

    def test_it_moves_with_the_weights(self):
        m = ct.builtin()
        m["weights"]["cache_write"] = 30.0                                          # dearer re-reads: earlier
        self.assertLess(ct.break_even(m), ct.break_even(ct.builtin()))
        m = ct.builtin()
        m["compaction"]["handoff_tokens"] = 30_000                                  # dearer hand-off: later
        self.assertGreater(ct.break_even(m), ct.break_even(ct.builtin()))

    def test_other_models_are_scaled_by_price(self):
        m = ct.builtin()
        k, h = ct.per_token(m), ct.per_token(m, "claude-haiku-4-5-20251001")
        self.assertAlmostEqual(h["read"] / k["read"], 0.1 / 0.2)
        self.assertAlmostEqual(h["write_1h"] / k["write_1h"], 2.0 / 8.0)
        self.assertAlmostEqual(k["write_5m"] / k["write_1h"], 5.0 / 8.0)
        with self.assertRaisesRegex(ct.FitError, "no price for model 'claude-unknown'"):
            ct.per_token(m, "claude-unknown")

    def test_validate(self):
        for bad, msg in (([], "a JSON object"), (dict(ct.BUILTIN, schema="x"), "schema"),
                         (dict(ct.BUILTIN, weights={"cache_read": 1}), "weights.cache_write"),
                         (dict(ct.BUILTIN, weights=dict(ct.BUILTIN["weights"], cache_read=-1)), "weights.cache_read"),
                         (dict(ct.BUILTIN, weights=dict(ct.BUILTIN["weights"], cache_write=0.5)), "above its cache read"),
                         (dict(ct.BUILTIN, compaction={}), "compaction.base_tokens"),
                         (dict(ct.BUILTIN, reference_model="gpt"), "reference_model"),
                         (dict(ct.BUILTIN, weekly_per_session=True), "weekly_per_session")):
            with self.assertRaisesRegex(ValueError, msg):
                ct.validate(bad)


class StoredModel(unittest.TestCase):
    def tearDown(self):
        reset_model()

    def test_builtin_without_a_stored_one_then_the_stored_one_audited(self):
        def audits():
            conn = store.connect()
            try:
                return [tuple(r) for r in conn.execute(
                    "SELECT action, actor FROM audit_log WHERE action='cost_model.set' ORDER BY id").fetchall()]
            finally:
                conn.close()
        self.assertEqual(ct.load()["source"], ct.BUILTIN["source"])                # none stored, or reset
        before = audits()
        m = ct.builtin()
        m.update(source="test fit", weights=dict(m["weights"], cache_write=20.0))
        r = ct.store_model(m)
        self.assertIn(r["status"], ("inserted", "updated"))
        got = ct.load()
        self.assertEqual((got["source"], got["weights"]["cache_write"]), ("test fit", 20.0))
        self.assertEqual(audits()[len(before):], [("cost_model.set", "cli")])
        with self.assertRaisesRegex(ValueError, "weights.output"):
            ct.store_model(dict(m, weights=dict(m["weights"], output=0)))
        self.assertEqual(ct.load()["source"], "test fit")                         # the bad one was not stored

    def test_a_broken_stored_model_raises(self):
        """Never a silent fall back to the built-in model (D-235): a stored model that doesn't
        validate (written around the action) is an error."""
        ct.store_model(ct.builtin())
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("UPDATE cost_model SET payload=? WHERE doc_key='model'", (json.dumps({"schema": "x"}),))
        finally:
            conn.close()
        with self.assertRaisesRegex(ValueError, "schema"):
            ct.load()

    def test_the_cli_prints_the_model(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(ct.main(["model"]), 0)
        self.assertIn("break-even 111k tokens", out.getvalue())


class Transcript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "s.jsonl")
        self.m = ct.builtin()
        ct._CACHE.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan(self):
        r1 = req(T0 + timedelta(seconds=5), 300_000, write=295_000, rid="A")
        write(self.path, [
            prompt(T0, "first question"),
            dict(r1, message=dict(r1["message"], usage=dict(r1["message"]["usage"], output_tokens=10))),
            r1,                                                                   # the same request: deduped
            {"type": "user", "timestamp": (T0 + timedelta(seconds=6)).isoformat(),
             "message": {"content": [{"type": "tool_result", "content": "x"}]}},  # not a prompt
            req(T0 + timedelta(seconds=9), 301_000, write=1000),
            prompt(T0 + timedelta(minutes=5), "[keep-alive] A new run starts"),
            prompt(T0 + timedelta(minutes=6), "<task-notification>done</task-notification>", kind="task-notification"),
            prompt(T0 + timedelta(minutes=7), "[Request interrupted by user]", kind=None),
            req(T0 + timedelta(minutes=8), 50_000, sidechain=True),               # a sidechain: skipped
            {"type": "system", "subtype": "compact_boundary", "timestamp": (T0 + timedelta(minutes=9)).isoformat()},
            prompt(T0 + timedelta(minutes=9), "This session is being continued", isCompactSummary=True),
            {"type": "assistant", "timestamp": T0.isoformat(), "message": {"model": "<synthetic>", "usage": {}}},
            "not json",
        ])
        with open(self.path, "a") as fh:
            fh.write('{"type": "user", "timest')                                 # a half-written line
        s = ct.scan(self.path)
        self.assertEqual([(r.context, r.output, r.reread) for r in s.requests],
                         [(300_000, 400, True), (301_000, 400, False)])
        self.assertEqual([p.kind for p in s.prompts], ["owner", "keepalive", "other", "summary"])
        self.assertEqual(s.compactions, [T0 + timedelta(minutes=9)])
        st = ct.context_state(s, self.m, T0 + timedelta(minutes=10), seen=SEEN)
        self.assertEqual((st["context"], st["estimated"]), (45_000, True))     # reset since: the base
        self.assertFalse(st["above"])

    def test_a_message_typed_during_a_turn_is_a_prompt(self):
        """Claude Code writes it as an attachment, not as a user entry (22.12.); a notice or another agent's message
        queued the same way is none, AFClaude's own message stays one."""
        def queued(minutes, text, kind="human", **kw):
            return {"type": "attachment", "timestamp": (T0 + timedelta(minutes=minutes)).isoformat(), "attachment": dict(
                {"type": "queued_command", "commandMode": "prompt", "origin": {"kind": kind}, "prompt": text}, **kw)}
        write(self.path, [
            prompt(T0, "<task-notification>done</task-notification>", kind="task-notification"),
            req(T0 + timedelta(minutes=1), 160_000),
            queued(2, [{"type": "text", "text": "wait, why did you do that?"}]),
            queued(3, "<task-notification>x</task-notification>", "task-notification", commandMode="task-notification"),
            queued(4, '<agent-message from="a1">done</agent-message>', "peer", isMeta=True),
            {"type": "attachment", "timestamp": T0.isoformat(), "attachment": {"type": "todo_reminder", "content": []}},
            queued(5, "<pasted_content id=\"1\">\n[keep-alive] Last mile\n</pasted_content>")])
        s = ct.scan(self.path)
        self.assertEqual([(p.ts, p.kind) for p in s.prompts],
                         [(T0, "other"), (T0 + timedelta(minutes=2), "owner"), (T0 + timedelta(minutes=5), "keepalive")])
        self.assertEqual(ct.mid_run_hold(s, T0 + timedelta(minutes=6), 150_000), "the owner wrote 4 min ago")

    def test_a_clear_entry_is_a_reset(self):
        """D-328: the new transcript of a session cleared by the keep-alive starts with the /clear command."""
        write(self.path, [
            prompt(T0, "<command-name>/clear</command-name>\n<command-message>clear</command-message>", kind=None),
            prompt(T0 + timedelta(seconds=2), "a plain message mentioning /clear"),
            req(T0 + timedelta(seconds=5), 45_000, write=45_000)])
        s = ct.scan(self.path)
        self.assertEqual(s.compactions, [T0])
        st = ct.context_state(s, self.m, T0 + timedelta(minutes=1), seen=SEEN)
        self.assertEqual((st["context"], st["estimated"]), (45_400, False))

    def fresh(self, entries):
        write(self.path, entries)
        st = ct.context_state(ct.scan(self.path), self.m, T0 + timedelta(hours=1), seen=SEEN)
        return st["fresh_cost"], st["fresh_weekly"], st["fresh_estimated"]

    def test_a_fresh_start_costs_the_first_request_after_the_last_clear(self):
        """D-700: by hand, opus (reference): 30,000 written at 15.3e-6, 15,000 - 2 read at the read weight,
        2 new at the input weight; the reply is left out."""
        k = ct.per_token(self.m)
        want = 30_000 * 15.3e-6 + 14_998 * k["read"] + 2 * k["input"]
        clear = "<command-name>/clear</command-name>\n<command-message>clear</command-message>"
        cost, wk, estimated = self.fresh([
            prompt(T0, clear, kind=None),
            req(T0 + timedelta(seconds=5), 45_000, write=30_000),
            req(T0 + timedelta(minutes=5), 200_000, write=155_000),
            {"type": "system", "subtype": "compact_boundary", "timestamp": (T0 + timedelta(minutes=6)).isoformat()},
            req(T0 + timedelta(minutes=7), 90_000, write=80_000)])           # a compaction doesn't move it
        self.assertFalse(estimated)
        self.assertAlmostEqual(cost, want, places=9)
        self.assertAlmostEqual(wk, want * 0.157, places=9)
        # cleared again, nothing sent since: the last clear that has a request still counts
        self.assertAlmostEqual(self.fresh([prompt(T0, clear, kind=None), req(T0 + timedelta(seconds=5), 45_000, write=30_000),
                                           prompt(T0 + timedelta(minutes=9), clear, kind=None)])[0], want, places=9)

    def cleared(self, name, written):
        """A session that starts with a /clear and writes `written` of 45,000 tokens."""
        path = os.path.join(os.path.dirname(self.path), name)
        write(path, [prompt(T0, "<command-name>/clear</command-name>", kind=None),
                     req(T0 + timedelta(seconds=5), 45_000, write=written)])
        return path

    def test_the_usual_cost_is_the_median_of_the_earlier_clears_with_its_colour_limits(self):
        paths = [self.cleared(f"c{n}", w) for n, w in enumerate((30_000, 20_000, 40_000))]
        never = os.path.join(os.path.dirname(self.path), "never")
        write(never, [req(T0, 45_000, write=45_000)])       # never cleared: not a clear's cost
        got = ct.usual_fresh([None, never, *paths], self.m)
        middle = ct.fresh_start_cost(ct.scan(paths[0]), self.m)[0]
        self.assertEqual(got, {"fresh_clears": 3, "fresh_usual": round(middle, 2),
                               "fresh_amber": round(middle * 1.25, 2), "fresh_red": round(middle * 1.5, 2)})
        self.assertEqual(ct.usual_fresh(paths[:2], self.m),
                         {"fresh_clears": 2, "fresh_usual": None, "fresh_amber": None, "fresh_red": None})
        # only the newest USUAL_CLEARS count; an unreadable one raises (D-235)
        self.assertEqual(ct.usual_fresh(paths * 5, self.m)["fresh_clears"], ct.USUAL_CLEARS)
        with self.assertRaises(OSError):
            ct.usual_fresh([os.path.join(os.path.dirname(self.path), "gone")], self.m)

    def test_a_fresh_start_without_a_clear_is_estimated_from_the_base(self):
        cost, wk, estimated = self.fresh([req(T0, 200_000, write=1000)])
        self.assertTrue(estimated)
        self.assertAlmostEqual(cost, 45_000 * 15.3e-6, places=9)
        self.assertAlmostEqual(wk, cost * 0.157, places=9)
        self.assertEqual(self.fresh([])[::2], (cost, True))
        # a compaction alone is no clear
        self.assertTrue(self.fresh([{"type": "system", "subtype": "compact_boundary", "timestamp": T0.isoformat()},
                                    req(T0 + timedelta(minutes=1), 60_000, write=50_000)])[2])

    def test_a_fresh_start_is_priced_by_its_own_model(self):
        clear = "<command-name>/clear</command-name>"
        entries = [prompt(T0, clear, kind=None),
                   req(T0 + timedelta(seconds=5), 45_000, write=45_000 - 2, model="claude-sonnet-5-5")]
        k = ct.per_token(self.m, "claude-sonnet-5-5")
        self.assertLess(k["write_1h"], ct.per_token(self.m)["write_1h"])
        self.assertAlmostEqual(self.fresh(entries)[0], 44_998 * k["write_1h"] + 2 * k["input"], places=9)
        self.assertAlmostEqual(self.fresh(entries[1:])[0], 45_000 * k["write_1h"], places=9)

    def test_context_state(self):
        write(self.path, [prompt(T0, "q"), req(T0 + timedelta(seconds=3), 250_000, write=2000)])
        st = ct.context_state(ct.scan(self.path), self.m, T0 + timedelta(minutes=20), seen=SEEN)
        self.assertEqual((st["context"], st["estimated"], st["warm"], st["above"]), (250_400, False, True, True))
        self.assertEqual(st["cache_expires_at"], T0 + timedelta(minutes=60, seconds=3))
        self.assertAlmostEqual(st["minutes_left"], 40.05, places=2)
        self.assertAlmostEqual(st["reread_cost"], 250_400 * 15.3e-6, places=6)
        self.assertEqual(ct.context_state(ct.Scan(), self.m, T0, seen=SEEN)["context"], None)

    def test_owner_messages_and_the_daily_split(self):
        write(self.path, [
            prompt(T0, "morning question"),                                       # after a long gap: a re-read
            req(T0 + timedelta(seconds=5), 600_000, write=600_000 - 2),
            req(T0 + timedelta(seconds=30), 601_000, write=1000),
            prompt(T0 + timedelta(minutes=10), "[keep-alive] continue"),
            req(T0 + timedelta(minutes=10, seconds=5), 602_000, write=1000),
            prompt(T0 + timedelta(minutes=20), "and this?"),                      # warm
            req(T0 + timedelta(minutes=20, seconds=5), 603_000, write=1000),
        ])
        s = ct.scan(self.path)
        msgs = ct.owner_messages(s, self.m, T0 - timedelta(days=1))
        self.assertEqual([(x["reread"], x["reread_tokens"], x["requests"], x["gap_min"]) for x in msgs],
                         [(False, 0, 1, 10), (True, 599_998, 2, None)])           # newest first, no text
        self.assertNotIn("question", json.dumps(msgs))
        first = sum(sum(r.cost(self.m).values()) for r in s.requests[:2])
        self.assertAlmostEqual(msgs[1]["session_pct"], round(first, 2))
        self.assertAlmostEqual(msgs[1]["weekly_pct"], round(first * 0.157, 3))
        days = ct.daily_split(s, self.m, T0 - timedelta(days=1))
        self.assertEqual(len(days), 1)
        d = days[0]
        self.assertEqual((d["day"], d["requests"], d["n_rereads"]), ("2026-10-13", 4, 1))
        self.assertAlmostEqual(d["rereads"], round(599_998 * 15.3e-6, 1))
        self.assertAlmostEqual(d["total"], round(d["rereads"] + d["warm_reads"] + d["writes"] + d["output"], 1), places=0)
        b = ct.context_block(self.path, T0 + timedelta(minutes=30), self.m)
        self.assertEqual(set(b), {"live", "messages", "days", "model"})
        self.assertEqual(b["live"]["context"], 603_400)
        self.assertEqual(b["model"]["break_even"], ct.break_even(self.m))
        self.assertEqual(ct.context_block(None, T0, self.m), {"error": "no transcript of the task-manager session"})


class Decide(unittest.TestCase):
    """The triggers (D-238, D-307) on a context state."""
    def state(self, ctx=300_000, idle=timedelta(minutes=55)):
        last = T0
        return {"context": ctx, "last_request_at": last, "cache_expires_at": last + timedelta(hours=1),
                "break_even": 177_000, "threshold": 150_000}, last + idle

    def test_matrix(self):
        st, now = self.state()
        d = ct.decide(now, st, run_using=False, run_ended=False, busy=None)
        self.assertEqual((d.due, d.trigger, d.key), (True, "idle", "compact-" + T0.isoformat()))
        st, now = self.state(ctx=149_000)
        self.assertIn("below the threshold 150k", ct.decide(now, st, run_using=False, run_ended=True, busy=None).reason)
        st, now = self.state(ctx=160_000)                       # D-307: under the break-even, still due
        self.assertTrue(ct.decide(now, st, run_using=False, run_ended=True, busy=None).due)
        st, now = self.state()
        self.assertEqual(ct.decide(now, st, run_using=True, run_ended=False, busy=None).reason,
                         "a keep-alive run is using the session")
        self.assertEqual(ct.decide(now, st, run_using=False, run_ended=False, busy="a turn is running").reason,
                         "a turn is running")
        d = ct.decide(now, st, run_using=False, run_ended=True, busy=None, never_below="not below since 10:00")
        self.assertEqual((d.due, d.missed, d.reason), (False, False, "not below since 10:00"))
        st, now = self.state(idle=timedelta(minutes=10))
        d = ct.decide(now, st, run_using=False, run_ended=True, busy=None)
        self.assertEqual((d.due, d.trigger), (True, "run-end"))                    # the run end: at once
        d = ct.decide(now, st, run_using=False, run_ended=False, busy=None)
        self.assertFalse(d.due)
        self.assertIn("idle 10 min: compacts at", d.reason)
        st, now = self.state(idle=timedelta(minutes=49, seconds=59))
        self.assertFalse(ct.decide(now, st, run_using=False, run_ended=False, busy=None).due)
        st, now = self.state(idle=timedelta(minutes=50))
        self.assertTrue(ct.decide(now, st, run_using=False, run_ended=False, busy=None).due)
        for idle in (timedelta(minutes=57, seconds=1), timedelta(minutes=61)):    # within SEND_MARGIN / expired
            st, now = self.state(idle=idle)
            d = ct.decide(now, st, run_using=False, run_ended=True, busy=None)
            self.assertEqual((d.due, d.missed), (False, True))
        self.assertIn("no request", ct.decide(T0, {"context": None, "break_even": 1}, run_using=False,
                                              run_ended=False, busy=None).reason)

    def test_mid_run(self):
        """D-307: during a run, at an idle point above the threshold: a mid-run compaction, unless
        mid_run_hold, a busy session or a cache about to expire holds it."""
        st, now = self.state(idle=timedelta(minutes=2))
        d = ct.decide(now, st, run_using=True, run_ended=False, busy=None, mid_run_hold=None)
        self.assertEqual((d.due, d.trigger, d.key), (True, "mid-run", "compact-" + T0.isoformat()))
        self.assertIn("passed the threshold 150k during the run", d.reason)
        for kw, why in (({"mid_run_hold": "the owner wrote 3 min ago"}, "the owner wrote 3 min ago"),
                        ({"mid_run_hold": None, "busy": "a subagent is working"}, "a subagent is working")):
            d = ct.decide(now, st, run_using=True, run_ended=False, **dict({"busy": None}, **kw))
            self.assertEqual((d.due, d.reason), (False, f"a keep-alive run is using the session (no mid-run "
                                                        f"compaction: {why})"))
        st, now = self.state(idle=timedelta(minutes=58))
        d = ct.decide(now, st, run_using=True, run_ended=False, busy=None, mid_run_hold=None)
        self.assertEqual((d.due, d.missed), (False, False))
        self.assertIn("the prompt cache expires too soon", d.reason)
        st, now = self.state(ctx=149_000, idle=timedelta(minutes=2))                # below: nothing to do
        self.assertIn("below the threshold", ct.decide(now, st, run_using=True, run_ended=False, busy=None,
                                                       mid_run_hold=None).reason)


class MidRunHold(unittest.TestCase):
    """D-307's loop and owner guards (compact_timing.mid_run_hold)."""
    def scan(self, reqs, prompts=(), compactions=(), clears=()):
        return ct.Scan(requests=[ct.Request(ts=t, model="claude-opus-5-5", read=c) for t, c in reqs],
                       prompts=[ct.Prompt(t, k) for t, k in prompts], compactions=sorted([*compactions, *clears]), clears=list(clears))

    def test_no_compaction_yet(self):
        s = self.scan([(T0, 100_000), (T0 + timedelta(minutes=30), 200_000)])
        self.assertIsNone(ct.mid_run_hold(s, T0 + timedelta(minutes=31), 150_000))

    def test_not_within_20_minutes_of_the_last_clear(self):
        """D-418: counted from the /clear; a compaction by Claude Code itself after it moves nothing."""
        c = T0 + timedelta(minutes=10)
        reqs = [(T0, 300_000), (c + timedelta(minutes=5), 60_000), (c + timedelta(minutes=18), 160_000)]
        for auto in ((), (c + timedelta(minutes=4),)):
            s = self.scan(reqs, clears=[c], compactions=auto)
            self.assertIn("not again before", ct.mid_run_hold(s, c + timedelta(minutes=19), 150_000))
            self.assertIsNone(ct.mid_run_hold(s, c + timedelta(minutes=20), 150_000))
        self.assertIsNone(ct.mid_run_hold(self.scan(reqs, compactions=[c]), c + timedelta(minutes=19), 150_000))

    def test_only_once_the_context_grew_past_the_threshold_anew(self):
        """A compaction that left the context above the threshold would repeat: held until a request
        after it was below the threshold."""
        c = T0
        s = self.scan([(c + timedelta(minutes=5), 155_000), (c + timedelta(minutes=90), 170_000)], compactions=[c])
        self.assertIn("has not been below the threshold since the compaction",
                      ct.mid_run_hold(s, c + timedelta(hours=2), 150_000))
        s = self.scan([(c + timedelta(minutes=5), 90_000), (c + timedelta(minutes=90), 170_000)], compactions=[c])
        self.assertIsNone(ct.mid_run_hold(s, c + timedelta(hours=2), 150_000))

    def test_not_while_the_owner_chats(self):
        """D-262/D-307: the owner's typed message or their dashboard message (inbox) within 10 min holds it;
        the keep-alive's own messages and task notifications don't."""
        now = T0 + timedelta(hours=1)
        for kind in ("owner", "inbox"):
            s = self.scan([(T0, 200_000)], prompts=[(now - timedelta(minutes=9), kind)])
            self.assertEqual(ct.mid_run_hold(s, now, 150_000), "the owner wrote 9 min ago")
            s = self.scan([(T0, 200_000)], prompts=[(now - timedelta(minutes=10), kind)])
            self.assertIsNone(ct.mid_run_hold(s, now, 150_000))
        s = self.scan([(T0, 200_000)], prompts=[(now - timedelta(minutes=1), k) for k in ("keepalive", "other")])
        self.assertIsNone(ct.mid_run_hold(s, now, 150_000))

    def test_an_inbox_message_is_its_own_prompt_kind(self):
        e = {"origin": {"kind": "human"}}
        self.assertEqual(ct.prompt_kind(e, "[AFClaude inbox #12] The owner wrote this"), "inbox")
        self.assertEqual(ct.prompt_kind(e, "[AFClaude] something else"), "keepalive")
        notice = prompts.default("proposal_notice").replace("{id}", "13")
        self.assertEqual(ct.prompt_kind(e, notice), "keepalive")                    # an agent's, not the owner's
        self.assertEqual(ct.prompt_kind(e, "a question"), "owner")

    def test_colour_limits(self):
        """D-618/D-684: the size and the next message's cost turn amber and red at the same sizes."""
        m = ct.builtin()
        lim = ct.context_limits(m, 150_000)
        self.assertEqual((lim["amber_tokens"], lim["red_tokens"]), (125_000, 150_000))
        self.assertAlmostEqual(lim["amber_cost"], ct.reread_cost(m, 125_000))
        self.assertAlmostEqual(lim["red_cost"], ct.reread_cost(m, 150_000))
        for tokens, level in ((124_999, "ok"), (125_000, "amber"), (149_999, "amber"), (150_000, "red")):
            self.assertEqual(ct.context_level(tokens, lim), level, tokens)
        self.assertEqual(ct.context_limits(m, 300_000)["amber_tokens"], 275_000)       # another clearing point
        st = ct.context_state(ct.Scan(), m, T0, 200_000, seen=SEEN)
        self.assertEqual((st["level"], st["amber_tokens"], st["red_tokens"]), (None, 175_000, 200_000))

    def test_context_state_threshold(self):
        m = ct.builtin()
        s = self.scan([(T0, 160_000)])
        st = ct.context_state(s, m, T0, 150_000, seen=SEEN)
        self.assertEqual((st["level"], st["red_tokens"]), ("red", 150_000))
        self.assertEqual((st["threshold"], st["above"], st["break_even"]), (150_000, True, ct.break_even(m)))
        s = self.scan([(T0, 60_000), (T0 + timedelta(minutes=5), 100_000)])        # no fixed one: its own point
        st = ct.context_state(s, m, T0, seen=SEEN)
        self.assertEqual((st["start"], st["threshold"], st["above"]), (60_000, ct.clearing_point(m, 60_000, 0), False))


class ClearingPoint(unittest.TestCase):
    """D-608/D-701: each session is cleared at what it started with plus the calculated room."""
    def scan(self, reqs, compactions=()):
        return ct.Scan(requests=[ct.Request(ts=T0 + timedelta(minutes=t), model="claude-opus-5-5", read=c - w, write=w)
                                 for t, c, w in reqs], compactions=[T0 + timedelta(minutes=t) for t in compactions])

    def test_the_numbers_of_the_measurement(self):
        m = ct.builtin()                      # the weights of 14.10.2026, 22,788 tokens read from the cache
        self.assertAlmostEqual(ct.clearing_point(m, 75_000, 52_212), 195_000, delta=1_000)
        self.assertAlmostEqual(ct.clearing_point(m, 60_000, 37_212), 168_500, delta=1_000)

    def test_it_is_the_cheapest_size(self):
        m, start, written = ct.builtin(), 75_000, 52_212
        k = ct.per_token(m)
        clear = (written * k["write_1h"] + (start - written) * k["read"] + ct.CLEAR_SAVE_WRITE * k["write_1h"]
                 + ct.CLEAR_SAVE_OUTPUT * k["output"])

        def per_request(n):                   # a cycle of n requests, added up one by one
            full = start + n * ct.GROWTH_PER_REQUEST
            reads = sum(start + i * ct.GROWTH_PER_REQUEST for i in range(1, n + 1))
            return (clear + (ct.CLEAR_SAVE_REQUESTS * full + reads) * k["read"]) / n
        best = min(range(2, 200), key=per_request)
        self.assertAlmostEqual(ct.clearing_point(m, start, written), start + best * ct.GROWTH_PER_REQUEST,
                               delta=ct.GROWTH_PER_REQUEST)

    def test_the_bounds(self):
        m = ct.builtin()
        self.assertEqual(ct.clearing_point(m, 10_000, 1_000), ct.POINT_MIN)
        self.assertEqual(ct.clearing_point(m, 160_000, 160_000), ct.POINT_MAX)

    def test_a_start_that_cannot_be_one_is_an_error(self):
        for start, written in ((0, 0), (-5, 0), (50_000, 60_000), (50_000, -1)):
            with self.subTest(start=start, written=written), self.assertRaisesRegex(ValueError, "no clearing point"):
                ct.clearing_point(ct.builtin(), start, written)

    def test_the_start_is_the_first_request_after_the_last_reset(self):
        m = ct.builtin()
        s = self.scan([(0, 50_000, 50_000), (5, 180_000, 2_000), (12, 75_000, 52_212), (20, 190_000, 3_000)], [10])
        st = ct.context_state(s, m, T0 + timedelta(minutes=21), seen=SEEN)
        self.assertEqual((st["start"], st["threshold"]), (75_000, ct.clearing_point(m, 75_000, 52_212)))
        self.assertEqual((st["level"], st["amber_tokens"]), ("amber", st["threshold"] - 25_000))     # D-618

    def test_right_after_a_reset_nothing_is_due(self):
        m = ct.builtin()
        st = ct.context_state(self.scan([(0, 300_000, 9_000)], [10]), m, T0 + timedelta(minutes=11), seen=SEEN)
        self.assertEqual((st["start"], st["estimated"], st["above"]), (m["compaction"]["base_tokens"], True, False))


def auto(ts, tokens, version, trigger="auto"):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": ts.isoformat(), "version": version,
            "compactMetadata": {"trigger": trigger, "preTokens": tokens}}


class Cap(unittest.TestCase):
    """The clearing point stays below the size at which Claude Code compacts by itself."""
    MODEL = "claude-opus-5-6"

    def state(self, seen, version="2.1.312", ctx=160_000, threshold=None):
        s = ct.Scan(requests=[ct.Request(T0, self.MODEL, read=22_788, write=52_212, version=version),
                              ct.Request(T0 + timedelta(hours=1), self.MODEL, read=ctx, version=version)])
        return ct.context_state(s, ct.builtin(), T0 + timedelta(hours=1, minutes=1), threshold, seen=seen)

    def test_below_the_lowest_automatic_compaction_of_this_model_and_version(self):
        seen = {ct.size_key(self.MODEL, "2.1.312"): {"high": 237_000, "auto": 190_000},
                ct.size_key(self.MODEL, "2.1.358"): {"high": 364_085, "auto": 365_004}}
        st = self.state(seen, ctx=176_000)
        self.assertEqual((st["threshold"], st["red_tokens"], st["above"]), (175_000, 175_000, True))
        self.assertEqual(st["uncapped"], ct.clearing_point(ct.builtin(), 75_000, 52_212))
        self.assertIn("compacted claude-opus-5-6 under Claude Code 2.1.312 by itself at 190k", st["capped"])
        st = self.state(seen, version="2.1.358")                                # another version: its own sizes
        self.assertEqual((st["threshold"], st["capped"]), (st["uncapped"], None))
        self.assertEqual(self.state(seen, threshold=400_000, version="2.1.358")["threshold"], 350_004)     # the owner's size too

    def test_a_pair_not_seen_above_200k_is_held_at_150k(self):
        for seen in ({}, {ct.size_key(self.MODEL, "2.1.312"): {"high": 200_000}},
                     {ct.size_key(self.MODEL, "2.1.358"): {"high": 364_085}}):
            st = self.state(seen)
            self.assertEqual((st["threshold"], st["above"]), (150_000, True))
            self.assertIn("was not seen above 200k yet", st["capped"])
        self.assertIsNone(self.state({ct.size_key(self.MODEL, "2.1.312"): {"high": 200_001}})["capped"])
        low = {ct.size_key(self.MODEL, "2.1.312"): {"high": 170_753, "auto": 164_181}}
        self.assertEqual(self.state(low)["threshold"], 149_181)                 # both hold: the lower one
        self.assertEqual(self.state({}, threshold=120_000)["capped"], None)     # already lower

    def test_read_from_the_transcripts_subagents_included(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "p", "s", "subagents"))
            write(os.path.join(d, "p", "s.jsonl"), [req(T0, 166_000, model=self.MODEL, version="2.1.312"),
                                                    auto(T0, 167_000, "2.1.312"), auto(T0, 40_000, "2.1.312", "manual")])
            write(os.path.join(d, "p", "s", "subagents", "agent-1.jsonl"), [
                auto(T0, 164_181, "2.1.312"),                                   # no request before it: the next one's model
                req(T0, 90_000, model=self.MODEL, version="2.1.312"),
                req(T0, 210_000, model=self.MODEL, version="2.1.358")])
            self.assertEqual(ct.read_sizes(d), {ct.size_key(self.MODEL, "2.1.312"): {"high": 166_000, "auto": 164_181},
                                                ct.size_key(self.MODEL, "2.1.358"): {"high": 210_000}})

    def test_remembered_and_merged(self):
        testenv.fresh_db(self)
        self.assertEqual(ct.context_sizes(), {})
        k = ct.size_key(self.MODEL, "2.1.312")
        self.assertEqual(ct.note_sizes({k: {"high": 166_000, "auto": 165_000}}, "runner:sampler", "runner"),
                         {k: {"high": 166_000, "auto": 165_000}})
        ct.note_sizes({k: {"high": 170_000, "auto": 166_000}}, "runner:sampler", "runner")
        self.assertEqual(ct.context_sizes(), {k: {"high": 170_000, "auto": 165_000}})
        self.assertEqual(ct.note_sizes({k: {"high": 9}}, "runner:sampler", "runner"), {})       # read again: nothing new


class Fit(unittest.TestCase):
    """The re-fit (the monthly usage review): known weights are recovered from synthetic samples."""
    TRUE = {"read": 3.0, "write": 1.9, "io": 3.0, "const": 0.5}       # session-% per API dollar

    def data(self, n=120, seed=1):
        rnd = random.Random(seed)
        samples, reqs = [], []
        t = T0
        pct, wpct = 0.0, 10.0
        reset = (T0 + timedelta(hours=200)).isoformat().replace("T", " ")
        samples.append(self.sample(t, pct, wpct, reset))
        for i in range(n):
            reads, writes, outs = rnd.randint(0, 3_000_000), rnd.randint(0, 300_000), rnd.randint(0, 40_000)
            r = ct.Request(ts=t + timedelta(minutes=7), model="claude-opus-5-5", read=reads, write=writes,
                           output=outs, input=10)
            reqs.append(r)
            f = r.dollars()
            rise = (self.TRUE["read"] * f["read"] + self.TRUE["write"] * f["write"] + self.TRUE["io"] * f["io"]
                    + self.TRUE["const"] + rnd.gauss(0, 0.05))
            pct += rise
            wpct += rise * 0.16
            t += timedelta(minutes=15)
            samples.append(self.sample(t, pct, wpct, reset))
        return samples, reqs

    @staticmethod
    def sample(t, pct, wpct, reset):
        return {"at": t.isoformat(), "usage": {"fetched_at": t.isoformat().replace("T", " "),
                                               "session": {"percent": round(pct, 3), "resets_at": reset},
                                               "weekly": {"percent": round(wpct, 3), "resets_at": reset}}}

    def test_recovers_the_weights(self):
        samples, reqs = self.data()
        sc = ct.Scan(requests=[ct.Request(ts=T0 + timedelta(hours=1, seconds=1), model="claude-opus-5-5", read=55_000,
                                          input=10)], compactions=[T0 + timedelta(hours=1)])
        m = ct.fit(samples, reqs, ct.builtin(), T0 + timedelta(days=2), [sc])
        w = m["weights"]
        self.assertAlmostEqual(w["cache_read"], 3.0 * 0.2, delta=0.02)
        self.assertAlmostEqual(w["cache_write"], 1.9 * 8, delta=0.3)
        self.assertAlmostEqual(w["output"], 3.0 * 20, delta=1.0)
        self.assertAlmostEqual(w["input"], 3.0 * 4, delta=0.3)
        self.assertAlmostEqual(m["weekly_per_session"], 0.16, delta=0.005)
        self.assertGreater(m["fit"]["r2"], 0.99)
        self.assertAlmostEqual(m["fit"]["const_pct"], 0.5, delta=0.05)
        self.assertEqual((m["fit"]["n"], m["compaction"]["base_tokens"]), (120, 55_010))
        self.assertNotIn("summary_tokens", m["compaction"])                        # D-328: no summary any more
        ct.validate(m)

    def test_refuses_a_poor_fit(self):
        samples, reqs = self.data(n=20)
        with self.assertRaisesRegex(ct.FitError, "only 20 active sample intervals"):
            ct.fit(samples, reqs, ct.builtin(), T0)
        samples, reqs = self.data()
        for s in samples:                                                          # the meters say nothing
            s["usage"]["session"]["percent"] = 5.0
        with self.assertRaises(ct.FitError):
            ct.fit(samples, reqs, ct.builtin(), T0)
        samples, reqs = self.data()
        reqs[3].model = "claude-unknown"
        with self.assertRaisesRegex(ct.FitError, "no price for model"):
            ct.fit(samples, reqs, ct.builtin(), T0)

    def test_intervals_skip_resets_gaps_and_drops(self):
        reset = "2026-10-20 10:00:00+00:00"
        other = "2026-10-21 10:00:00+00:00"
        s = [self.sample(T0, 10, 1, reset), self.sample(T0 + timedelta(minutes=15), 12, 1, reset),
             self.sample(T0 + timedelta(minutes=30), 1, 1, other),                 # a session reset
             self.sample(T0 + timedelta(minutes=90), 3, 1, other),                 # a gap
             self.sample(T0 + timedelta(minutes=105), 2, 1, other)]                # a drop
        reqs = [ct.Request(ts=T0 + timedelta(minutes=m), model="claude-opus-5-5", read=1000) for m in (5, 20, 95, 100)]
        iv = ct.intervals(s, reqs)
        self.assertEqual([(x["from"], x["d_session"]) for x in iv], [(T0, 2.0)])

    def test_read_samples_skips_stale_rows(self):
        conn = store.connect()
        try:
            for i, stale in enumerate((False, True)):
                row = self.sample(T0 + timedelta(minutes=15 * i), 10 + i, 1, "2026-10-20 10:00:00+00:00")
                row["usage"]["stale"] = stale
                actions.append(conn, "usage.sample", json.dumps(row), actor="runner:sampler", via="runner")
            got = ct.read_samples(T0 - timedelta(minutes=1), conn)
        finally:
            conn.close()
        self.assertEqual([r["usage"]["session"]["percent"] for r in got], [10])


if __name__ == "__main__":
    unittest.main()
