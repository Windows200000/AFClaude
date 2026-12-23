#!/usr/bin/env python3
"""Offline tests for sprint mode S1 (docs/sprint_plan.md §6 S1; D-403, D-404, D-405): the sprints table and its
additive migration, the sprint.* actions (owner-only, audited, one open sprint), the settings, the request kinds
(CLI, MCP), the runner's row handlers, and sprint.py's pure parts (the stop switch at reset - 40 min, the status
line, the end decisions of both modes on synthetic readings and on the recorded one-off reset)."""
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402  (hermetic DB / data dir)
import actions  # noqa: E402
import limit_ratio  # noqa: E402
import run_now  # noqa: E402
import runner  # noqa: E402
import runner_jobs  # noqa: E402
import sprint  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402

UTC = timezone.utc
SID_A = "aaaaaaaa-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)
RESET = NOW + timedelta(hours=3)                     # the session reset
WEEK_RESET = NOW + timedelta(days=3)


class Base(unittest.TestCase):
    def setUp(self):
        testenv.fresh_db(self)
        self.addCleanup(testenv.unpause)
        ready = mock.patch.object(actions, "SPRINT_READY", True)      # on by default too (Guard)
        ready.start()
        self.addCleanup(ready.stop)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        self.dir = tempfile.mkdtemp(prefix="afclaude-sprint-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        for name in ("alpha", "gamma"):
            path = os.path.join(self.dir, name)
            os.makedirs(path)
            store.add_project(self.conn, name, f"the {name} project", path)
        store.update_project(self.conn, "alpha", manager_session=SID_A)
        self.conn.commit()

    def do(self, name, actor="owner", via="cli", autonomous=False, **params):
        return actions.perform(self.conn, name, params, actor=actor, via=via, autonomous=autonomous)

    def audit(self, action):
        return [r for r in self.conn.execute("SELECT * FROM audit_log WHERE action=? ORDER BY id", (action,))]


class Migration(Base):
    def test_a_database_without_the_table_gains_it_additively(self):
        """connect() adds `sprints` and action_requests.params to an older database; schema_version stays."""
        path = os.path.join(self.dir, "old.db")
        store.connect(path, create=True).close()
        raw = sqlite3.connect(path)
        raw.execute("DROP TABLE sprints")
        raw.execute("DROP TABLE action_requests")        # the table as it was before the params column
        raw.execute("CREATE TABLE action_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
                    "actor TEXT NOT NULL, kind TEXT NOT NULL, target TEXT, status TEXT NOT NULL DEFAULT 'open', "
                    "result TEXT, handled_at TEXT, run_id INTEGER, updated_at TEXT)")
        raw.commit()
        raw.close()
        before = sqlite3.connect(path).execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        c = store.connect(path)
        self.addCleanup(c.close)
        self.assertIn("params", [r[1] for r in c.execute("PRAGMA table_info(action_requests)")])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM sprints").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], before)
        self.assertEqual(int(before), store.SCHEMA_VERSION)
        self.assertNotIn("sprints", [t for v in store.MIGRATION_TABLES.values() for t in v])

    def test_the_table_refuses_a_second_open_row_and_bad_values(self):
        pid = int(store.get_project(self.conn, "alpha")["id"])
        store.add_sprint(self.conn, pid, "week_full", "owner")
        with self.assertRaises(sqlite3.IntegrityError):
            store.add_sprint(self.conn, pid, "extra_reset", "owner")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO sprints(project_id, mode, status, started_at, started_by) "
                              "VALUES (?, 'x', 'ended', 't', 'o')", (pid,))
        store.update_sprint(self.conn, 1, status="ended")        # closed rows don't count
        self.assertIsNone(store.open_sprint(self.conn))
        store.add_sprint(self.conn, pid, "week_full", "owner")

    def test_the_modes_agree_with_the_pure_module(self):
        self.assertEqual(store.SPRINT_MODES, sprint.MODES)
        self.assertEqual(store.SPRINT_OPEN, sprint.OPEN_STATES)
        self.assertEqual(tuple(m.replace("-", "_") for m in actions.SPRINT_END_MODES), sprint.MODES)

    def test_a_project_with_a_sprint_is_not_deleted(self):
        self.do("sprint.start", project="gamma")
        self.do("sprint.end", sprint_id=1, reason="x")
        with self.assertRaisesRegex(ValueError, "sprints"):
            self.do("project.delete", project="gamma", reason="mistake")


