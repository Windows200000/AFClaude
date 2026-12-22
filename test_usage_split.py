#!/usr/bin/env python3
"""Tests for usage_split.py (goal 12 S2/S3 core; D-138, D-235): driver_of (typed-message matcher: whitespace
tolerance, other session, older than 10 min; peer / task-notification / compaction entries; a subagent takes its
parent's driver at its time), the prefix matcher on a synthetic transcript fixture, category_of, cost_of (cost
model reuse, five token kinds, an unpriced model raises). Synthetic data only.

    python3 -m unittest test_usage_split
"""
import json
import os
import unittest
from datetime import datetime, timedelta, timezone

import testenv  # noqa: F401  (hermetic DB/config; before any AFClaude module)
import compact_timing
import usage_split as us

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "testdata", "usage_split_transcript.jsonl")
SID = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
UTC = timezone.utc


def t(hms: str) -> datetime:
    h, m, s = (int(x) for x in hms.split(":"))
    return datetime(2026, 10, 20, h, m, s, tzinfo=UTC)


def fixture() -> list:
    with open(FIXTURE) as f:
        return [json.loads(line) for line in f if line.strip()]


def prompt(n: int, hms: str, text: str, **kw) -> dict:
    e = {"type": "user", "uuid": f"p{n}", "timestamp": f"2026-10-20T{hms}.000Z", "origin": {"kind": "human"},
         "message": {"role": "user", "content": text}}
    e.update(kw)
    return e


def row(text: str, hms: str, driver: str = "auto", session: str = SID) -> us.TypedRow:
    return us.TypedRow(session, t(hms), driver, us.text_hash(text))  # type: ignore[arg-type]


def seq(track: us.DriverTrack) -> list:
    return [(c.at.strftime("%H:%M:%S"), c.driver) for c in track.changes]


class PrefixMatcher(unittest.TestCase):
    def test_fixture_history(self):
        track = us.driver_of_prefix(fixture())
        self.assertEqual(track.source, "prefix")
        # keep-alive text = auto; owner prompt = owner; the inbox delivery (owner, no change), tool result,
        # task notification, peer, /compact, summary, local output, interrupt, sidechain: no change;
        # a pasted AFClaude prompt = auto
        self.assertEqual(seq(track), [("10:00:00", "auto"), ("10:30:00", "owner"), ("11:00:00", "auto")])
        self.assertTrue(all(c.via == "prefix" for c in track.changes))

    def test_inbox_message_is_the_owners(self):
        track = us.driver_of_prefix([prompt(1, "10:00:00", "[keep-alive] go"),
                                     prompt(2, "10:10:00", "[AFClaude inbox #3] hello")])
        self.assertEqual(seq(track), [("10:00:00", "auto"), ("10:10:00", "owner")])

    def test_a_proposal_notice_is_afclaudes(self):
        import inbox
        import store
        notice = inbox.now_message({"id": 8, "created_at": "2026-10-21T08:00:00Z", "text": "P-1 by agent:x (task.edit): t",
                                    "origin": store.PROPOSAL_ORIGIN}, None)
        self.assertEqual((us.prefix_driver(notice), us.prefix_driver("[AFClaude inbox #8] hello")), ("auto", "owner"))

    def test_initial_driver_kept(self):
        track = us.driver_of_prefix([prompt(1, "10:00:00", "[keep-alive] go")], initial="auto")
        self.assertEqual(track.changes, ())
        self.assertEqual(track.at(t("12:00:00")), "auto")


