#!/usr/bin/env python3
"""Tests for the usage counting across a restore into other folders (24.12.: the first sample after the 5e move counted every
copied transcript again): the sampler's offsets go along (actions install.path_map, usage_sampler.rebase_offsets), and a row that
counted twice is counted again and corrected (usage_sampler.recount, actions usage.correct, tasks.py usage-recount). Real
bundles of test_export.py's fixture install, temp DBs and directories only; nothing is signalled."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import contextlib
import io
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import actions
import compact_timing
import export
import limit_ratio
import models
import pacing
import store
import tasks
import telemetry
import test_restore_claude as trc
import usage_report
import usage_sampler as us
from test_export import SID_A, put

UTC = timezone.utc


def line(mid, out, ts, model="claude-opus-5-5"):
    return json.dumps({"type": "assistant", "uuid": f"u-{mid}", "sessionId": SID_A, "timestamp": ts.isoformat(),
                       "message": {"id": mid, "model": model, "usage": {"input_tokens": 1, "output_tokens": out}}}) + "\n"


def prompt(uid, ts):
    return json.dumps({"type": "user", "uuid": uid, "cwd": "/srv/work/AFClaude", "timestamp": ts.isoformat(), "origin": {"kind": "human"},
                       "message": {"role": "user", "content": "hello"}}) + "\n"


def add(path, text):
    with open(path, "a") as fh:
        fh.write(text)


class AcrossARestore(trc.Restoring):
    """The old install counted up to its last sample; the bundle holds a little more; both go on afterwards."""

    def setUp(self):
        super().setUp()
        self.separate_dir()
        self.t = datetime.now(UTC) - timedelta(minutes=30)
        self.old = os.path.join(self.cdir, "projects", export.encode_cwd(self.root))
        self.main, self.sub = os.path.join(self.old, f"{SID_A}.jsonl"), os.path.join(self.old, SID_A, "subagents", "agent-1.jsonl")
        put(self.main, prompt("p1", self.t) + line("m1", 1000, self.t))
        put(self.sub, line("s1", 2000, self.t))
        st = {}
        self.assertEqual(self.scan(st, self.listed("old", self.old)), 3000)
        self.sql(lambda c: actions.state_save(c, "sampler", st, mode="replace", actor="runner:sampler", via="runner"))
        # after the last sample, before the bundle
        add(self.main, line("m2", 10, self.t))
        put(os.path.join(self.old, SID_A, "subagents", "agent-2.jsonl"), line("s2", 20, self.t))

    def listed(self, home, *dirs):
        """The projects dir the sampler lists: `dirs` side by side, as the bridge lists every config dir in use."""
        root = os.path.join(self.tmp, home, ".claude", "projects")
        os.makedirs(root, exist_ok=True)
        for d in dirs:
            if not os.path.lexists(os.path.join(root, os.path.basename(d))):
                os.symlink(d, os.path.join(root, os.path.basename(d)))
        return root

    def scan(self, st, root):
        with mock.patch.object(us, "PROJECTS", root):
            agg = us.scan(st, False)
        return sum(tk["out"] for a in agg.values() for tk in a["tokens"].values())

    def moved(self):
        self.restore(self.make()["path"])
        st = self.nsql(lambda c: actions.state_unflatten("sampler", store.state_rows(c, "sampler")))
        new = os.path.join(self.ncdir, "projects", export.encode_cwd(self.new_root))
        add(os.path.join(new, f"{SID_A}.jsonl"), line("m3", 300, self.t))           # the session goes on in the new folder
        return st, new

    def test_beside_the_old_install_nothing_is_counted_twice(self):
        st, new = self.moved()
        root = self.listed("old", self.old, new)
        self.assertEqual(self.scan(st, root), 10 + 20 + 300)
        self.assertEqual(self.scan(st, root), 0)
        add(self.main, line("m4", 7, self.t))                                       # the old file goes on by itself
        self.assertEqual(self.scan(st, root), 7)
        rec = self.nsql(lambda c: actions.restore_record(c))
        self.assertEqual(rec["mapped"]["sampler_offsets"], 2)

    def test_on_another_host_with_another_home(self):
        st, new = self.moved()
        root = self.listed("elsewhere", new)
        self.assertEqual(self.scan(st, root), 10 + 20 + 300)
        self.assertFalse([p for p in st["offsets"] if not p.startswith(root)])
        self.assertEqual(self.scan(st, root), 0)

    def test_the_same_paths_go_on_from_the_state(self):
        st = self.sql(lambda c: actions.state_unflatten("sampler", store.state_rows(c, "sampler")))
        self.assertEqual(self.scan(st, self.listed("old", self.old)), 10 + 20)

    def test_a_copy_shorter_than_the_count_is_not_read_again(self):
        self.sql(lambda c: store.state_set(c, "sampler", json.dumps(["offsets", os.path.join(self.listed("old"), os.path.relpath(
            self.sub, os.path.dirname(self.old)))]), "999999", "runner:sampler", "runner") and c.commit())
        st, new = self.moved()
        off = st["offsets"][os.path.join(self.listed("old"), os.path.basename(new), SID_A, "subagents", "agent-1.jsonl")]
        self.assertEqual(off, os.path.getsize(self.sub))

    def test_the_cost_fit_reads_a_copied_request_once(self):
        _st, new = self.moved()
        got = compact_timing.all_requests(self.listed("old", self.old, new), self.t - timedelta(hours=1))
        self.assertEqual(sorted(r.output for r in got), [10, 20, 300, 1000, 2000])


class Recount(unittest.TestCase):
    """A stored row that counted two copies of the history: counted again, corrected once, honoured by every reader."""

    def setUp(self):
        testenv.fresh_db(self)
        testenv.set_setting("claude_config_mode", "shared")          # this process reads every transcript there is
        d = self.enterContext(testenv.tempfile.TemporaryDirectory())
        self.projects = os.path.join(d, "projects")
        p = mock.patch.object(us, "PROJECTS", self.projects)
        p.start()
        self.addCleanup(p.stop)
        end = (datetime.now(UTC) - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        self.end, self.t0 = end, end - timedelta(hours=2)
        self.t1 = self.t0 + timedelta(minutes=15)
        old, cur = self.t0 - timedelta(days=3), self.t0 + timedelta(minutes=5)
        text = prompt("p0", old) + line("m0", 50_000, old, "claude-opus-5-1") + prompt("p1", cur) + line("m1", 100, cur)
        for proj in ("-old-AFClaude", "-new-AFClaude"):
            put(os.path.join(self.projects, proj, f"{SID_A}.jsonl"), text)
        put(os.path.join(self.projects, "-new-AFClaude", SID_A, "subagents", "agent-1.jsonl"), line("s1", 200, cur))
        put(os.path.join(self.projects, "-new-AFClaude", f"{SID_A[:-1]}b.jsonl"), line("x1", 9, self.t1 + timedelta(minutes=1)))
        self.split = {"v": 1, "cost_model": "c", "complete": True, "problems": [], "unpriced": {}, "sources": {},
                      "session_pct": {"run": 900.5, "continued": 0.0, "design": 0.0, "user_local": 0.0},
                      "requests": {"run": 999, "continued": 0, "design": 0, "user_local": 0},
                      "unattributed": {"session_pct": 0.0, "requests": 0}, "calls": {"n": 1, "session_pct": 0.5, "unlogged": {}}}
        big = {"own": {"human_prompts": 159, "assistant_turns": 2, "tokens": {"claude-opus-5-1": {"out": 9_000_000}}}, "other": {}}
        for i in range(8):
            at = self.t0 + timedelta(minutes=15 * i)
            act = big if i == 1 else {"own": {}, "other": {}}
            row = {"at": at.isoformat(), "since": (at - timedelta(minutes=15)).isoformat(), "activity": act,
                   "split": self.split if i == 1 else None, **us.token_totals(act),
                   "usage": {"fetched_at": at.isoformat(), "session": {"percent": 10.0 + i, "resets_at": end.isoformat()},
                             "weekly": {"percent": 1.0, "resets_at": (end + timedelta(days=5)).isoformat()}}}
            telemetry.record("usage.sample", json.dumps(row), actor="runner:sampler")
            telemetry.record("usage.series", json.dumps(us.series_line(row)), actor="runner:sampler")
        limit_ratio.append_new_windows(self.samples(), telemetry.live_path("usage.session_window"), now=datetime.now(UTC))
        self.assertEqual(self.window()["own_w_tokens"], 9_000_000)       # limit_ratio weighs by token kind, not by model

    def samples(self):
        return telemetry.read_records("usage.sample")

    def window(self):
        (w,) = telemetry.read_records("usage.session_window")
        return w

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tasks.main(["usage-recount", *argv])
        return code, out.getvalue()

    def raw(self):
        conn = store.connect()
        try:
            return [tuple(r) for t in ("usage_samples", "usage_weekly_series", "usage_session_windows")
                    for r in conn.execute(f"SELECT * FROM {t} ORDER BY id")]
        finally:
            conn.close()

    def test_dry_run_then_apply(self):
        before, sig = self.raw(), telemetry.signature(telemetry.live_path("usage.sample"))
        code, out = self.cli(self.t1.isoformat()[:16])
        self.assertFalse(code)
        self.assertIn("own_w_tokens: 27000000.0 -> 900.0", out)
        self.assertIn("dry run", out)
        self.assertEqual(self.samples()[1]["own_w_tokens"], 27_000_000)
        code, out = self.cli(self.t1.isoformat()[:16], "--apply")
        self.assertFalse(code)
        self.assertIn("corrected 3 rows", out)
        self.assertEqual(self.raw(), before)                                        # the stored rows stay as they were
        self.assertNotEqual(telemetry.signature(telemetry.live_path("usage.sample")), sig)

        row = self.samples()[1]
        own = row["activity"]["own"]
        self.assertEqual((own["human_prompts"], own["assistant_turns"], own["subagent_turns"]), (1, 1, 1))
        self.assertEqual(row["corrected"]["was"]["own_w_tokens"], 27_000_000)
        self.assertEqual(row["usage"]["session"]["percent"], 11.0)
        self.assertEqual(sum(row["split"]["requests"].values()), 2)
        self.assertEqual(row["split"]["calls"], self.split["calls"])
        # every reader: the tail read, pacing, the cost fit's samples, the models seen, the series, the windows
        self.assertEqual(pacing.own_other_tokens(pacing.tail_rows(telemetry.live_path("usage.sample"))[1]), (900.0, 0.0))
        tail = [json.loads(x) for x in telemetry.db_lines(telemetry.live_path("usage.sample"), max_bytes=10**6)]
        self.assertEqual(tail[1]["own_w_tokens"], 900.0)
        self.assertEqual(compact_timing.read_samples(self.t0)[1]["own_w_tokens"], 900.0)
        conn = store.connect()
        try:
            self.assertEqual(models.seen(conn, self.t0), {"claude-opus-5-5"})
            audit = conn.execute("SELECT after FROM audit_log WHERE action='usage.correct'").fetchall()
        finally:
            conn.close()
        self.assertEqual(len(audit), 1)
        self.assertEqual(telemetry.read_records("usage.series")[1]["human_prompts"], 1)
        w = self.window()
        self.assertEqual((w["own_w_tokens"], sum(w["split"]["requests"].values()), w["d_session"]), (300.0, 2, 7.0))

        with self.assertRaises(ValueError):
            us.recount(self.t1.isoformat()[:16])                                    # once

    def test_refusals(self):
        rows = us.recount(self.t1.isoformat())
        conn = store.connect()
        self.addCleanup(conn.close)

        def go(rows, actor="cli", via="cli"):
            return actions.perform(conn, "usage.correct", {"rows": rows, "reason": "r"}, actor=actor, via=via)
        with self.assertRaises(ValueError):
            go([dict(rows[0], new={"usage": {}})])                                  # the meters are never corrected
        with self.assertRaises(store.NotFound):
            go([dict(rows[0], old=json.dumps({"at": self.t1.isoformat()}))])
        go(rows[:1])
        with self.assertRaises(actions.Conflict):
            go(rows[:1])
        with self.assertRaises(ValueError):
            us.recount("2020-01-01")

    def test_a_host_process_is_sent_to_the_container(self):
        testenv.set_setting("claude_config_mode", "separate")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _out = self.cli(self.t1.isoformat())
        self.assertTrue(code)
        self.assertIn("afclaude tasks usage-recount", err.getvalue())


class ReportSince(unittest.TestCase):
    def test_only_the_transcripts_written_to_since_then_are_read(self):
        """--last on a long /clear chain mirrored hundreds of untouched worker transcripts (over 6 minutes)."""
        d = self.enterContext(testenv.tempfile.TemporaryDirectory())
        now = datetime.now(UTC)
        for n, hours in (("1", 5), ("2", 0)):
            p = os.path.join(d, "-p", SID_A, "subagents", f"agent-{n}.jsonl")
            put(p, line(f"m{n}", 5, now - timedelta(hours=hours)))
            os.utime(p, ((now - timedelta(hours=hours)).timestamp(),) * 2)
        with mock.patch.object(usage_report.ka, "PROJECTS_DIR", d):
            self.assertEqual(sorted(usage_report.subagent_files(SID_A)), ["1", "2"])
            self.assertEqual(sorted(usage_report.subagent_files(SID_A, now - timedelta(hours=1))), ["2"])


if __name__ == "__main__":
    unittest.main()