class Settings(Base):
    def test_the_settings_and_their_ranges(self):
        d = {k: actions.SETTINGS[k].default() for k in actions.SETTINGS if k.startswith("sprint_")}
        self.assertEqual(d, {"sprint_end_mode": "week-full", "sprint_session_stop_pct": 93.0,
                             "sprint_final_hour_pct": 99.0, "sprint_keepwarm_min": 45.0,
                             "sprint_resume_wait_min": 10.0})
        for k, bad in (("sprint_session_stop_pct", 84), ("sprint_session_stop_pct", 98), ("sprint_final_hour_pct", 94),
                       ("sprint_keepwarm_min", 19), ("sprint_keepwarm_min", 51), ("sprint_resume_wait_min", 1),
                       ("sprint_resume_wait_min", 31), ("sprint_end_mode", "both")):
            with self.assertRaises(ValueError, msg=(k, bad)):
                self.do("setting.set", key=k, value=bad)
        self.do("setting.set", key="sprint_end_mode", value="extra-reset")
        self.assertEqual(actions.get_setting(self.conn, "sprint_end_mode"), "extra-reset")
        self.assertTrue(all(actions.SETTINGS[k].section == "budget" for k in actions.SETTINGS
                            if k.startswith("sprint_")))


class Actions(Base):
    def test_start_update_end_are_audited_and_one_sprint_at_a_time(self):
        r = self.do("sprint.start", project="alpha", mode="extra-reset", session_id=SID_A, stop_pct=90,
                    weekly_reset_at="2026-12-25T08:00:00Z")
        self.assertEqual((r["status"], r["mode"], r["stop_pct"], r["session_id"], r["started_by"]),
                         ("open", "extra_reset", 90.0, SID_A, "owner"))
        with self.assertRaisesRegex(store.InvalidTransition, "one sprint at a time"):
            self.do("sprint.start", project="gamma")
        u = self.do("sprint.update", sprint_id=r["id"], status="waiting_extra_reset")
        self.assertEqual(u["status"], "waiting_extra_reset")
        u = self.do("sprint.update", sprint_id=r["id"], status="open", extra_reset_at="2026-12-23T10:00:00Z")
        self.assertEqual((u["status"], u["extra_reset_at"]), ("open", "2026-12-23T10:00:00Z"))
        with self.assertRaisesRegex(ValueError, "nothing to change"):
            self.do("sprint.update", sprint_id=r["id"])
        with self.assertRaises(ValueError):
            self.do("sprint.update", sprint_id=r["id"], status="ended")      # ending is sprint.end
        e = self.do("sprint.end", sprint_id=r["id"], reason="week full after the extra reset")
        self.assertEqual((e["status"], e["end_reason"]), ("ended", "week full after the extra reset"))
        self.assertIsNotNone(e["ended_at"])
        with self.assertRaisesRegex(store.InvalidTransition, "already ended"):
            self.do("sprint.end", sprint_id=r["id"], reason="again")
        with self.assertRaisesRegex(store.InvalidTransition, "can't change"):
            self.do("sprint.update", sprint_id=r["id"], status="open")
        self.assertEqual([a["action"] for a in self.conn.execute("SELECT action FROM audit_log WHERE action LIKE "
                                                                 "'sprint.%' ORDER BY id")],
                         ["sprint.start", "sprint.update", "sprint.update", "sprint.end"])
        f = self.do("sprint.start", project="alpha")                 # after the end a new one opens (default mode)
        self.assertEqual(f["mode"], "week_full")
        self.assertEqual(self.do("sprint.end", sprint_id=f["id"], reason="no reply", failed=True)["status"], "failed")

    def test_bad_values_are_refused(self):
        for bad in ({"project": "nope"}, {"project": "alpha", "mode": "weekly"},
                    {"project": "alpha", "stop_pct": 99}, {"project": "alpha", "stop_pct": True}):
            with self.assertRaises((ValueError, LookupError), msg=bad):
                self.do("sprint.start", **bad)
        self.assertIsNone(store.open_sprint(self.conn))

    def test_an_autonomous_caller_is_refused_and_the_rows_are_the_runners(self):
        for who in (dict(actor="agent:" + SID_A, autonomous=True), dict(actor="agent:unknown", autonomous=True)):   # noqa
            for name, params in (("sprint.start", {"project": "alpha"}),
                                 ("request.add", {"kind": "sprint_start", "target": "alpha"}),
                                 ("request.add", {"kind": "sprint_stop", "target": "alpha"})):
                with self.assertRaises(actions.Forbidden, msg=(who, name)):
                    self.do(name, via="mcp", **who, **params)
        self.assertIsNone(store.open_sprint(self.conn))
        self.assertEqual(store.list_requests(self.conn), [])
        # MCP callers never write the row, whoever they are (the runner's step)
        with self.assertRaisesRegex(actions.Forbidden, "runner's step"):
            self.do("sprint.start", via="mcp", actor="cli", project="alpha")