class TypedMatcher(unittest.TestCase):
    def test_fixture_typed(self):
        rows = [row("[keep-alive] Continue the run: budget 20%.", "09:59:58"),
                row("[AFClaude usage review] Go ahead.", "10:59:59"),
                row("[AFClaude inbox #4] Please also check the dashboard.", "10:39:59", "owner")]
        track = us.driver_of(SID, fixture(), rows)
        self.assertEqual(track.source, "typed")
        # the unmatched "Hi, what is the status?" is the owner's; a pasted wrapper hashes like the plain text
        self.assertEqual(seq(track), [("10:00:00", "auto"), ("10:30:00", "owner"), ("11:00:00", "auto")])
        self.assertEqual([c.via for c in track.changes], ["typed", "unmatched", "typed"])

    def test_whitespace_tolerant(self):
        rows = [row("[keep-alive]   Continue\n  the run.\n", "09:59:00")]
        track = us.driver_of(SID, [prompt(1, "10:00:00", "[keep-alive] Continue the\trun.")], rows)
        self.assertEqual(seq(track), [("10:00:00", "auto")])

    def test_other_session_refused(self):
        rows = [row("[keep-alive] go", "09:59:00", session=OTHER)]
        track = us.driver_of(SID, [prompt(1, "10:00:00", "[keep-alive] go")], rows)
        self.assertEqual((track.changes[0].driver, track.changes[0].via), ("owner", "unmatched"))

    def test_older_than_ten_minutes_refused(self):
        entry = [prompt(1, "10:00:00", "[keep-alive] go")]
        self.assertEqual(us.driver_of(SID, entry, [row("[keep-alive] go", "09:49:59")]).changes[0].driver, "owner")
        self.assertEqual(us.driver_of(SID, entry, [row("[keep-alive] go", "09:50:00")]).changes[0].driver, "auto")

    def test_sent_after_the_entry_refused(self):
        track = us.driver_of(SID, [prompt(1, "10:00:00", "[keep-alive] go")], [row("[keep-alive] go", "10:00:01")])
        self.assertEqual(track.changes[0].driver, "owner")

    def test_a_row_matches_once(self):
        entries = [prompt(1, "10:00:00", "go on"), prompt(2, "10:02:00", "go on")]
        track = us.driver_of(SID, entries, [row("go on", "09:59:00")], initial="owner")
        self.assertEqual(seq(track), [("10:00:00", "auto"), ("10:02:00", "owner")])

    def test_latest_row_wins(self):
        rows = [row("go on", "09:55:00", "auto"), row("go on", "09:59:00", "owner")]
        track = us.driver_of(SID, [prompt(1, "10:00:00", "go on")], rows)
        self.assertEqual(track.changes[0].driver, "owner")

    def test_non_prompts_never_change_the_driver(self):
        rows = [row("[keep-alive] go", "09:59:00")]
        noise = [
            prompt(2, "10:01:00", "<task-notification>x</task-notification>", origin={"kind": "task-notification"}),
            prompt(3, "10:02:00", "from a peer", origin={"kind": "peer"}),
            prompt(4, "10:03:00", "summary", origin=None, isCompactSummary=True),
            prompt(5, "10:04:00", "/compact Keep this", origin=None),
            prompt(6, "10:05:00", "<command-name>/model</command-name>", origin=None),
            prompt(7, "10:06:00", [{"type": "tool_result", "tool_use_id": "x", "content": "r"}], origin=None),
            prompt(8, "10:07:00", "sidechain words", isSidechain=True),
            prompt(9, "10:08:00", "meta words", isMeta=True),
            {"type": "assistant", "timestamp": "2026-10-20T10:09:00.000Z", "message": {}},
        ]
        track = us.driver_of(SID, [prompt(1, "10:00:00", "[keep-alive] go")] + noise, rows)
        self.assertEqual(seq(track), [("10:00:00", "auto")])

    def test_unknown_origin_raises(self):
        with self.assertRaises(us.SplitError):
            us.driver_of(SID, [prompt(1, "10:00:00", "hi", origin={"kind": "scheduled"})], [])

    def test_unreadable_time_and_order_raise(self):
        with self.assertRaises(us.SplitError):
            us.driver_of(SID, [prompt(1, "10:00:00", "hi", timestamp="soon")], [])
        with self.assertRaises(us.SplitError):
            us.driver_of(SID, [prompt(1, "10:10:00", "hi"), prompt(2, "10:00:00", "[keep-alive] x")], [])


def queued(n: int, hms: str, text: str, kind: str = "human") -> dict:
    """What Claude Code writes for a message typed while a turn was running (owner_words.queued_prompt)."""
    return {"type": "attachment", "uuid": f"q{n}", "timestamp": t(hms).isoformat(),
            "attachment": {"type": "queued_command", "commandMode": "prompt", "origin": {"kind": kind}, "prompt": text}}


