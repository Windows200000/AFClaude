#!/usr/bin/env python3
"""The newest usable Claude model of each class (models.py; D-408, D-410). Offline: a temp DB, no `claude` call."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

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

    def test_candidates(self):
        always, rest = models.candidates("claude-opus-5-6")
        self.assertEqual(always, ["claude-opus-5-7", "claude-opus-6"])
        self.assertEqual(rest, [f"claude-opus-5-{i}" for i in range(8, 16)] + [f"claude-opus-6-{i}" for i in range(10)])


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

    def sample_row(self, activity):
        at = NOW - timedelta(hours=1)
        actions.append(self.conn, "usage.sample", json.dumps({"at": at.isoformat(), "activity": activity}),
                                 actor="runner:sampler", via="runner")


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
        self.assertLessEqual(len(self.asked), 3 * (2 + models.TURNS))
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
        self.assertIn("claude-opus-5-11", self.asked)               # the next ones' turn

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

    def test_budget(self):
        t = iter(range(0, 10_000, 50))
        models.check(self.conn, NOW, ask=self.ask(), clock=lambda: next(t))
        self.assertLessEqual(len(self.asked), 2)
        self.assertNotIn("haiku", self.state()["check"]["pos"])       # never asked: nothing skipped

    def test_every_jump_is_found_within_ten_daily_checks(self):
        """The review's cases: versions skip numbers."""
        for family, have, new in (("opus", "claude-opus-5", "claude-opus-5-5"), ("haiku", "claude-haiku-4-5", "claude-haiku-5-5"),
                                  ("opus", "claude-opus-5-6", "claude-opus-5-9"), ("opus", "claude-opus-5-6", "claude-opus-6-5"),
                                  ("sonnet", "claude-sonnet-5-6", "claude-sonnet-5-7"),
                                  ("sonnet", "claude-sonnet-5-6", "claude-sonnet-6")):
            with self.subTest(have=have, new=new), mock.patch.dict(models.SEED, {family: have}):
                self.conn.execute("DELETE FROM runner_state WHERE component='models'")
                self.conn.commit()
                for day in range(10):
                    self.check(NOW + timedelta(days=day), exists=(new,))
                    if models.newest(self.conn, family) == new:
                        break
                self.assertEqual(models.newest(self.conn, family), new)
                self.assertLess(day, 7)

    def test_an_outage_skips_no_candidate(self):
        self.check()
        pos = self.state()["check"]["pos"]
        self.check(NOW + timedelta(days=1), default=(models.UNKNOWN, "a usage limit"))
        self.assertEqual(self.state()["check"]["pos"], pos)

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
        with mock.patch.object(models, "check", side_effect=ZeroDivisionError):
            self.assertIn("the check failed", models.tick())
            trouble = self.state()["trouble"]
            models.tick()
        self.assertIn("ZeroDivisionError", trouble["why"])
        self.assertEqual(self.state()["trouble"]["since"], trouble["since"])

    def test_a_week_without_a_usable_answer_posts_one_notice(self):
        down = {"default": (models.UNKNOWN, "the login")}
        for day in range(7):
            self.check(NOW + timedelta(days=day), **down)
        self.assertEqual(self.notices(), [])
        for day in (7, 8, 20):
            self.check(NOW + timedelta(days=day), **down)
        [(title, text)] = self.notices()
        self.assertIn("Since 23.12.", text)
        self.assertEqual(actions.notice_unreadable(title, text), [])
        self.check(NOW + timedelta(days=21))
        self.assertIsNone(self.state()["trouble"])
        for day in (22, 29):                                          # a new stretch, a new notice
            self.check(NOW + timedelta(days=day), **down)
        self.assertEqual(len(self.notices()), 2)

    def test_a_refusing_kit_is_no_trouble(self):
        for day in range(0, 20, 2):
            self.check(NOW + timedelta(days=day), default=(models.BLOCKED, "kit"))
        self.assertEqual((self.notices(), self.state()["trouble"]), ([], None))