class Guard(Base):
    def test_a_sprint_cant_be_started_until_the_later_steps_are_built(self):
        """S2: the end rules (S3) and the gate (S4) are missing, so every way to open a sprint is refused."""
        stale = store.add_request(self.conn, "owner", "sprint_start", "1", {"mode": "week-full", "stop_pct": None})
        self.conn.commit()
        with mock.patch.object(actions, "SPRINT_READY", False):
            with self.assertRaisesRegex(store.InvalidTransition, "can't be started yet"):
                self.do("request.add", kind="sprint_start", target="gamma")
            with self.assertRaisesRegex(store.InvalidTransition, "can't be started yet"):
                self.do("sprint.start", project="alpha", mode="week-full")
            run_now.run(str(stale["id"]), now=NOW)                    # a row from before: refused, no failure
        self.assertEqual(store.get_request(self.conn, stale["id"])["status"], "refused")
        self.assertIsNone(store.open_sprint(self.conn))

    def test_the_refusals_are_in_plain_words(self):
        """S5 review M3 (D-263): the owner reads them on the page: no ids, status words, JSON or plan references."""
        def refusal(**params):
            with self.assertRaises(store.InvalidTransition) as e:
                self.do("request.add", kind="sprint_start", **params)
            return str(e.exception)
        with mock.patch.object(actions, "SPRINT_READY", False):
            self.assertEqual(refusal(target="gamma"), "sprint mode can't be started yet")
        queued = self.do("request.add", kind="sprint_start", target="gamma", mode="week-full")
        self.assertEqual(refusal(target="gamma", mode="extra-reset"),
                         f"a sprint start for this project is already queued with other choices (request "
                         f"#{queued['id']}): it was not changed, wait until it is handled")
        row = self.do("sprint.start", project="alpha", mode="week-full")
        self.assertEqual(refusal(target="alpha"), "a sprint of alpha is going: only one sprint at a time")
        self.do("sprint.update", sprint_id=row["id"], status="waiting_extra_reset")
        self.assertEqual(refusal(target="alpha"),
                         "a sprint of alpha is waiting for your extra reset: only one sprint at a time")

    def test_the_shipped_code_has_it_on(self):
        out = subprocess.run([sys.executable, "-c", "import actions; print(actions.SPRINT_READY)"], cwd=HERE,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "True", out.stderr)


class Requests(Base):
    def test_request_add_carries_the_parameters_and_checks_the_kinds(self):
        r = self.do("request.add", kind="sprint_start", target="alpha", mode="extra-reset", stop_pct=88)
        self.assertEqual((r["kind"], r["target"], json.loads(r["params"])),
                         ("sprint_start", "1", {"mode": "extra-reset", "stop_pct": 88.0}))
        again = self.do("request.add", kind="sprint_start", target="alpha", mode="extra-reset", stop_pct=88)
        self.assertEqual(again["id"], r["id"])                       # one open request per (kind, project)
        with self.assertRaisesRegex(store.InvalidTransition, "already queued"):    # other values: refused, not ignored
            self.do("request.add", kind="sprint_start", target="alpha", mode="week-full")
        with self.assertRaisesRegex(store.InvalidTransition, "already queued"):
            self.do("request.add", kind="sprint_start", target="alpha")
        d = self.do("request.add", kind="sprint_start", target="gamma")
        self.assertEqual(json.loads(d["params"]), {"mode": "week-full", "stop_pct": None})   # the setting's default
        s = self.do("request.add", kind="sprint_stop", target="alpha", reason="enough")
        self.assertEqual(json.loads(s["params"]), {"reason": "enough"})
        for bad in ({"kind": "sprint_start"}, {"kind": "sprint_stop"},
                    {"kind": "sprint_start", "target": "alpha", "mode": "x"},
                    {"kind": "sprint_start", "target": "alpha", "stop_pct": 50},
                    {"kind": "work_on_now", "target": "alpha", "mode": "week-full"},
                    {"kind": "sprint_start", "target": "alpha", "reason": "x"},
                    {"kind": "sprint_stop", "target": "alpha", "stop_pct": 90}):
            with self.assertRaises(ValueError, msg=bad):
                self.do("request.add", **bad)

    def test_the_permission_scope_of_a_sprint_request_is_global(self):
        import permissions
        scope = permissions._r_request(self.conn, {"kind": "sprint_start", "target": "1"})
        self.assertEqual(scope, permissions.SCOPE_GLOBAL)

    def test_the_request_job_has_a_timeout_for_the_kinds(self):
        self.assertEqual(sum(runner_jobs.request_inner("sprint_start").values(), timedelta(0)), timedelta(minutes=7))
        self.assertEqual(runner_jobs.request_inner("sprint_stop"), {})