class TypedDuringATurn(unittest.TestCase):
    def test_it_is_a_real_prompt(self):
        es = [prompt(1, "10:00:00", "[keep-alive] go"), queued(2, "10:10:00", "how is it going"),
              queued(3, "10:20:00", "[AFClaude usage review] Go ahead."), queued(4, "10:30:00", "done", kind="task-notification")]
        rows = [row("[keep-alive] go", "09:59:58"), row("[AFClaude usage review] Go ahead.", "10:19:58")]
        track, prompts = us.classify(SID, es, rows)
        self.assertEqual(seq(track), [("10:00:00", "auto"), ("10:10:00", "owner"), ("10:20:00", "auto")])
        self.assertEqual([(p.uuid, p.missed) for p in prompts][1:], [("q2", False), ("q3", False)])

    def test_it_can_start_a_run_in_chat(self):
        track, _ = us.classify(SID, [queued(1, "10:00:00", "build it")], [], "owner", us.SOURCE_TYPED, [t("10:00:00")])
        self.assertEqual(seq(track), [("10:00:00", "auto")])


class ChatStarts(unittest.TestCase):
    """A run started in chat (D-417): the owner's message that started it is the run's start."""
    def test_the_start_is_afclaudes_until_the_owners_next_prompt(self):
        es = [prompt(1, "10:00:00", "how is it going"), prompt(2, "10:05:00", "build it"), prompt(3, "11:00:00", "and now?")]
        track, prompts = us.classify(SID, es, [], None, us.SOURCE_TYPED, [t("10:05:00")])
        self.assertEqual(seq(track), [("10:00:00", "owner"), ("10:05:00", "auto"), ("11:00:00", "owner")])
        self.assertEqual([p.via for p in prompts], ["unmatched", us.VIA_CHAT_RUN, "unmatched"])
        self.assertFalse(any(p.missed for p in prompts))

    def test_a_typed_prompt_keeps_its_own_verdict(self):
        es = [prompt(1, "10:00:00", "[keep-alive] go")]
        track, prompts = us.classify(SID, es, [row("[keep-alive] go", "09:59:58")], None, us.SOURCE_TYPED, [t("10:00:00")])
        self.assertEqual((seq(track), prompts[0].via), ([("10:00:00", "auto")], "typed"))


class SubagentDriver(unittest.TestCase):
    def test_takes_the_parents_driver_at_its_time(self):
        track = us.driver_of_prefix(fixture())
        self.assertEqual(track.at(t("10:00:00")), "auto")
        self.assertEqual(track.at(t("10:29:59")), "auto")
        self.assertEqual(track.at(t("10:30:00")), "owner")
        self.assertEqual(track.at(t("10:59:59")), "owner")
        self.assertEqual(track.at(t("23:00:00")), "auto")

    def test_unknown_driver_raises(self):
        track = us.driver_of_prefix([prompt(1, "10:00:00", "[keep-alive] go")])
        with self.assertRaises(us.SplitError):
            track.at(t("09:00:00"))
        self.assertEqual(us.driver_of_prefix([], initial="owner").at(t("09:00:00")), "owner")


class Categories(unittest.TestCase):
    def test_table(self):
        self.assertEqual(us.category_of("afclaude", "auto"), "run")
        self.assertEqual(us.category_of("owner", "auto"), "continued")
        self.assertEqual(us.category_of("afclaude", "owner"), "design")
        self.assertEqual(us.category_of("owner", "owner"), "user_local")
        self.assertEqual(us.CATEGORIES[-1], "other_devices")
        with self.assertRaises(us.SplitError):
            us.category_of("nobody", "auto")  # type: ignore[arg-type]


class Cost(unittest.TestCase):
    model = compact_timing.builtin()

    def req(self, model="claude-opus-5-5", **kw) -> compact_timing.Request:
        return compact_timing.Request(ts=t("10:00:00"), model=model, **kw)

    def test_reference_model_by_kind(self):
        r = self.req(input=1000, write=2000, write_5m=0, read=100_000, output=500)
        w = self.model["weights"]
        want = (1000 * w["input"] + 2000 * w["cache_write"] + 100_000 * w["cache_read"] + 500 * w["output"]) / 1e6
        self.assertAlmostEqual(us.cost_of(self.model, r), want)

    def test_five_minute_write_priced_apart(self):
        one_h = us.cost_of(self.model, self.req(write=1_000_000))
        five = us.cost_of(self.model, self.req(write=1_000_000, write_5m=1_000_000))
        self.assertAlmostEqual(five / one_h, 5.0 / 8.0)

    def test_other_model_scaled_by_prices(self):
        opus = us.cost_of(self.model, self.req(output=1_000_000))
        haiku = us.cost_of(self.model, self.req("claude-haiku-5-5", output=1_000_000))
        self.assertAlmostEqual(haiku / opus, 0.5 / 20.0)

    def test_empty_request_costs_nothing(self):
        self.assertEqual(us.cost_of(self.model, self.req()), 0.0)

    def test_unpriced_model_raises(self):
        with self.assertRaises(us.UnpricedModel) as cm:
            us.cost_of(self.model, self.req("claude-mystery-9", output=10))
        self.assertIn("claude-mystery-9", str(cm.exception))
        self.assertIsInstance(cm.exception, us.SplitError)

    def test_from_a_transcript_entry(self):
        got = compact_timing.request_of(fixture()[1])
        assert got is not None
        # 10 in, 2000 1-h writes, 50000 reads, 300 out on the reference model
        w = self.model["weights"]
        want = (10 * w["input"] + 2000 * w["cache_write"] + 50_000 * w["cache_read"] + 300 * w["output"]) / 1e6
        self.assertAlmostEqual(us.cost_of(self.model, got[1]), want)