class Forget(Base):
    """`models.py forget`: the way back from an adopted version."""

    def forget(self, family="opus"):
        return actions.perform(self.conn, "models.forget", {"family": family}, actor="cli", via="cli")

    def test_back_to_the_seed_and_never_again(self):
        self.check(exists=(HAVE,))
        self.assertEqual(models.adopted(self.conn, HAVE), "opus")
        self.assertEqual(self.forget(), {"family": "opus", "forgotten": HAVE, "model": "claude-opus-5-6"})
        self.assertEqual(ml.default_model(self.conn), "claude-opus-5-6")
        self.assertEqual(models.lift(self.conn, HAVE), "claude-opus-5-6")     # a setting that names it runs too
        self.assertEqual([tuple(r) for r in self.conn.execute(
            "SELECT action, target_id, actor FROM audit_log WHERE action='models.forget'")], [("models.forget", "opus", "cli")])
        self.asked.clear()
        self.sample_row({"other": {"tokens": {HAVE: {"out": 5}}}})
        for day, answers in ((1, {"exists": (HAVE,)}), (2, {"default": (models.BLOCKED, "kit")})):
            self.check(NOW + timedelta(days=day), **answers)
            self.assertEqual(models.newest(self.conn, "opus"), "claude-opus-5-6")
        self.assertNotIn(HAVE, self.asked)
        self.check(NOW + timedelta(days=3), exists=("claude-opus-6",))        # a later one still is
        self.assertEqual(models.newest(self.conn, "opus"), "claude-opus-6")

    def test_back_to_the_adopted_one_before(self):
        self.check(exists=(HAVE,))
        self.check(NOW + timedelta(days=1), exists=("claude-opus-6",))
        self.assertEqual(self.forget()["model"], HAVE)
        self.assertEqual(self.forget()["model"], "claude-opus-5-6")
        self.assertEqual(sorted(self.state()["forgotten"]), [HAVE, "claude-opus-6"])
        for day in range(2, 10):
            self.check(NOW + timedelta(days=day), exists=("claude-opus-6-0", HAVE))      # the same version, spelled out
        self.assertEqual(models.newest(self.conn, "opus"), "claude-opus-5-6")

    def test_nothing_to_forget(self):
        for family in ("opus", "fable", None, 3):
            self.assertRaises(ValueError, self.forget, family)
        self.assertEqual(self.state()["forgotten"], {})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(models.main(["forget", "opus"]), 1)
        self.assertIn("nothing to forget", err.getvalue())

    def test_a_project_setting_that_names_it_starts_on_the_one_before(self):
        self.check(exists=(HAVE,))
        sid = "abcdef01-0000-4000-8000-000000000001"
        actions.perform(self.conn, "project.add", {"name": "P"}, actor="owner", via="cli")
        actions.perform(self.conn, "project.edit", {"project": "P", "manager_session": sid}, actor="owner", via="cli")
        actions.perform(self.conn, "project.manager_launch", {"project": "P", "model": HAVE}, actor="owner", via="cli")
        self.assertIn("models.py forget opus", ka.adopted_hint(sid))
        self.forget()
        self.assertEqual((ka.launch_for(sid)["model"], ka.adopted_hint(sid)), ("claude-opus-5-6", ""))


class Probe(Base):
    def setUp(self):
        super().setUp()
        d = tempfile.mkdtemp(prefix="afclaude-test-")
        self.addCleanup(shutil.rmtree, d, True)
        p = mock.patch.object(ka, "USAGE_STATE_FILE", os.path.join(d, "usage_refresh.json"))   # its pokes stay out of other modules
        p.start()
        self.addCleanup(p.stop)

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
                             ((0, answer(HAVE, modelUsage={HAVE: {"inputTokens": 0, "outputTokens": 0},
                                                           "claude-opus-5-6": {"inputTokens": 9, "outputTokens": 4}})), models.NOT_FOUND),
                             ((0, answer(HAVE, modelUsage={HAVE: None})), models.UNKNOWN),
                             ((0, answer(HAVE, modelUsage=None)), models.UNKNOWN),
                             (subprocess.TimeoutExpired("claude", 30), models.UNKNOWN), (OSError("ssh"), models.UNKNOWN),
                             (host.HostKitError("not whitelisted"), models.BLOCKED)):
            self.assertEqual(self.run_with(result)[0], want, result)


class Job(unittest.TestCase):
    def test_the_host_check_job_runs_it(self):
        self.assertIn("models.CHECK_BUDGET", runner_jobs.tick_inner("host_check"))


if __name__ == "__main__":
    unittest.main()