class Handlers(Base):
    """run_now's sprint_start / sprint_stop: the row only (the start message is the sprint job's, test_sprint_job)."""

    def setUp(self):
        super().setUp()
        self.usage = {"session": {"percent": 40.0, "resets_at": RESET},
                      "weekly": {"percent": 60.0, "resets_at": WEEK_RESET + timedelta(seconds=1)}, "fetched_at": NOW}
        self.reads = []
        p = mock.patch.object(run_now.ka, "fresh_usage", lambda now, force=False: self.reads.append(force) or self.usage)
        p.start()
        self.addCleanup(p.stop)

    def decide(self, kind, target="alpha", **params):
        r = self.do("request.add", kind=kind, target=target, **params)
        note = run_now.run(str(r["id"]), now=NOW)
        return store.get_request(self.conn, r["id"]), note

    def test_start_records_the_row_and_stop_ends_it(self):
        row, note = self.decide("sprint_start", mode="extra-reset", stop_pct=90)
        self.assertEqual(row["status"], "started")
        self.assertIn("sprint opened, until the week is full, then once more after your extra reset", json.loads(row["result"])["reason"])
        s = store.open_sprint(self.conn)
        self.assertEqual((s["project_id"], s["mode"], s["stop_pct"], s["session_id"], s["started_by"]),
                         (1, "extra_reset", 90.0, SID_A, "runner:request"))
        self.assertEqual((s["weekly_reset_at"], self.reads), (WEEK_RESET.isoformat(), [True]))   # live, minute-rounded
        with self.assertRaisesRegex(store.InvalidTransition, "one sprint at a time"):    # refused when asked
            self.do("request.add", kind="sprint_start", target="gamma", mode="week-full")
        # a request queued before the sprint opened is refused by the handler (the race)
        stale = store.add_request(self.conn, "owner", "sprint_start", "2", {"mode": "week-full", "stop_pct": None})
        self.conn.commit()
        run_now.run(str(stale["id"]), now=NOW)
        again = store.get_request(self.conn, stale["id"])
        self.assertEqual(again["status"], "refused")
        self.assertIn("one sprint at a time", json.loads(again["result"])["reason"])
        wrong, _ = self.decide("sprint_stop", target="gamma")
        self.assertEqual(wrong["status"], "refused")
        stop, _ = self.decide("sprint_stop", reason="the week is enough")
        self.assertEqual(stop["status"], "started")
        e = store.get_sprint(self.conn, 1)
        self.assertEqual((e["status"], e["end_reason"]), ("ended", "owner stop: the week is enough"))
        none, _ = self.decide("sprint_stop")
        self.assertEqual(none["status"], "refused")

    def test_start_needs_a_weekly_reading_below_the_target_and_a_session(self):
        """The S1 review's L3a: the row's weekly_reset_at is never empty."""
        for week, status, why in (({"percent": 99.0, "resets_at": WEEK_RESET}, "refused", "nothing to fill"),
                                  ({"percent": 50.0, "resets_at": None}, "refused", "needs both"),
                                  ({"percent": 50.0, "resets_at": NOW}, "refused", "needs both")):
            self.usage["weekly"] = week
            row, _ = self.decide("sprint_start")
            self.assertEqual(row["status"], status)
            self.assertIn(why, json.loads(row["result"])["reason"])
        self.usage = None                                            # fresh_usage has reported it
        with mock.patch.object(run_now.failstop, "fail"):
            row, _ = self.decide("sprint_start")
        self.assertEqual(row["status"], "failed")
        self.assertIsNone(store.open_sprint(self.conn))

    def test_start_is_refused_while_automation_is_paused(self):
        """D-405: unlike a run-now, a sprint needs automation running (install-wide or the project's pause)."""
        self.do("automation.set_project", project="alpha", paused=True, reason="inbox error")
        row, _ = self.decide("sprint_start")
        self.assertEqual(row["status"], "refused")
        self.assertIn("paused", json.loads(row["result"])["reason"])
        self.assertIsNone(store.open_sprint(self.conn))
        self.do("automation.set_project", project="alpha", paused=False)
        self.do("automation.set", paused=True, reason="by hand")
        row, _ = self.decide("sprint_start", target="gamma")
        self.assertEqual(row["status"], "refused")
        self.assertIsNone(store.open_sprint(self.conn))