def assistant(hms: str, model="claude-opus-5-5", out=100, read=0, write=0, w5=0, inp=0, **kw) -> dict:
    e = {"type": "assistant", "uuid": "a" + hms, "timestamp": f"2026-10-20T{hms}.000Z",
         "message": {"id": "m" + hms, "model": model,
                     "usage": {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read,
                               "cache_creation_input_tokens": write,
                               "cache_creation": {"ephemeral_5m_input_tokens": w5}}}}
    e.update(kw)
    return e


class EntryRequest(unittest.TestCase):
    model = compact_timing.builtin()

    def test_assistant_entry_gives_its_message_id_and_request(self):
        got = us.entry_request(assistant("10:00:05", out=1000, read=10_000, write=2000, w5=500, inp=3))
        assert got is not None
        key, r = got
        self.assertEqual(key, "m10:00:05")
        self.assertEqual(r.ts, datetime(2026, 10, 20, 10, 0, 5, tzinfo=UTC))
        self.assertEqual(us.tokens_of(r), {"input": 3, "write": 2000, "write_5m": 500, "read": 10_000, "output": 1000})

    def test_not_a_request_is_none(self):
        self.assertIsNone(us.entry_request(prompt(1, "10:00:00", "hi")))
        self.assertIsNone(us.entry_request(assistant("10:00:05", model="<synthetic>")))
        e = assistant("10:00:05")
        del e["message"]["usage"]
        self.assertIsNone(us.entry_request(e))
        self.assertIsNone(us.entry_request(assistant("10:00:05", model=None, out=0)))   # no tokens, no model: nothing to price

    def test_tokens_without_a_model_or_time_raise(self):
        with self.assertRaises(us.SplitError):
            us.entry_request(assistant("10:00:05", model=None, out=5))
        e = assistant("10:00:05")
        del e["timestamp"]
        with self.assertRaises(us.SplitError):
            us.entry_request(e)


def req(model="claude-opus-5-5", **kw) -> compact_timing.Request:
    return compact_timing.Request(ts=t("10:00:00"), model=model, **kw)


class Calls(unittest.TestCase):
    model = compact_timing.builtin()
    out = {"usage": {"input_tokens": 2, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 4000,
                     "output_tokens": 30, "cache_creation": {"ephemeral_5m_input_tokens": 40}},
           "modelUsage": {"claude-haiku-5-5": {"costUSD": 0.1}}}          # no counts of its own: the top-level usage

    def test_single_model_without_counts_takes_the_top_level_usage(self):
        rec = us.call_record("haiku", t("10:00:00"), self.out)
        self.assertEqual(rec, {"kind": "haiku", "at": t("10:00:00").isoformat(), "models": {
            "claude-haiku-5-5": {"input": 2, "write": 100, "write_5m": 40, "read": 4000, "output": 30}}})
        [r] = us.call_requests(rec)
        self.assertEqual((r.model, r.write_5m, r.output), ("claude-haiku-5-5", 40, 30))

    def test_two_models_are_costed_each_from_their_own_counts(self):
        out = {"modelUsage": {"claude-opus-5-5": {"inputTokens": 5, "outputTokens": 7, "cacheReadInputTokens": 900,
                                                  "cacheCreationInputTokens": 50, "cacheCreationEphemeral5mInputTokens": 10},
                              "claude-haiku-5-5": {"inputTokens": 1, "outputTokens": 2}}}
        rec = us.call_record("haiku", t("10:00:00"), out)
        self.assertEqual(rec["models"]["claude-opus-5-5"], {"input": 5, "write": 50, "write_5m": 10, "read": 900, "output": 7})
        self.assertEqual(rec["models"]["claude-haiku-5-5"], {"input": 1, "write": 0, "write_5m": 0, "read": 0, "output": 2})
        self.assertEqual([r.model for r in us.call_requests(rec)], ["claude-opus-5-5", "claude-haiku-5-5"])

    def test_no_usable_usage_is_unlogged(self):
        for out in ({}, {"usage": self.out["usage"]}, dict(self.out, modelUsage={}),
                    dict(self.out, modelUsage={"a": {}, "b": {}}), {"modelUsage": {"a": {"costUSD": 1}}}):
            rec = us.call_record("window_ping", t("10:00:00"), out)
            self.assertEqual(rec, {"kind": "window_ping", "at": t("10:00:00").isoformat(), "unlogged": True})


