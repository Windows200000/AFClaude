#!/usr/bin/env python3
"""The newest usable Claude model of each class (models.py; D-408, D-410). Offline: a temp DB, no `claude` call."""
import json
import os
import subprocess
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import compact_timing as ct  # noqa: E402
import host  # noqa: E402
import keepalive as ka  # noqa: E402
import manager_launch as ml  # noqa: E402
import models  # noqa: E402
import runner_jobs  # noqa: E402
import store  # noqa: E402

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
HAVE = "claude-opus-5-7"


def answer(model, **kw):
    return json.dumps(dict({"type": "result", "is_error": False, "result": "OK",
                            "modelUsage": {model: {"inputTokens": 2, "outputTokens": 4}}}, **kw))


class Ids(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(models.parse("claude-opus-5"), ("opus", (5, 0)))
        self.assertEqual(models.parse("claude-sonnet-5-10"), ("sonnet", (5, 10)))
        self.assertGreater(models.parse("claude-opus-5-10"), models.parse("claude-opus-5-9"))    # numbers, not text
        for other in ("opus", "claude-haiku-4-5-20251001", "claude-fable-5", "claude-opus-5-6[1m]", "claude-opus", None, 5,
                      "claude-opus-5-6\n"):
            self.assertIsNone(models.parse(other), other)

    def test_label(self):
        self.assertEqual([models.label(m) for m in ("claude-opus-5-6", "claude-opus-6")], ["Claude Opus 5.6", "Claude Opus 6"])

    def test_candidates_cover_the_next_versions(self):
        got = {m for n in range(4) for m in models.candidates("claude-opus-5-6", n)}
        self.assertEqual(got, {"claude-opus-5-7", "claude-opus-5-8", "claude-opus-6", "claude-opus-6-0", "claude-opus-6-1"})


class Prices(unittest.TestCase):
    def test_preset(self):
        self.assertEqual(ct.price_base("claude-opus-5-5"), "claude-opus-5-5")
        self.assertEqual(ct.price_base("claude-opus-5-6"), "claude-opus-5-5")
        self.assertEqual(ct.price_base("claude-sonnet-6"), "claude-sonnet-5-5")
        self.assertEqual(ct.price_base("claude-opus-5-1"), "claude-opus-5")
        for none in ("claude-opus-4-8", "claude-fable-5", "?"):
            self.assertIsNone(ct.price_base(none), none)
            self.assertRaises(ct.FitError, ct._price, none)
        self.assertEqual(ct.preset_prices(["claude-opus-5-6", "claude-opus-5-5", "x"]), {"claude-opus-5-6": "claude-opus-5-5"})

    def test_a_real_entry_wins(self):
        ct.PRICES["claude-opus-5-6"] = (9.0, 9.0, 9.0, 9.0, 9.0)
        self.addCleanup(ct.PRICES.pop, "claude-opus-5-6")
        self.assertEqual((ct.price_base("claude-opus-5-6"), ct._price("claude-opus-5-7")[0]), ("claude-opus-5-6", 9.0))

    def test_the_reference_of_the_fits_stays(self):
        self.assertEqual(ct.builtin()["reference_model"], "claude-opus-5-5")
        self.assertEqual(ct.per_token(ct.builtin(), "claude-opus-5-6"), ct.per_token(ct.builtin()))


class Base(unittest.TestCase):
    def setUp(self):
        testenv.fresh_db(self)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        self.asked = []

    def ask(self, exists=(), **other):
        def f(model, timeout):
            self.asked.append(model)
            return other.get("default") or ((models.ANSWERED if model in exists else models.NOT_FOUND), "")
        return f

    def check(self, at=NOW, exists=(), **kw):
        return models.check(self.conn, at, ask=self.ask(exists, **kw))

    def state(self):
        return models._state(self.conn)[0]

    def notices(self):
        return [tuple(r) for r in self.conn.execute("SELECT title, text FROM notices ORDER BY id")]


class Newest(Base):
    def test_seed_without_a_stored_one(self):
        self.assertEqual({f: models.newest(self.conn, f) for f in models.FAMILIES}, models.SEED)
        self.assertRaises(ValueError, models.newest, self.conn, "fable")

    def store_newest(self, family, model):
        actions.state_save(self.conn, "models", {"newest": {family: {"model": model}}}, mode="file",
                           actor=models.ACTOR, via="runner")

    def test_the_higher_of_seed_and_stored(self):
        self.store_newest("opus", "claude-opus-5-10")
        self.store_newest("sonnet", "claude-sonnet-5-5")          # an older stored one never lowers the seed
        self.assertEqual(models.newest(self.conn, "opus"), "claude-opus-5-10")
        self.assertEqual(models.newest(self.conn, "sonnet"), "claude-sonnet-5-6")
        self.assertEqual(ml.default_model(self.conn), "claude-opus-5-10")
        self.assertEqual(models.lift(self.conn, "claude-opus-5"), "claude-opus-5-10")
        self.assertEqual(models.lift(self.conn, "claude-opus-6"), "claude-opus-6")       # never down
        self.assertEqual(models.lift(self.conn, "claude-fable-5"), "claude-fable-5")

    def test_a_bad_stored_value_raises(self):
        for bad in ("opus", "claude-sonnet-6"):                    # no other class either
            self.store_newest("opus", bad)
            self.assertRaises(ValueError, models.newest, self.conn, "opus")


class Check(Base):
    def test_adopts_only_what_answered(self):
        line = self.check(exists=(HAVE,))
        self.assertIn(f"adopted {HAVE} (was claude-opus-5-6)", line)
        self.assertEqual({f: models.newest(self.conn, f) for f in models.FAMILIES}, dict(models.SEED, opus=HAVE))
        self.assertLessEqual(len(self.asked), 6)
        self.assertEqual({models.parse(m)[0] for m in self.asked}, set(models.FAMILIES))
        [(title, text)] = self.notices()
        self.assertEqual(title, "AFClaude now uses Claude Opus 5.7")
        self.assertIn("assumption carried over from Claude Opus 5.5;", text)
        self.assertEqual(actions.notice_unreadable(title, text), [])
        self.assertTrue(self.state()["newest"]["opus"]["noticed"])

    def test_major_jump(self):
        self.check(exists=("claude-sonnet-6", "claude-sonnet-5-7"))
        self.assertEqual(models.newest(self.conn, "sonnet"), "claude-sonnet-6")
        self.assertIn("an earlier generation that may well have cost something else", self.notices()[0][1])

    def test_not_found_changes_nothing_and_waits_a_day(self):
        self.assertIn("nothing new", self.check())
        n = len(self.asked)
        self.assertEqual(self.check(NOW + timedelta(hours=23)), "models: no check due")
        self.assertEqual((len(self.asked), self.notices(), self.state()["newest"]), (n, [], {}))
        self.check(NOW + timedelta(hours=24))
        self.assertGreater(len(self.asked), n)
        self.assertIn("claude-opus-6-0", self.asked)                # the next spelling's turn

    def test_unknown_is_asked_again_sooner(self):
        self.check(default=(models.UNKNOWN, "a usage limit"))
        self.assertEqual((self.state()["newest"], self.notices()), ({}, []))
        self.assertEqual(self.state()["check"]["next_at"], (NOW + models.RETRY_AFTER).isoformat())

    def test_blocked_kit_asks_once_and_takes_a_seen_model(self):
        self.sample_row({"other": {"tokens": {HAVE: {"in": 1, "out": 5}, "claude-opus-6": {"in": 1, "out": 0},
                                              "claude-fable-7": {"out": 9}}}, "own": {}})
        self.check(default=(models.BLOCKED, "kit"))
        self.assertEqual(len(self.asked), 1)
        self.assertEqual({f: models.newest(self.conn, f) for f in models.FAMILIES}, dict(models.SEED, opus=HAVE))

    def test_a_seen_model_that_is_not_found_is_not_adopted(self):
        self.sample_row({"other": {"tokens": {"claude-opus-9": {"out": 5}}}})
        self.check()
        self.assertIn("claude-opus-9", self.asked)
        self.assertEqual(models.newest(self.conn, "opus"), "claude-opus-5-6")

    def sample_row(self, activity):
        at = NOW - timedelta(hours=1)
        actions.append(self.conn, "usage.sample", json.dumps({"at": at.isoformat(), "activity": activity}),
                                 actor="runner:sampler", via="runner")

    def test_budget(self):
        t = iter(range(0, 10_000, 50))
        models.check(self.conn, NOW, ask=self.ask(), clock=lambda: next(t))
        self.assertLessEqual(len(self.asked), 2)

    def test_a_failed_notice_is_posted_by_the_next_run(self):
        real = actions.perform
        self.addCleanup(setattr, actions, "perform", real)
        actions.perform = lambda *a, **k: (_ for _ in ()).throw(store.DBUnavailable("x", "busy"))
        self.assertRaises(store.DBError, self.check, exists=(HAVE,))
        actions.perform = real
        self.assertEqual((models.newest(self.conn, "opus"), self.notices()), (HAVE, []))
        self.check(NOW + timedelta(days=1))
        self.assertEqual(len(self.notices()), 1)

    def test_tick_never_raises(self):
        old = models.check
        self.addCleanup(setattr, models, "check", old)
        models.check = lambda conn: 1 / 0
        self.assertIn("the check failed", models.tick())


class Probe(Base):
    def run_with(self, result):
        old = host.run_on_host
        self.addCleanup(setattr, host, "run_on_host", old)
        self.argv = []

        def f(argv, **k):
            self.argv.append((argv, k))
            if isinstance(result, Exception):
                raise result
            return types.SimpleNamespace(returncode=result[0], stdout=result[1], stderr="")
        host.run_on_host = f
        return models.probe(HAVE, 30)

    def test_answered(self):
        self.assertEqual(self.run_with((0, answer(HAVE))), (models.ANSWERED, ""))
        argv = self.argv[0][0]
        self.assertEqual((argv[argv.index("--model") + 1], "--tools=" in argv, self.argv[0][1]["timeout"]), (HAVE, True, 30))
        self.assertEqual([p["kind"] for p in ka._load_usage_state()["pokes"]], ["model_check"])   # counted in the split

    def test_other_answers(self):
        missing = answer(HAVE, is_error=True, api_error_status=404, modelUsage={}, result="There's an issue with the model")
        limit = answer(HAVE, is_error=True, api_error_status=429, modelUsage={}, result="You've hit your limit")
        for result, want in (((1, missing), models.NOT_FOUND), ((1, limit), models.UNKNOWN), ((1, ""), models.UNKNOWN),
                             ((0, answer("claude-opus-5-6")), models.NOT_FOUND),      # another model answered
                             (subprocess.TimeoutExpired("claude", 30), models.UNKNOWN), (OSError("ssh"), models.UNKNOWN),
                             (host.HostKitError("not whitelisted"), models.BLOCKED)):
            self.assertEqual(self.run_with(result)[0], want, result)


class Job(unittest.TestCase):
    def test_the_host_check_job_runs_it(self):
        self.assertIn("models.CHECK_BUDGET", runner_jobs.tick_inner("host_check"))


if __name__ == "__main__":
    unittest.main()