class Cli(Base):
    def run_cli(self, *argv):
        woke = []
        buf = io.StringIO()
        with mock.patch.object(tasks, "run_now_usage", lambda: "usage now: session 40 %; weekly 60 %"), \
                mock.patch.object(runner, "wake", lambda: woke.append(1)), redirect_stdout(buf):
            code = tasks.main(["sprint", *argv])
        return code, buf.getvalue(), woke

    def test_start_prints_the_warning_queues_and_wakes_then_stop(self):
        code, out, woke = self.run_cli("start", "--project", "alpha", "--mode", "extra-reset", "--stop-pct", "90")
        self.assertEqual(code, 0)
        self.assertEqual(woke, [1])
        self.assertTrue(out.startswith("usage now: session 40 %"))
        self.assertIn("extra-reset", out.splitlines()[0])
        self.assertIn("sprint_start alpha", out)
        req = store.list_requests(self.conn, "open")[0]
        self.assertEqual(json.loads(req["params"]), {"mode": "extra-reset", "stop_pct": 90.0})
        code, out, _ = self.run_cli("stop", "--project", "alpha", "--reason", "done")
        self.assertIn("sprint_stop alpha", out)
        self.assertEqual(json.loads(store.latest_request(self.conn, "sprint_stop", "1")["params"]), {"reason": "done"})

    def test_a_bad_mode_is_refused_by_the_parser(self):
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            tasks.main(["sprint", "start", "--mode", "forever"])

    def test_status(self):
        code, out, _ = self.run_cli("status")
        self.assertEqual((code, out.strip()), (0, "(no open sprint)"))
        self.do("sprint.start", project="alpha", mode="week-full")
        wall = datetime.now(UTC)            # the CLI reads the real clock
        u = {"session": {"percent": 95.0, "resets_at": (wall + timedelta(hours=3)).isoformat()},
             "weekly": {"percent": 61.0, "resets_at": (wall + timedelta(days=3)).isoformat()}}
        import keepalive as ka
        with mock.patch.object(ka, "usage_cache_checked", lambda: u):
            code, out, _ = self.run_cli("status")
        self.assertIn("Sprint #1 (week-full): session 95% (stop 93%", out)
        self.assertIn("at the sprint stop: start no new load", out)
        self.assertIn("week 61% of 99%", out)
        with mock.patch.object(ka, "usage_cache_checked", side_effect=OSError("gone")):
            code, out, _ = self.run_cli("status")
        self.assertIn("usage NOT READ", out)

    def test_mcp_request_kinds(self):
        try:
            import mcp_server as ms
        except ImportError:
            self.skipTest("the MCP SDK is not installed (.venv)")
        import asyncio
        woke = []
        env = {"CLAUDE_CODE_SESSION_ID": "cccccccc-0000-4000-8000-000000000003", "CLAUDE_GUARD_DISABLE": "",
               "AFCLAUDE_AGENT_ID": "", "AFCLAUDE_MACHINE_TOKEN": "",
               "AFCLAUDE_MACHINE_FILE": os.path.join(self.dir, "no-token")}
        with mock.patch.object(tasks, "run_now_usage", lambda: "usage now: x"), \
                mock.patch.object(runner, "wake", lambda: woke.append(1)), mock.patch.dict(os.environ, env):
            r = json.loads(asyncio.run(ms.afclaude_request("sprint_start", "alpha", mode="extra-reset")))
            s = json.loads(asyncio.run(ms.afclaude_request("sprint_stop", "alpha")))
            w = json.loads(asyncio.run(ms.afclaude_request("work", "alpha")))
        self.assertEqual((r["kind"], r["target"], r["status"]), ("sprint_start", "1", "open"))
        self.assertEqual((s["kind"], w["kind"]), ("sprint_stop", "work_on_now"))
        self.assertEqual(json.loads(store.get_request(self.conn, r["id"])["params"]),
                         {"mode": "extra-reset", "stop_pct": None})
        self.assertEqual(woke, [1, 1, 1])


# ---------------------------------------------------------------- the pure module

def t(minutes):
    return NOW + timedelta(minutes=minutes)


class Stop(unittest.TestCase):
    def test_the_stop_switches_to_the_final_stop_at_reset_minus_40_min(self):
        reset = t(180)
        for now, want in ((t(0), 93), (t(120), 93), (t(140) - timedelta(seconds=1), 93), (t(140), 99),
                          (t(150), 99), (t(180), 99)):
            self.assertEqual(sprint.stop_pct_at(now, reset, 93, 99), want, now)
        self.assertEqual(sprint.stop_pct_at(t(181), reset, 93, 99), 93)      # a reset that has passed: no window
        self.assertEqual(sprint.stop_pct_at(t(0), None, 93, 99), 93)
        self.assertEqual(sprint.final_fill_from(reset), t(140))