class Tally(unittest.TestCase):
    model = compact_timing.builtin()

    def own(self, sid: str) -> bool:
        return sid in (SID, "sub-of-afclaude")

    def pct(self, r: compact_timing.Request) -> float:
        return us.cost_of(self.model, r)

    def test_every_class_and_driver_lands_in_its_category(self):
        tl = us.SplitTally()
        a, b, c, d, e, f = (req(output=n) for n in (10, 20, 40, 80, 5, 160))
        tl.add(SID, "auto", "typed", a)            # AFClaude's session, AFClaude drove: run
        tl.add(SID, "owner", "typed", b)           # AFClaude's session, the owner drove: design
        tl.add(OTHER, "auto", "typed", c)          # the owner's session, AFClaude drove: continued
        tl.add(OTHER, "owner", "prefix", d)        # the owner's own: user_local
        tl.add(OTHER, "owner", "prefix", e)
        tl.add(SID, None, None, f)                 # driver unknown at that time
        tl.add_call(us.call_record("haiku", t("10:00:00"), Calls.out))
        tl.add_call({"kind": "window_ping", "at": "x", "unlogged": True})
        tl.add_call({"kind": "window_ping", "at": "y", "unlogged": True})
        sp = us.split_row(tl, self.own, self.model)
        [cr] = us.call_requests(us.call_record("haiku", t("10:00:00"), Calls.out))
        call = self.pct(cr)
        self.assertEqual(sp["v"], 1)
        self.assertTrue(sp["complete"])
        self.assertEqual(sp["problems"], [])
        self.assertEqual(sp["unpriced"], {})
        self.assertEqual(sp["session_pct"], {"run": round(self.pct(a) + call, 4), "continued": round(self.pct(c), 4),
                                             "design": round(self.pct(b), 4), "user_local": round(self.pct(d) + self.pct(e), 4)})
        self.assertEqual(sp["requests"], {"run": 1, "continued": 1, "design": 1, "user_local": 2})
        self.assertEqual(sp["unattributed"], {"session_pct": round(self.pct(f), 4), "requests": 1})
        self.assertEqual(sp["calls"], {"n": 1, "session_pct": round(call, 4), "unlogged": {"window_ping": 2}})
        self.assertEqual(sp["driver_source"], "mixed")
        self.assertEqual(sp["sources"], {"prefix": 2, "typed": 3})
        self.assertEqual(sp["cost_model"], us.cost_model_id(self.model))
        self.assertNotIn("other_devices", sp["session_pct"])      # the residual is S4's

    def test_a_preset_price_is_marked(self):
        """D-408: a newer version without its own price costs what the one before does, and the row says so."""
        tl = us.SplitTally()
        tl.add(SID, "auto", "typed", req("claude-opus-5-6", output=10))
        tl.add(SID, "auto", "typed", req("claude-opus-5-5", output=10))
        sp = us.split_row(tl, self.own, self.model)
        self.assertEqual((sp["complete"], sp["unpriced"], sp["preset_prices"]), (True, {}, {"claude-opus-5-6": "claude-opus-5-5"}))
        self.assertEqual(sp["session_pct"]["run"], round(2 * self.pct(req("claude-opus-5-5", output=10)), 4))

    def test_an_unpriced_model_keeps_its_raw_tokens_per_category_and_marks_the_split(self):
        tl = us.SplitTally()
        tl.add(SID, "auto", "typed", req(output=10))
        tl.add(SID, "auto", "typed", req("claude-mystery-9", input=1, write=2, write_5m=1, read=3, output=4))
        tl.add(OTHER, "owner", "typed", req("claude-mystery-9", output=6))
        tl.add(OTHER, None, None, req("claude-mystery-9", output=1))
        tl.add_call({"kind": "haiku", "at": t("10:00:00").isoformat(), "models": {"claude-mystery-9": {"output": 9}}})
        tl.fail("something else")
        sp = us.split_row(tl, self.own, self.model)
        self.assertFalse(sp["complete"])
        self.assertEqual(sp["problems"], ["something else"])
        self.assertEqual(sp["unpriced"], {"claude-mystery-9": {
            "run": {"input": 1, "write": 2, "write_5m": 1, "read": 3, "output": 13, "requests": 2},   # + the call
            "user_local": {"input": 0, "write": 0, "write_5m": 0, "read": 0, "output": 6, "requests": 1},
            "unattributed": {"input": 0, "write": 0, "write_5m": 0, "read": 0, "output": 1, "requests": 1}}})
        self.assertEqual(sp["requests"]["run"], 1)                 # only the priced request counts as one
        self.assertEqual(sp["session_pct"]["run"], round(self.pct(req(output=10)), 4))

    def test_sources_and_empty(self):
        self.assertEqual(us.split_row(us.SplitTally(), self.own, self.model)["driver_source"], "none")
        tl = us.SplitTally()
        tl.add(SID, "auto", "prefix", req(output=1))
        self.assertEqual(us.split_row(tl, self.own, self.model)["driver_source"], "prefix")

    def test_cost_model_id(self):
        self.assertEqual(us.cost_model_id(self.model), "builtin:" + self.model["fitted_at"])
        self.assertEqual(us.cost_model_id({"fitted_at": "2026-11-01T00:00:00+00:00", "source": "fit"}),
                         "2026-11-01T00:00:00+00:00")

    def test_window_sums(self):
        tl = us.SplitTally()
        tl.add(SID, "auto", "typed", req(output=1000))
        tl.add(OTHER, "owner", "typed", req(output=2000))
        tl.add_call({"kind": "token_refresh", "at": "x", "unlogged": True})
        a = us.split_row(tl, self.own, self.model)
        bad = us.split_row(tl, self.own, {**self.model, "fitted_at": "other"})
        bad["complete"] = False
        s = us.window_sums([a, None, a, bad])
        run = round(self.pct(req(output=1000)), 4)
        self.assertEqual(s["session_pct"]["run"], round(3 * run, 4))
        self.assertEqual(s["requests"], {"run": 3, "continued": 0, "design": 0, "user_local": 3})
        self.assertEqual((s["intervals"], s["with_split"], s["incomplete"]), (4, 3, 1))
        self.assertEqual(s["unlogged_calls"], {"token_refresh": 3})
        self.assertEqual(s["driver_sources"], ["typed"])
        self.assertEqual(len(s["cost_models"]), 2)
        self.assertEqual(us.window_sums([None])["with_split"], 0)
        with self.assertRaises(us.SplitError):
            us.window_sums([dict(a, v=2)])


class Hash(unittest.TestCase):
    def test_normalised(self):
        self.assertEqual(us.text_hash(" a \n b\t c "), us.text_hash("a b c"))
        self.assertNotEqual(us.text_hash("a b"), us.text_hash("a  c"))
        self.assertEqual(us.text_hash('\n\n<pasted_content id="1">\nhello  there\n</pasted_content id="1">\n'),
                         us.text_hash("hello there"))

    def test_chunked_paste_hashes_like_the_sent_text(self):
        """A long prompt arrives as two pasted chunks (close/open pair mid-text, even inside a word): the sender's hash."""
        sent = "[keep-alive] hand-off text with a id a965ae9e6e61cf84a and more words after it"
        seen = ('\n\n<pasted_content id="9">\n[keep-alive] hand-off text with a id a965ae\n</pasted_content id="9">\n\n\n'
                '<pasted_content id="9">\n9e6e61cf84a and more words after it\n</pasted_content id="9">\n')
        self.assertEqual(us.text_hash(seen), us.text_hash(sent))


if __name__ == "__main__":
    unittest.main()
