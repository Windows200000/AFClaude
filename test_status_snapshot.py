#!/usr/bin/env python3
"""Offline tests for the status snapshot (phase 3a S9(b)): the status_snapshot table and
actions.snapshot_put (a runner write, no audit row, replaced not appended, the size cap, a DB error
is raised), status_snapshot.build / run (sections, an error row instead of a stale value) and the
runner job that runs it once a minute, also while paused (the cadence tests are in test_runner)."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import compact_timing as ct  # noqa: E402
import keepalive as ka  # noqa: E402
import runner  # noqa: E402
import runner_jobs  # noqa: E402
import status_snapshot  # noqa: E402
import store  # noqa: E402
from dashboard import snapshot_models  # noqa: E402
from test_compact_timing import prompt, req, write  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)
W = dict(actor="runner:status_snapshot", via="runner", builder=1)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-snap-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.conn = store.connect(os.path.join(self.tmp, "t.db"), create=True)
        self.addCleanup(self.conn.close)


class Links(Base):
    """store_links: the claude.ai link of a driven session, from the session registry (S8b)."""
    SID, OTHER = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    ID, NEW = "session_madeUp0000000001", "session_madeUp0000000002"

    def setUp(self):
        super().setUp()
        self.files = []
        for name, value in (("registry_files", lambda: self.files), ("pid_alive", lambda pid: pid < 100),
                            ("proc_starttime", lambda pid: "7")):
            patched = mock.patch.object(ka, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        for sid, tmux in ((self.SID, "afc-one"), (self.OTHER, "afc-two")):        # two in the same folder
            self.do("driven.set", session_id=sid, kind="review", tmux=tmux)

    def do(self, name, **params):
        return actions.perform(self.conn, name, params, actor=W["actor"], via=W["via"])

    def holder(self, pid, sid, bridge, start="7"):
        path = os.path.join(self.tmp, f"{pid}.json")
        with open(path, "w") as fh:
            json.dump({"pid": pid, "sessionId": sid, "procStart": start, "cwd": "/made-up",
                       **({} if bridge is None else {"bridgeSessionId": bridge})}, fh)
        if path not in self.files:
            self.files.append(path)

    def links(self):
        status_snapshot.store_links(self.conn)
        return {r["tmux"]: r["rc_url"] for r in store.driven_sessions(self.conn)}

    def audits(self):
        return [a for a in store.audit_log(self.conn) if a["action"] == "driven.link"]

    def test_the_link_is_stored_once_and_follows_a_new_id(self):
        self.holder(1, self.SID, self.ID)
        self.holder(2, self.OTHER, None)
        self.assertEqual(self.links(), {"afc-one": "https://claude.ai/code/" + self.ID, "afc-two": None})
        self.links()
        self.assertEqual(len(self.audits()), 1)
        self.holder(1, self.SID, self.NEW)
        self.assertEqual(self.links()["afc-one"], "https://claude.ai/code/" + self.NEW)
        self.holder(1, self.SID, None)                                  # the connection ended: the last link stays
        self.assertEqual(self.links()["afc-one"], "https://claude.ai/code/" + self.NEW)
        self.assertEqual(len(self.audits()), 2)
        self.assertNotIn("madeUp", json.dumps(self.audits(), default=str))

    def test_a_stale_file_two_holders_and_odd_ids_store_nothing(self):
        self.holder(1, self.SID, self.ID, start="6")                    # a reused pid
        self.holder(100, self.SID, self.ID)                             # dead
        self.assertIsNone(self.links()["afc-one"])
        self.holder(2, self.SID, self.ID)
        self.holder(3, self.SID, self.NEW)                              # they disagree
        self.assertIsNone(self.links()["afc-one"])
        self.files.clear()
        for bad in ("session_x", "session_madeUp0001/../x", "https://elsewhere.invalid/", self.ID + "\n"):
            self.holder(1, self.SID, bad)
            with mock.patch("sys.stderr"):
                self.assertIsNone(self.links()["afc-one"], bad)
        self.assertEqual(self.audits(), [])

    def test_the_writer_refuses_what_is_not_ours(self):
        with self.assertRaises(ValueError):
            self.do("driven.link", session_id="33333333-3333-4333-8333-333333333333", bridge_id=self.ID)
        with self.assertRaises(ValueError):
            self.do("driven.link", session_id=self.SID, bridge_id="session_x")
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "driven.link", {"session_id": self.SID, "bridge_id": self.ID},
                            actor="agent:x", via="mcp")

    def test_the_run_stores_them(self):
        self.holder(1, self.SID, self.ID)
        status_snapshot.run(self.conn, builder=lambda c, n: {"usage": {"payload": {}}})
        self.assertEqual(store.get_driven_session(self.conn, self.SID)["rc_url"], "https://claude.ai/code/" + self.ID)


class Table(Base):
    def test_rows_are_replaced_not_appended(self):
        actions.snapshot_put(self.conn, {"usage": {"payload": {"a": 1}}, "runner": {"payload": {"b": 2}}},
                             computed_at="2026-10-29T12:00:00.000Z", **W)
        actions.snapshot_put(self.conn, {"usage": {"payload": {"a": 3}}}, computed_at="2026-10-29T12:01:00.000Z", **W)
        rows = store.snapshot_rows(self.conn)
        self.assertEqual(sorted(rows), ["runner", "usage"])                          # still one row per section
        self.assertEqual(json.loads(rows["usage"]["payload"]), {"a": 3})
        self.assertEqual((rows["usage"]["computed_at"], rows["usage"]["version"]), ("2026-10-29T12:01:00.000Z", 1))
        self.assertEqual((rows["runner"]["state"], rows["runner"]["version"]), ("ok", 0))

    def test_an_error_section_replaces_the_old_value(self):
        actions.snapshot_put(self.conn, {"usage": {"payload": {"a": 1}}}, **W)
        actions.snapshot_put(self.conn, {"usage": {"error": "boom"}}, **W)
        r = store.snapshot_rows(self.conn)["usage"]
        self.assertEqual((r["state"], r["payload"], r["error"]), ("error", None, "boom"))   # no stale value kept

    def test_no_audit_row(self):
        """D-154 / D-256: a runner write with actor and via on the call, no audit_log row of its own."""
        before = len(store.audit_log(self.conn))
        actions.snapshot_put(self.conn, {"usage": {"payload": {"a": 1}}}, **W)
        self.assertEqual(len(store.audit_log(self.conn)), before)

    def test_only_runner_actors_and_valid_input(self):
        for bad in ({"actor": "mcp", "via": "mcp", "builder": 1}, {"actor": "cli", "via": "cli", "builder": 1}):
            with self.assertRaises(PermissionError):
                actions.snapshot_put(self.conn, {"usage": {"payload": {}}}, **bad)
        for secs in ({"Bad": {"payload": {}}}, {"x": {"payload": []}}, {"x": {"payload": {}, "error": "e"}},
                     {"x": {}}):
            with self.assertRaises(ValueError):
                actions.snapshot_put(self.conn, secs, **W)
        with self.assertRaises(ValueError):
            actions.snapshot_put(self.conn, {"x": {"payload": {}}}, **dict(W, builder=0))
        self.assertEqual(store.snapshot_rows(self.conn), {})                         # nothing half written

    def test_size_cap_and_one_transaction(self):
        big = {"x": "y" * actions.SNAPSHOT_MAX}
        with self.assertRaises(ValueError):
            actions.snapshot_put(self.conn, {"usage": {"payload": {"a": 1}}, "next_run": {"payload": big}}, **W)
        self.assertEqual(store.snapshot_rows(self.conn), {})                         # the good section was not written

    def test_the_state_check_and_the_account_default(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO status_snapshot(section, computed_at, state, builder) "
                              "VALUES ('x', 'now', 'maybe', 1)")
        actions.snapshot_put(self.conn, {"usage": {"payload": {}}}, **W)
        self.assertEqual(store.snapshot_rows(self.conn)["usage"]["account_id"], "default")

    def test_a_db_error_is_raised_and_reported(self):
        """D-234/D-235: no swallowed write failure: the §7.8 DB error path (runner=True), then the error."""
        err = store.DBUnavailable("database locked", "locked")
        with mock.patch.object(store, "put_snapshot", side_effect=sqlite3.OperationalError("disk I/O error")), \
                mock.patch.object(store, "retrying", side_effect=err), \
                mock.patch.object(store, "report_db_error") as rep:
            with self.assertRaises(store.DBError):
                actions.snapshot_put(self.conn, {"usage": {"payload": {}}}, **W)
        self.assertEqual(rep.call_args.kwargs["runner"], True)
        self.assertEqual(rep.call_args.kwargs["action"], "snapshot.put")


USAGE = {"fetched_at": NOW - timedelta(minutes=2),
         "session": {"percent": 10.0, "resets_at": NOW + timedelta(hours=3)},
         "weekly": {"percent": 40.0, "resets_at": NOW + timedelta(days=3)}}
DECISION = {"go": True, "reason": "ok", "headroom": 20.0, "text": "budget", "postpone": False, "mode": "night"}


class Build(Base):
    def build(self, usage=USAGE, **blocks):
        import export_quickview as qv
        patches = [mock.patch.object(ka, "read_usage_cache", return_value=usage),
                   mock.patch.object(ka, "budget_eval", return_value=DECISION),
                   mock.patch.object(qv, "next_run_block", blocks.get("next_run", lambda u, n, d=None: {"kind": "x"})),
                   mock.patch.object(qv, "threshold_block", blocks.get("threshold", lambda n, d=None: {"ratio": 1})),
                   mock.patch.object(qv, "automation_block", lambda: {"paused": False})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return status_snapshot.build(self.conn, NOW)

    def test_the_sections(self):
        actions.run_begin(self.conn, boot_id="a" * 32, job="sampler", key=None, timeout_s=60, actor="runner:sampler",
                          via="runner")
        actions.run_begin(self.conn, boot_id="a" * 32, job="status_snapshot", key=None, timeout_s=60,
                          actor="runner:status_snapshot", via="runner")
        s = self.build()
        self.assertEqual(sorted(s), sorted(status_snapshot.SECTIONS))
        u = s["usage"]["payload"]
        self.assertEqual((u["weekly"]["percent"], u["session"]["percent"], u["age_minutes"]), (40.0, 10.0, 2.0))
        self.assertEqual((u["budget"]["mode"], u["budget"]["go"]), ("night", True))
        self.assertEqual(s["next_run"], {"payload": {"kind": "x"}})
        run = s["runner"]["payload"]
        self.assertEqual(run["automation"], {"paused": False})
        self.assertEqual([r["job"] for r in run["running"]], ["sampler"])           # not its own running row

    def test_no_usage_cache_is_an_error_row_not_a_value(self):
        s = self.build(usage=None)
        self.assertIn("no usage cache", s["usage"]["error"])
        self.assertIn("payload", s["next_run"])               # the others are still built (as the quickview does)

    def test_a_failing_section_is_its_error_row(self):
        def boom(u, n, d=None):
            raise RuntimeError("model broke")
        s = self.build(next_run=boom, threshold=lambda n, d=None: {"error": "ValueError: bad"})
        self.assertEqual(s["next_run"], {"error": "RuntimeError: model broke"})
        self.assertEqual(s["threshold"], {"error": "ValueError: bad"})
        self.assertIn("payload", s["usage"])

    def test_an_oversized_section_is_an_error_row(self):
        s = self.build(next_run=lambda u, n, d=None: {"x": "y" * actions.SNAPSHOT_MAX})
        self.assertIn("over the", s["next_run"]["error"])

    def test_run_writes_the_rows_and_says_which_failed(self):
        note = status_snapshot.run(self.conn, NOW, builder=lambda c, n: {"usage": {"payload": {"a": 1}},
                                                                         "runner": {"error": "x"}})
        self.assertEqual(note, "status snapshot: 2 section(s), error in runner")
        rows = store.snapshot_rows(self.conn)
        self.assertEqual((rows["usage"]["state"], rows["runner"]["state"]), ("ok", "error"))
        self.assertEqual(rows["usage"]["computed_at"], "2026-10-29T12:00:00.000Z")

    def test_run_raises_on_a_write_failure(self):
        with mock.patch.object(actions, "snapshot_put", side_effect=store.DBUnavailable("locked", "locked")):
            with self.assertRaises(store.DBError):
                status_snapshot.run(self.conn, NOW, builder=lambda c, n: {"usage": {"payload": {}}})


class Sections(Base):
    """Phase 6c S2: each section with data, with none, and failing; the cadences and the models that read them."""

    def setUp(self):
        super().setUp()
        import export_quickview as qv
        import host
        import stage_eta
        self.qv, self.host, self.stage_eta = qv, host, stage_eta
        for obj, name, value in ((ka, "read_usage_cache", lambda *a: USAGE), (ka, "budget_eval", lambda *a, **k: DECISION),
                                 (qv, "next_run_block", lambda u, n, d=None: {"kind": "x", "at": None, "expected": None}),
                                 (qv, "threshold_block", lambda n, d=None: {}), (qv, "automation_block", lambda: {}),
                                 (qv, "self_session", lambda: (None, None)), (qv, "limits_block", lambda: None),
                                 (qv, "fill_block", lambda: {"n": 0}), (qv, "fillup_block", lambda n: {"planned": False}),
                                 (qv, "next_review_block", lambda: {"at": None, "which": None, "label": None}),
                                 (host, "in_container", lambda: False)):
            self.patch(obj, name, value)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def boom(self, *a, **k):
        raise RuntimeError("broke")

    def build(self):
        return status_snapshot.build(self.conn, NOW)

    def payload(self, name):
        s = self.build()[name]
        self.assertNotIn("error", s)
        return s["payload"]

    def error(self, name):
        s = self.build()
        self.assertIn("error", s[name])
        self.assertIn("payload", s["runner"])            # the others are still built
        return s[name]["error"]

    def test_eta(self):
        self.assertEqual(self.payload("eta")["stages"], [])
        row = {"id": 3, "title": "t", "project": "p", "status": "pending", "sessions": 1.0, "source": "estimate",
               "cum_sessions": 1.0, "done_at": None, "eta_days": None, "eta": "?", "this_week": False}
        self.patch(self.stage_eta, "gather", lambda *a, **k: {"status": "ok", "stages": [row], "assumptions": {}})
        st = self.payload("eta")["stages"][0]
        self.assertEqual((st["id"], st["eta"]), (3, "?"))
        self.assertNotIn("title", st)
        self.patch(self.stage_eta, "gather", self.boom)
        self.assertEqual(self.error("eta"), "RuntimeError: broke")

    def test_fill(self):
        self.assertEqual(self.payload("fill"), {"fill": {"n": 0}, "fillup": {"planned": False}, "expected_start": None})
        self.patch(self.qv, "next_run_block", lambda u, n, d=None: {"expected": {"at": "2026-10-29T23:00:00Z"}})
        self.assertEqual(self.payload("fill")["expected_start"], {"at": "2026-10-29T23:00:00Z"})
        self.patch(self.qv, "fill_block", lambda: {"error": "no rows"})
        self.assertEqual(self.error("fill"), "no rows")
        self.patch(self.qv, "next_run_block", self.boom)
        self.assertIn("no next run", self.error("fill"))

    def test_context(self):
        self.assertEqual(self.payload("context"), {"live": None})       # no task-manager yet
        self.patch(self.qv, "self_session", lambda: ("s", None))
        self.patch(self.qv, "context_block", lambda n: {"live": {"context": 5}})
        self.assertEqual(self.payload("context"), {"live": {
            "context": 5, "fresh_clears": 0, "fresh_usual": None, "fresh_amber": None, "fresh_red": None}})
        self.patch(self.qv, "context_block", lambda n: {"error": "no transcript", "compactions": []})
        self.assertEqual(self.error("context"), "no transcript")

    def test_a_chat_that_cannot_be_found_is_an_error_not_no_chat(self):
        if store.get_project(self.conn, "AFClaude") is None:
            store.add_project(self.conn, "AFClaude")
        self.conn.execute("UPDATE projects SET manager_session='s' WHERE name=?", ("AFClaude",))
        self.conn.commit()
        self.patch(self.qv, "self_session", lambda: (None, "ValueError: broke"))
        self.assertEqual(self.error("context"), "ValueError: broke")

    def chats(self, **sessions):
        """Projects with a task-manager chat; each session's transcript is {id: entries}."""
        files = {}
        ids = {}
        for name, chain in sessions.items():
            pid = store.add_project(self.conn, name)["id"]
            ids[name] = pid
            for sid, entries in chain:
                files[sid] = os.path.join(self.tmp, sid + ".jsonl")
                write(files[sid], entries)
            self.conn.execute("UPDATE projects SET manager_session=? WHERE id=?", (chain[-1][0], pid))
        self.conn.commit()
        self.patch(store, "session_family", lambda conn, sid, *a: next(
            ([s for s, _ in chain] for chain in sessions.values() if sid in [s for s, _ in chain]), [sid]))
        self.patch(ka, "transcript_path", lambda sid, conn=None: files.get(sid))
        self.patch(ct, "context_sizes", lambda conn=None: {})
        self.patch(ct, "load", lambda conn=None: ct.BUILTIN)
        self.patch(ka, "_compaction_settings", lambda: {"compaction_threshold_tokens": None})
        return ids

    def test_each_project_with_a_chat_has_its_own_values(self):
        def cleared(written):
            return [prompt(NOW, "<command-name>/clear</command-name>", kind=None),
                    req(NOW + timedelta(seconds=5), 60_000, write=written)]
        ids = self.chats(
            long=[(f"l{n}", cleared(30_000)) for n in range(5)],
            new=[("n0", [req(NOW, 40_000, write=40_000)])],
            empty=[("e0", cleared(30_000)), ("e1", [prompt(NOW, "<command-name>/clear</command-name>", kind=None)])],
            broken=[("b0", cleared(30_000))])
        os.remove(os.path.join(self.tmp, "b0.jsonl"))
        store.add_project(self.conn, "without")
        self.conn.commit()
        found = {p["project_id"]: p for p in self.payload("contexts")["projects"]}
        self.assertEqual(sorted(found), sorted(ids.values()))       # no chat, no entry
        long, new, empty, broken = (found[ids[n]] for n in ("long", "new", "empty", "broken"))
        self.assertEqual((long["context"], long["fresh_clears"]), (60_400, 4))
        self.assertEqual((long["threshold"] - long["amber_tokens"], long["fresh_cost"]), (25_000, long["fresh_usual"]))
        # no clear yet: its own context and point, no cost and nothing usual
        self.assertEqual((new["context"], new["fresh_clears"], new.get("fresh_cost"), new["fresh_amber"]),
                         (40_400, 0, None, None))
        self.assertGreater(new["threshold"], 40_000)
        # cleared, nothing sent since: nothing of the model's or an older session's is shown as its own
        self.assertEqual([empty.get(k) for k in ("context", "threshold", "fresh_cost")], [None, None, None])
        self.assertEqual(sorted(broken), ["error", "project_id"])
        snapshot_models.Contexts.model_validate({"projects": list(found.values())})

    def test_review_limits_and_split(self):
        self.assertIsNone(self.payload("review")["which"])
        self.assertEqual((self.payload("limits"), self.payload("split")), ({"limits": None}, {"split": None}))
        self.patch(self.qv, "limits_block", lambda: {"own_pct_week": 12.0, "user_pct_week": 30.0, "share_status": "ok"})
        sp = self.payload("split")["split"]
        self.assertEqual((sp["afclaude_pct_week"], sp["owner_pct_week"], sp["status"]), (12.0, 30.0, "ok"))
        self.patch(self.qv, "limits_block", self.boom)
        self.assertEqual(self.error("limits"), "RuntimeError: broke")
        self.assertEqual(self.error("split"), "RuntimeError: broke")
        self.patch(self.qv, "next_review_block", self.boom)
        self.assertEqual(self.error("review"), "RuntimeError: broke")

    def test_usual(self):
        import telemetry
        rows = []
        self.patch(telemetry, "lines", lambda path, since=None: [json.dumps(r) for r in rows])
        self.patch(__import__("usage_model"), "fire_times", lambda *a: [])
        self.patch(__import__("usage_model"), "user_signal", lambda row, prev, fires: row["u"])
        self.assertEqual((self.payload("usual")["usual"], self.payload("usual")["days"]), (None, 0))
        def day(back, active_hours):
            d = NOW - timedelta(days=back)
            return [{"at": d.replace(hour=h).isoformat(), "u": h in active_hours} for h in (0, 8, 9, 20)]
        rows[:] = [r for back in range(20, 0, -1) for r in day(back, (8, 9))]
        self.assertIsNone(self.payload("usual")["usual"])                                   # under four weeks
        rows[:] = [r for back in range(35, 0, -1) for r in day(back, (8, 9, 20) if back <= 7 else (8, 9))]
        p = self.payload("usual")
        self.assertEqual(set(p["usual"]), set(status_snapshot.USUAL_DAYS))
        hours = p["usual"]["mon"]
        self.assertEqual(len(hours), 1)                               # 8 and 9 merge; 20 h only one week: not usual
        self.assertEqual(hours[0][1] - hours[0][0], 120)
        self.patch(telemetry, "lines", self.boom)
        self.assertEqual(self.error("usual"), "RuntimeError: broke")

    def test_runtime(self):
        self.assertEqual(self.payload("runtime"), {"sessions": []})
        rows = [{"session_id": "a", "kind": "task-manager", "project_id": 1, "tmux": "ka-a"},
                {"session_id": "b", "kind": "task-manager", "project_id": 2, "tmux": "ka-b"},
                {"session_id": "c", "kind": "task-manager", "project_id": 3, "tmux": None}]
        self.patch(store, "driven_sessions", lambda conn, include_ended=False: rows)
        self.patch(ka, "tmux_has", lambda name: name == "ka-a")
        self.patch(ka, "transcript_path", lambda sid, conn=None: None)
        self.patch(ka, "load_state", lambda: {})
        got = {s["session_id"]: s for s in self.payload("runtime")["sessions"]}
        self.assertEqual([got[k]["state"] for k in "abc"], ["waiting", "done", None])
        self.assertIn("no stored tmux name", got["c"]["error"])
        self.patch(ka, "session_idle", lambda path: False)
        self.assertEqual(self.payload("runtime")["sessions"][0]["state"], "working")
        self.patch(ka, "load_state", lambda: {"compactions": {"k": {"status": "running", "session": "a"}}})
        self.assertEqual(self.payload("runtime")["sessions"][0]["state"], "saving")
        self.patch(store, "driven_sessions", self.boom)
        self.assertEqual(self.error("runtime"), "RuntimeError: broke")

    def test_host(self):
        p = self.payload("host")
        self.assertEqual([d["place"] for d in p["disks"]], ["data", "claude", "projects"])
        self.assertGreater(p["database_bytes"], 0)
        self.assertIsNone(p["claude_version"])                              # no host check yet
        self.patch(store, "host_check_rows", lambda conn: [{"name": "claude_version",
                                                            "detail": "Claude Code 2.1.325 (tested up to 2.1.x)"}])
        self.assertEqual(self.payload("host")["claude_version"], "2.1.325")
        self.patch(self.host, "in_container", lambda: True)
        self.patch(self.host, "run_on_host", lambda argv, **k: mock.Mock(returncode=0, stdout=json.dumps(
            {k: {"free_bytes": 1, "total_bytes": 2} for k in ("claude_dir", "repo")})))
        self.assertEqual(self.payload("host")["disks"][2], {"place": "projects", "free_bytes": 1, "total_bytes": 2})
        self.patch(self.host, "run_on_host", lambda argv, **k: mock.Mock(returncode=1, stdout="", stderr="no"))
        self.assertIn("df on the host failed", self.error("host"))

    def test_a_slow_section_has_its_own_cadence(self):
        status_snapshot.run(self.conn, NOW)
        again = status_snapshot.build(self.conn, NOW + timedelta(minutes=1))
        self.assertNotIn("eta", again)
        self.assertNotIn("usual", again)
        self.assertIn("runtime", again)
        later = status_snapshot.build(self.conn, NOW + timedelta(minutes=10))
        self.assertIn("eta", later)
        self.assertIn("host", later)
        actions.snapshot_put(self.conn, {"eta": {"error": "x"}}, **W)
        self.assertIn("eta", status_snapshot.build(self.conn, NOW + timedelta(minutes=1)))     # a failure: at once

    def test_the_models_read_what_was_built(self):
        self.patch(self.qv, "threshold_block", lambda n, d=None: {"ratio": {"value": 0.1}, "full_session_cost": {"value": 1.0},
                                                                  "threshold": {"active": 90.0, "dynamic_default": 90.0,
                                                                                "override": None}})
        self.patch(self.qv, "automation_block", lambda: {"paused": False, "install": False})
        self.patch(self.qv, "next_run_block", lambda u, n, d=None: {"at": None, "kind": "k", "label": "l",
                                                                    "reason": "r", "expected": None})
        status_snapshot.run(self.conn, NOW)
        got = snapshot_models.read(self.conn, NOW)
        self.assertEqual({k: v.error for k, v in got.items() if v.error}, {})
        self.assertEqual(set(got), set(status_snapshot.SECTIONS))
        self.assertEqual(set(snapshot_models.MODELS), set(status_snapshot.SECTIONS))
        self.assertFalse(any(v.stale for v in got.values()))
        old = snapshot_models.read(self.conn, NOW + timedelta(minutes=10))
        self.assertEqual((old["runner"].stale, old["eta"].stale, old["host"].stale), (True, False, False))

    def test_a_payload_that_does_not_fit_is_that_sections_error(self):
        actions.snapshot_put(self.conn, {"review": {"payload": {"at": 5}}, "limits": {"payload": {"limits": None}},
                                         "host": {"error": "boom"}}, computed_at=store.iso_ms(NOW), **W)
        with self.assertLogs("afclaude.web", "ERROR") as logs:
            got = snapshot_models.read(self.conn, NOW)
        self.assertIn("does not fit", got["review"].error)
        self.assertIsNone(got["review"].data)
        self.assertIn("review", logs.output[0])
        self.assertIsNone(got["limits"].error)
        self.assertEqual((got["host"].error, got["host"].data), ("boom", None))