class Line(unittest.TestCase):
    base = dict(session_reset=t(180), week_pct=61.0, target_pct=99.0, stop_pct=93.0, final_pct=99.0,
                mode="extra_reset", sprint_id=3)

    def test_the_line(self):
        line = sprint.status_line(now=t(0), session_pct=87.0, **self.base)
        # 14:00 UTC = 15:00 Berlin; the reset 17:00 UTC = 18:00 Berlin, the final fill from 17:20 Berlin
        self.assertEqual(line, "Sprint #3 (extra-reset): session 87% (stop 93% until 17:20, then 99%), resets 18:00; "
                               "week 61% of 99%")

    def test_the_stop_that_applies_leads_the_line_and_the_last_40_min_show_its_stop(self):
        line = sprint.status_line(now=t(0), session_pct=93.0, **self.base)
        self.assertTrue(line.startswith("at the sprint stop: start no new load. Sprint #3"))
        late = sprint.status_line(now=t(150), session_pct=95.5, pace="0.4%/h to go", **self.base)
        self.assertEqual(late, "Sprint #3 (extra-reset): session 95.5% (stop 99% in the last 40 min), resets 18:00; "
                               "week 61% of 99% (0.4%/h to go)")
        self.assertTrue(sprint.status_line(now=t(150), session_pct=99.0, **self.base).startswith("at the sprint stop"))

    def test_no_window_and_unknown_readings(self):
        b = dict(self.base, session_reset=None, week_pct=None)
        self.assertEqual(sprint.status_line(now=t(0), session_pct=None, **b),
                         "Sprint #3 (extra-reset): session unknown (stop 93%, no window open); week unknown")

    def test_reading_from_usage_takes_fresh_usages_shape(self):
        r = sprint.reading_from_usage({"session": {"percent": 12, "resets_at": "2026-12-22T17:00:00.123Z"},
                                       "weekly": {"percent": 70.5, "resets_at": WEEK_RESET.isoformat()}}, NOW)
        self.assertEqual((r.session_pct, r.week_pct, r.week_reset), (12.0, 70.5, WEEK_RESET))
        self.assertEqual(r.session_reset.hour, 17)
        none = sprint.reading_from_usage({}, NOW)
        self.assertEqual((none.session_pct, none.week_pct, none.week_reset), (None, None, None))


def row(mode, status="open", weekly_reset_at=WEEK_RESET.isoformat(), extra_reset_at=None):
    return {"id": 1, "mode": mode, "status": status, "weekly_reset_at": weekly_reset_at,
            "extra_reset_at": extra_reset_at}


def rd(minutes, week, week_reset=WEEK_RESET):
    return sprint.Reading(t(minutes), 50.0, t(minutes + 120), week, week_reset)


class Ends(unittest.TestCase):
    def test_week_full_mode(self):
        r = row("week_full")
        self.assertEqual(sprint.end_decision(r, rd(0, 98.0), None, 99).action, "continue")
        d = sprint.end_decision(r, rd(0, 99.0), None, 99)
        self.assertEqual((d.action, d.status, d.reason), ("end", "ended", "week full"))
        # the normal reset first: the meter is low again, the reset time has passed
        d = sprint.end_decision(r, sprint.Reading(WEEK_RESET + timedelta(minutes=1), 5.0, None, 3.0,
                                                  WEEK_RESET + timedelta(days=7)), rd(-5, 96.0), 99)
        self.assertEqual((d.action, d.reason), ("end", "weekly reset"))
        # a reading above the target at the very moment of the reset: the reset wins (the week starts again)
        d = sprint.end_decision(r, sprint.Reading(WEEK_RESET, 5.0, None, 99.0, WEEK_RESET), None, 99)
        self.assertEqual(d.reason, "weekly reset")

    def test_extra_reset_mode_phases(self):
        r = row("extra_reset")
        self.assertEqual(sprint.end_decision(r, rd(0, 90.0), None, 99).action, "continue")
        d = sprint.end_decision(r, rd(0, 99.0), rd(-5, 98.0), 99)            # phase 1: the target pauses it
        self.assertEqual((d.action, d.status), ("week_full", "waiting_extra_reset"))
        self.assertIn("99%", d.reason)
        d = sprint.end_decision(r, sprint.Reading(WEEK_RESET + timedelta(hours=1), 5.0, None, 4.0, WEEK_RESET), None, 99)
        self.assertEqual((d.action, d.reason), ("end", "weekly reset"))      # phase 1 ends at the normal reset
        # phase 2: the target ends it for good, never a second extra reset
        p2 = row("extra_reset", extra_reset_at=t(-60).isoformat())
        self.assertEqual(sprint.end_decision(p2, rd(0, 40.0), rd(-5, 39.0), 99).action, "continue")
        d = sprint.end_decision(p2, rd(0, 99.0), rd(-5, 98.0), 99)
        self.assertEqual((d.action, d.status, d.reason), ("end", "ended", "week full after the extra reset"))
        d = sprint.end_decision(p2, sprint.Reading(WEEK_RESET, 5.0, None, 30.0, WEEK_RESET), None, 99)
        self.assertEqual(d.reason, "weekly reset")

    def test_waiting_sees_the_extra_reset_as_a_drop_before_the_normal_reset(self):
        w = row("extra_reset", "waiting_extra_reset")
        self.assertEqual(sprint.end_decision(w, rd(0, 99.0), rd(-5, 99.0), 99).action, "continue")
        self.assertEqual(sprint.end_decision(w, rd(0, 98.0), rd(-5, 99.0), 99).action, "continue")   # 1 point: no
        d = sprint.end_decision(w, rd(0, 3.0), rd(-5, 99.0), 99)
        self.assertEqual((d.action, d.status), ("extra_reset_seen", "open"))
        self.assertIn("99% to 3%", d.reason)
        # the reset time may move with the drop: any drop before the stored time counts
        d = sprint.end_decision(w, rd(0, 1.0, WEEK_RESET + timedelta(days=2)), rd(-5, 99.0), 99)
        self.assertEqual(d.action, "extra_reset_seen")
        # no earlier reading: no drop to see
        self.assertEqual(sprint.end_decision(w, rd(0, 3.0), None, 99).action, "continue")

    def test_waiting_ends_at_the_normal_reset_without_an_extra_one(self):
        w = row("extra_reset", "waiting_extra_reset")
        late = sprint.Reading(WEEK_RESET + timedelta(minutes=2), 2.0, None, 2.0, WEEK_RESET + timedelta(days=7))
        d = sprint.end_decision(w, late, rd(-5, 99.0), 99)              # the drop is the scheduled one
        self.assertEqual((d.action, d.status, d.reason), ("end", "ended", "weekly reset, no extra reset used"))

    def test_the_shape_of_the_one_off_reset_of_21_22_10(self):
        """A synthetic series in the shape of the owner's one-off reset (usage_split_plan.md §3.5): the weekly meter
        falls to ~2% with the same reset time, days before the normal one. S3 replays the recorded rows."""
        normal = datetime(2026, 10, 26, 7, 0, tzinfo=UTC)
        w = row("extra_reset", "waiting_extra_reset", weekly_reset_at=normal.isoformat())
        series = [(datetime(2026, 10, 21, 22, 0, tzinfo=UTC), 99.0), (datetime(2026, 10, 21, 22, 5, tzinfo=UTC), 99.0),
                  (datetime(2026, 10, 22, 6, 5, tzinfo=UTC), 2.0), (datetime(2026, 10, 22, 6, 10, tzinfo=UTC), 3.0)]
        prev, seen = None, []
        for at, pct in series:
            cur = sprint.Reading(at, 10.0, None, pct, normal)
            seen.append(sprint.end_decision(w, cur, prev, 99).action)
            prev = cur
        self.assertEqual(seen, ["continue", "continue", "extra_reset_seen", "continue"])
        # the helper this reuses: the very rule of limit_ratio (usage_stale)
        self.assertIs(sprint.one_off_drop, limit_ratio.one_off_drop)
        self.assertEqual([limit_ratio.one_off_drop(a, b) for a, b in ((99, 3), (99, 98), (50, 48), (50, 48.5), (50, 51))],
                         [True, False, True, False, False])

    def test_the_recorded_readings_of_the_one_off_reset(self):
        """The usage samples of 21./22.10. (UTC; session %, week %), one every 15 min: the one-off reset (its week's
        reset time stayed), then the normal weekly one."""
        normal = datetime(2026, 10, 22, 17, 0, tzinfo=UTC)
        rows = [(21, 20, 45, 99, 85), (21, 21, 0, 0, 85), (21, 22, 15, 97, 100), (21, 22, 30, 48, 8), (22, 3, 0, 100, 17),
                (22, 3, 15, 26, 21), (22, 8, 0, 100, 34), (22, 8, 15, 24, 38), (22, 16, 56, 50, 58), (22, 17, 0, 51, 0)]

        def replay(mode):
            r, prev, out = row(mode, weekly_reset_at=normal.isoformat()), None, []
            for day, h, m, session, week in rows:
                at = datetime(2026, 10, day, h, m, tzinfo=UTC)
                cur = sprint.Reading(at, float(session), None, float(week), normal if at < normal else normal + timedelta(days=7))
                self.assertIsNone(sprint.moved_week_reset(r, cur), at)
                d = sprint.end_decision(r, cur, prev, 99)
                if d.action != "continue":
                    out.append((f"{day}. {h:02}:{m:02}", d.action, d.reason))
                r["status"], prev = d.status, cur
                if d.action == "extra_reset_seen":
                    r["extra_reset_at"] = at.isoformat()
                if d.status == "ended":
                    break
            return out
        self.assertEqual(replay("extra_reset"), [
            ("21. 22:15", "week_full", "the week is at 100%: waiting for the owner's extra reset"),
            ("21. 22:30", "extra_reset_seen", "extra reset seen: the week went from 100% to 8%"),
            ("22. 17:00", "end", "weekly reset")])
        self.assertEqual(replay("week_full"), [("21. 22:15", "end", "week full")])

    def test_a_drop_right_before_the_stored_reset_is_the_scheduled_one(self):
        """The meter may fall a little before the stored time: no extra reset, whatever the mode and the state."""
        for minutes, want in ((-4, "end"), (-6, "extra_reset_seen")):
            cur = sprint.Reading(WEEK_RESET + timedelta(minutes=minutes), 1.0, None, 0.0, WEEK_RESET)
            for status in sprint.OPEN_STATES:
                self.assertEqual(sprint.end_decision(row("extra_reset", status), cur, rd(-5, 99.0), 99).action, want)
        self.assertEqual(sprint.end_decision(row("extra_reset"), sprint.Reading(
            WEEK_RESET - timedelta(minutes=2), 50.0, None, 70.0, WEEK_RESET), rd(-5, 69.0), 99).action, "continue")

    def test_an_extra_reset_before_the_week_was_full(self):
        """The owner used it early: the extra-reset mode asks for no second one, the week-full mode has more room."""
        cur, prev = rd(0, 2.0), rd(-5, 80.0)
        d = sprint.end_decision(row("extra_reset"), cur, prev, 99)
        self.assertEqual((d.action, d.status), ("extra_reset_seen", "open"))
        self.assertEqual(sprint.end_decision(row("week_full"), cur, prev, 99).action, "continue")
        p2 = row("extra_reset", extra_reset_at=t(-60).isoformat())
        self.assertEqual(sprint.end_decision(p2, cur, prev, 99).action, "continue")

    def test_the_weeks_reset_time_moves(self):
        r = row("week_full")
        later = WEEK_RESET + timedelta(days=2)
        for week_reset, want in ((later, later), (WEEK_RESET - timedelta(days=1), WEEK_RESET - timedelta(days=1)),
                                 (WEEK_RESET + timedelta(seconds=20), None), (None, None), (t(-1), None)):
            self.assertEqual(sprint.moved_week_reset(r, rd(0, 50.0, week_reset)), want, week_reset)
        self.assertEqual(sprint.moved_week_reset(row("week_full", weekly_reset_at=None), rd(0, 50.0)), WEEK_RESET)
        # right at the stored time and after it the next week's reset time is no move: the week is over
        next_week = WEEK_RESET + timedelta(days=7)
        for minutes in (-3, 0, 2):
            cur = sprint.Reading(WEEK_RESET + timedelta(minutes=minutes), 1.0, None, 1.0, next_week)
            self.assertIsNone(sprint.moved_week_reset(r, cur))

    def test_when_the_cache_calls_for_a_live_reading(self):
        r = row("extra_reset")
        self.assertFalse(sprint.look_due(r, None, None, 99, t(0)))
        self.assertFalse(sprint.look_due(r, rd(-5, 50.0), rd(0, 51.0), 99, t(0)))
        self.assertTrue(sprint.look_due(r, rd(-5, 98.0), rd(0, 99.0), 99, t(0)))                 # the week is full
        self.assertTrue(sprint.look_due(r, rd(-5, 98.0), rd(0, 3.0), 99, t(0)))                  # it was reset
        self.assertFalse(sprint.look_due(r, rd(0, 98.0), rd(0, 3.0), 99, t(0)))                  # not newer than the job's
        self.assertTrue(sprint.look_due(r, rd(-5, 50.0), rd(0, 50.0, WEEK_RESET + timedelta(days=1)), 99, t(0)))
        self.assertTrue(sprint.look_due(r, rd(-5, 50.0), None, 99, WEEK_RESET))                  # the week is over
        self.assertFalse(sprint.look_due(r, rd(-5, 50.0), sprint.Reading(t(0), 1.0, None, None, None), 99, t(0)))

    def test_no_blind_decisions(self):
        with self.assertRaisesRegex(ValueError, "no weekly %"):
            sprint.end_decision(row("week_full"), sprint.Reading(NOW, 1.0, None, None, None), None, 99)
        with self.assertRaisesRegex(ValueError, "nothing to decide"):
            sprint.end_decision(row("week_full", "ended"), rd(0, 50.0), None, 99)
        with self.assertRaisesRegex(ValueError, "unknown sprint mode"):
            sprint.end_decision(row("both"), rd(0, 50.0), None, 99)


if __name__ == "__main__":
    unittest.main()