class Migration(Base):
    def test_an_old_database_gets_first_prompt_and_old_rows_stay_empty(self):
        path = os.path.join(self.tmp, "old.db")
        with mock.patch.dict(store.COLUMNS, {"sessions": []}):
            old = store.connect(path, create=True)
            old.execute("INSERT INTO sessions(session_id, title) VALUES ('old', 't')")
            old.commit()
            old.close()
        conn = store.connect(path)
        self.addCleanup(conn.close)
        self.assertIsNone(conn.execute("SELECT first_prompt FROM sessions WHERE session_id='old'").fetchone()[0])
        self.assertEqual(store.first_prompts(conn), {})


class Job(Base):
    def test_the_runner_job(self):
        j = runner.JOBS["status_snapshot"]
        self.assertEqual((j.every, j.paused, j.pause_on_failure), (runner.MIN, "runs", True))   # also while paused
        self.assertIn("status_snapshot", runner.RUNNER_OWNS)
        self.assertEqual(runner_jobs.FUNCTIONS["status_snapshot"][1], runner_jobs.status_snapshot_tick)
        self.assertTrue(runner_jobs.log_path("status_snapshot").endswith("status_snapshot.log"))
        self.assertIn(actions.RUNNER_TIMEOUT + "status_snapshot", actions.SETTINGS)

    def test_the_tick_runs_the_snapshot(self):
        with mock.patch.object(status_snapshot, "run", return_value="status snapshot: 4 section(s)") as run:
            self.assertEqual(runner_jobs.status_snapshot_tick(), "status snapshot: 4 section(s)")
        run.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
