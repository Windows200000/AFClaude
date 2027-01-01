#!/usr/bin/env python3
"""Offline tests for phase 3b S4, project selection at the start (docs/phase3b_plan.md §2, §5 S4):
store.pick_project's order (chained first, D-281; ready stages by priority then rank, D-064; the
task-managers without a ready stage after them; paused and session-less idle projects skipped),
keepalive.pick_start inside handle_fire (an owner-held project passed over while a later one
exists, at most PICK_MAX_PASS_OVER, D-239.1; one at a limit is not, D-204; none: HOLD), one run_log
row per start (not per owner-busy retry), a chained start and a last-stretch slot keeping the
running project, a project's first start creating its task-manager (D-281) and taking it back on
any failure up to the launch, the dedup of one start key, the per-project prompt (inline rules
with manager_project.md and its own values, its length), and the single-task-manager case behaving as before S4
(no extra preflight or limit check)."""
import subprocess
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic DB / data dir)
import actions  # noqa: E402
import keepalive as ka  # noqa: E402
import store  # noqa: E402
import week_goal  # noqa: E402

UTC = timezone.utc
SID_A = "aaaaaaaa-0000-4000-8000-000000000001"
SID_B = "bbbbbbbb-0000-4000-8000-000000000002"
NOW = datetime(2026, 10, 29, 22, 0, tzinfo=UTC)
HELD = f"{ka.RC_HELD} thread (pid [7])"
RUNNING = ka.running_session   # the real one (Base patches it)
TMUX_LINE_MAX = ka.TMUX_LINE_MAX     # under tmux's 16 KiB command message (send-keys -l types the whole line)


def _worst_last_stretch_pace():
    """D-389: the longest pace sentence (on pace, with the load comparison and the session-window note)."""
    u = {"weekly": {"percent": 80.0, "resets_at": NOW + timedelta(hours=9, minutes=59)},
         "session": {"percent": 60.0, "resets_at": NOW + timedelta(hours=4, minutes=59)}}
    rows = [{"start": f"2026-10-{d:02d}", "rate_pct_per_h": 55.5} for d in range(1, 11)]
    with mock.patch.object(ka, "_fillup_ratio", return_value=0.123), mock.patch.object(ka, "_fillup_rows", return_value=rows):
        return ka.last_stretch_pace_text(NOW, u) + ka.GOAL_PACE.format(at="00:00 CET")      # + before a week goal (D-681)


WORST_FINISH = week_goal.finish_words(datetime(2026, 12, 30, 23, 0, tzinfo=UTC), ka.BERLIN)      # before a week goal


WORST_LAST_STRETCH_PACE = _worst_last_stretch_pace()


class Args:
    arm = True
    now = False


class DryArgs(Args):
    arm = False


class Base(unittest.TestCase):
    """A temp DB: alpha (rank 1) and beta (rank 2) with task-manager sessions, gamma (rank 3) without."""

    def setUp(self):
        testenv.fresh_db(self)
        self.addCleanup(testenv.unpause)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        self.dir = tempfile.mkdtemp(prefix="afclaude-pick-")
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        for name, sid in (("alpha", SID_A), ("beta", SID_B), ("gamma", None)):
            path = os.path.join(self.dir, name)
            os.makedirs(path)
            store.add_project(self.conn, name, f"the {name} project", path)
            if sid:
                store.update_project(self.conn, name, manager_session=sid)
        self.conn.commit()
        self.logs, self.notes = [], []
        for n, v in (("STATE_FILE", os.path.join(self.dir, "state.json")),       # side files, never the checkout's
                     ("DEFER_FILE", os.path.join(self.dir, "deferred.json")),
                     ("FILLUP_FILE", os.path.join(self.dir, "fillup.json")), ("log", self.logs.append), ("progress_note", self.notes.append),
                     ("db_paused", lambda what: False), ("running_session", lambda now, st=None: None),
                     ("fail_stop", mock.Mock())):
            p = mock.patch.object(ka, n, v)
            p.start()
            self.addCleanup(p.stop)
        self.preflights, self.limited, self.held, self.stall_calls = [], set(), set(), []
        p = mock.patch.object(ka, "preflight", self.fake_preflight)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(ka, "stall_status", self.fake_stall_status)
        p.start()
        self.addCleanup(p.stop)
        self.fired = []
        p = mock.patch.object(ka, "_fire_start", lambda sid, stall, *a: self.fired.append((sid, dict(stall))))
        p.start()
        self.addCleanup(p.stop)

    def fake_preflight(self, sid):
        self.preflights.append(sid)
        return (False, [HELD], None) if sid in self.held else (True, [], "send-keys")

    def fake_stall_status(self, sid, now):
        self.stall_calls.append(sid)
        return ("WAIT_RESET", "session limit resets 23:00", {}) if sid in self.limited else ("NO_STALL", "", None)

    def task(self, project, priority="high", status="pending"):
        t = store.add_task(self.conn, "t", project=project, priority=priority)
        if status != "pending":
            self.conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, t["id"]))
        self.conn.commit()

    def pause(self, name):
        actions.perform(self.conn, "automation.set_project", {"project": name, "paused": True, "reason": "test"},
                        actor="cli", via="cli")

    def names(self, chained=None):
        return [c["name"] for c in store.pick_project(self.conn, chained)["candidates"]]

    def start(self, key="2026-10-29T22:00", stall=None, args=Args(), st=None):
        st = st if st is not None else {"handled": {}, "fires": {}}
        r = ka.handle_fire(SID_A, dict({"uuid": key, "timestamp": NOW, "budget": "b", "pick": True}, **(stall or {})),
                           "window start, test", st, args)
        return r, st

    def run_log(self):
        return [(r["decision"], r["session_id"], r["reason"]) for r in store.run_log(self.conn, "keepalive")]


class PickProject(Base):
    def test_rank_order_and_the_idle_task_managers_after_the_ready_ones(self):
        self.assertEqual(self.names(), ["alpha", "beta"])          # gamma: no session, no ready stage
        self.task("beta")
        self.assertEqual(self.names(), ["beta", "alpha"])          # no ready stage -> the next project
        self.task("alpha")
        self.assertEqual(self.names(), ["alpha", "beta"])

    def test_stage_priority_before_project_rank(self):
        """D-064: all high stages (by project rank), then medium, then low."""
        self.task("alpha", "medium")
        self.task("beta", "high")
        self.assertEqual(self.names(), ["beta", "alpha"])
        self.task("alpha", "high", "in_progress")                   # unfinished work counts as ready
        self.assertEqual(self.names(), ["alpha", "beta"])

    def test_blocked_stages_are_not_ready(self):
        self.task("beta", status="blocked")
        self.assertEqual(self.names(), ["alpha", "beta"])

    def test_finishing_stages_are_not_ready(self):
        """D-394: a finishing stage waits on something: it makes no project ready to start."""
        self.task("beta", status="finishing")
        self.assertEqual(self.names(), ["alpha", "beta"])
        self.task("gamma", status="finishing")      # no session and nothing ready: skipped, not started for
        self.assertEqual([c["name"] for c in store.pick_project(self.conn)["candidates"]], ["alpha", "beta"])

    def test_a_paused_project_is_skipped(self):
        self.task("alpha")
        self.pause("alpha")
        sel = store.pick_project(self.conn)
        self.assertEqual([c["name"] for c in sel["candidates"]], ["beta"])
        self.assertEqual(sel["skipped"][0][0], "alpha")
        self.assertIn("paused (test)", sel["skipped"][0][1])

    def test_a_project_without_session_is_a_candidate_only_with_a_ready_stage(self):
        self.task("gamma")
        c = store.pick_project(self.conn)["candidates"]
        self.assertEqual([(x["name"], x["session"]) for x in c], [("gamma", None), ("alpha", SID_A), ("beta", SID_B)])

    def test_chained_keeps_its_project_over_rank(self):
        self.task("alpha")
        beta = store.get_project(self.conn, "beta")["id"]
        c = store.pick_project(self.conn, beta)["candidates"]
        self.assertEqual([x["name"] for x in c], ["beta", "alpha"])
        self.assertIn("chained", c[0]["why"])

    def test_none(self):
        for n in ("alpha", "beta"):
            self.pause(n)
        self.assertEqual(store.pick_project(self.conn)["candidates"], [])


class PickStart(Base):
    def test_the_first_candidate_is_continued_and_recorded(self):
        self.task("beta")
        r, st = self.start()
        self.assertIsNone(r)
        self.assertEqual(self.fired[0][0], SID_B)                  # anchored on alpha, fired at beta
        self.assertEqual(self.fired[0][1]["project"]["name"], "beta")
        self.assertEqual(self.preflights, [SID_B])                 # its preflight ran once, in the pick
        (dec, sid, why), = self.run_log()
        self.assertEqual((dec, sid), ("PICK", SID_B))
        self.assertIn("project beta (task-manager bbbbbbbb): 1 ready stage(s), best priority high", why)

    def test_an_owner_held_project_is_passed_over(self):
        self.task("alpha")
        self.held = {SID_A}
        self.start("k1")
        self.assertEqual(self.fired[-1][0], SID_B)
        self.assertIn("passed over: alpha: the owner holds its session", self.fired[-1][1]["project"]["why"])

    def test_a_project_at_its_limit_is_not_passed_over(self):
        """A 04:00 start fired to the second, its session limit resetting at 04:00 (still inside
        RESET_GRACE): it continues, as before S4 (limits are account-wide; the gate decided)."""
        self.task("alpha")
        self.limited = {SID_A}
        self.start("window-start-2026-10-29-s2")
        self.assertEqual(self.fired[-1][0], SID_A)
        self.assertNotIn("passed over", self.fired[-1][1]["project"]["why"])
        self.assertEqual(self.stall_calls, [])

    def test_at_most_pick_max_pass_over_projects_are_passed_over(self):
        self.task("alpha")
        self.task("beta")
        self.task("gamma")
        self.held = {SID_A, SID_B}
        with mock.patch.object(ka, "PICK_MAX_PASS_OVER", 1):
            r, st = self.start()
        self.assertEqual(self.preflights, [SID_A, SID_B])          # alpha's in the pick, beta's in handle_fire
        rec = st["handled"]["2026-10-29T22:00"]
        self.assertEqual((rec["result"], rec["project"]), ("preflight-failed", "beta"))

    def test_one_run_log_row_per_start_not_per_owner_busy_retry(self):
        self.held = {SID_A, SID_B}
        st = {"handled": {}, "fires": {}}
        for _ in range(2):
            r, _ = self.start(stall={"owner_check": True}, st=st)
            self.assertEqual(r, ka.OWNER_BUSY)
        self.assertEqual(self.run_log(), [])
        self.held = set()
        with mock.patch.object(ka, "owner_typing", lambda sid, now: None):
            self.start(stall={"owner_check": True}, st=st)
        self.assertEqual([d for d, _, _ in self.run_log()], ["PICK"])
        self.assertEqual(self.fired[0][0], SID_A)

    def test_the_last_candidate_goes_through_the_starts_own_checks(self):
        """Owner-held with no other candidate: handle_fire's preflight skip as before S4."""
        self.held = {SID_A, SID_B}
        r, st = self.start()
        self.assertIsNone(r)
        self.assertEqual(self.fired, [])
        rec = st["handled"]["2026-10-29T22:00"]
        self.assertEqual((rec["result"], rec["held"], rec["project"]), ("preflight-failed", True, "beta"))
        ka.fail_stop.assert_not_called()

    def test_no_candidate_is_a_hold_not_an_error(self):
        self.pause("alpha")
        self.pause("beta")
        with mock.patch.object(ka, "automation_paused", lambda what, sid=None: False):   # the pick decides
            r, st = self.start()
        self.assertIsNone(r)
        self.assertEqual(self.fired, [])
        rec = st["handled"]["2026-10-29T22:00"]
        self.assertEqual(rec["result"], "no-project")
        self.assertIn("no project to run (alpha: paused (test); beta: paused (test)", rec["why"])
        self.assertEqual(self.run_log()[0][0], "HOLD")
        ka.fail_stop.assert_not_called()

    def test_a_chained_start_keeps_its_project_over_a_ready_higher_rank(self):
        self.task("alpha")
        self.start(stall={"chained": SID_B})
        self.assertEqual(self.fired[0][0], SID_B)
        with mock.patch.object(ka, "running_session", lambda now, st=None: SID_B):   # e.g. a last-stretch slot
            self.start("k2")
        self.assertEqual(self.fired[1][0], SID_B)
        self.assertIn("chained", self.fired[1][1]["project"]["why"])

    def test_one_start_key_fires_one_project(self):
        st = {"handled": {}, "fires": {}}
        self.task("beta")
        with mock.patch.object(ka, "_fire_start", side_effect=lambda sid, stall, reason, st, args, key, *a:
                               st["handled"].__setitem__(key, {"result": "continued-in-place", "session": sid})
                               or self.fired.append(sid)):
            self.start(st=st)
            self.task("alpha")
            self.start(st=st)                                       # the runner reruns the plan step
        self.assertEqual(self.fired, [SID_B])

    def test_a_pick_failure_aborts_the_start(self):
        with mock.patch.object(store, "pick_project", side_effect=RuntimeError("db gone")):
            r, st = self.start()
        self.assertEqual(r, "failed")
        self.assertEqual(st["handled"]["2026-10-29T22:00"]["result"], "start-failed")
        self.assertIn("project pick failed", ka.fail_stop.call_args[0][0])

    def test_a_fill_up_does_not_pick(self):
        self.task("beta")
        st = {"handled": {}, "fires": {}}
        ka.handle_fire(SID_A, {"uuid": "fillup-k", "timestamp": NOW, "prompt": "fillup"}, "fill-up", st, Args())
        self.assertEqual(self.fired[0][0], SID_A)
        self.assertNotIn("project", self.fired[0][1])
        self.assertEqual([d for d, _, _ in self.run_log()], ["FILLUP"])    # its own row (S9b), not a PICK


class OneTaskManager(Base):
    """Today's live shape: one project with a session (rank 1, with ready stages), one without
    (rank 2, no stages): every start continues the one, with no extra host call."""

    def setUp(self):
        super().setUp()
        store.update_project(self.conn, "beta", manager_session="")
        self.conn.commit()
        self.task("alpha")

    def test_the_start_continues_it_as_before(self):
        self.start()
        self.assertEqual([f[0] for f in self.fired], [SID_A])
        self.assertEqual((self.preflights, self.stall_calls), ([SID_A], []))   # handle_fire's own preflight only

    def test_owner_held_is_skipped_as_before(self):
        self.held = {SID_A}
        r, st = self.start()
        self.assertEqual(st["handled"]["2026-10-29T22:00"]["result"], "preflight-failed")
        r, st = self.start(stall={"owner_check": True})
        self.assertEqual(r, ka.OWNER_BUSY)                          # D-259: the last stretch waits, as before

    def test_without_a_ready_stage_it_still_continues(self):
        self.conn.execute("UPDATE tasks SET status='done'")
        self.conn.commit()
        self.start()
        self.assertEqual([f[0] for f in self.fired], [SID_A])

    def test_the_session_less_project_gets_none_while_paused_alone(self):
        self.pause("alpha")
        with mock.patch.object(ka, "automation_paused", lambda what, sid=None: False):
            r, st = self.start()
        self.assertEqual(st["handled"]["2026-10-29T22:00"]["result"], "no-project")   # beta: no stage, no session


class FirstStart(Base):
    def setUp(self):
        super().setUp()
        self.task("gamma")
        self.launches = []
        self.rc = 0
        for n, v in (("fire", self.fake_fire), ("transcript_path", lambda sid: "/t"),
                     ("verify_reply", lambda path, since: {"message": {"model": "m"}}), ("_fire_usage", lambda: None),
                     ("tmux_has", lambda name: False), ("run_pace_text", lambda sid, stall, now, u: "PACE"),
                     ("usage_cache_checked", lambda: {})):
            p = mock.patch.object(ka, n, v)
            p.start()
            self.addCleanup(p.stop)

    def fake_fire(self, sid, cwd, message, plan, new=False, **kw):
        self.fire_kw = kw                                  # usage split S2: driver / prompt / actor
        self.launches.append((sid, cwd, message, plan, new, ka.tmux_name(sid)))
        return self.rc, "", "boom" if self.rc else ""

    def gamma(self):
        return store.get_project(self.conn, "gamma")

    def test_its_task_manager_is_created_at_its_first_start(self):
        r, st = self.start()
        self.assertIsNone(r)
        (sid, cwd, msg, plan, new, tmux), = self.launches
        self.assertEqual((cwd, plan, new, tmux), (os.path.join(self.dir, "gamma"), "resume", True,
                                                  "afc-gamma-task-manager"))
        self.assertEqual(self.gamma()["manager_session"], sid)
        self.assertIn("task-manager of the project gamma", msg)
        self.assertEqual((self.fire_kw["driver"], self.fire_kw["prompt"]), ("auto", "manager_first_start"))
        self.assertIn("the gamma project", msg)                    # the description: the kickstart (D-301)
        self.assertIn("PACE", msg)
        self.assertNotIn("AFClaude-repo rules", msg)
        rec = st["handled"]["2026-10-29T22:00"]
        self.assertEqual((rec["result"], rec["session"], rec["project"], rec["created"]),
                         ("continued-in-place", sid, "gamma", True))
        self.assertEqual(self.run_log()[0][0], "PICK")
        row = store.get_driven_session(self.conn, sid)
        self.assertEqual((row["kind"], row["tmux"]), ("task-manager", "afc-gamma-task-manager"))
        self.assertIn(sid, [t["session"] for t in ka.registry_sessions()])

    def test_a_launcher_failure_takes_it_back_and_aborts(self):
        self.rc = 1
        r, st = self.start()
        self.assertEqual(r, "failed")
        self.assertIsNone(self.gamma()["manager_session"])
        sid = self.launches[0][0]
        self.assertIsNotNone(store.get_driven_session(self.conn, sid)["ended_at"])
        self.assertIn("task-manager creation failed", ka.fail_stop.call_args[0][0])

    def assert_taken_back(self, r):
        self.assertEqual(r, "failed")
        self.assertIsNone(self.gamma()["manager_session"])
        rows = [x for x in store.driven_sessions(self.conn, include_ended=True) if x["kind"] == "task-manager"
                and x["project_id"] == self.gamma()["id"]]
        self.assertTrue(rows and all(x["ended_at"] for x in rows))
        self.assertIn("task-manager creation failed", ka.fail_stop.call_args[0][0])

    def test_a_failure_storing_it_takes_it_back(self):
        real = actions.perform

        def perform(conn, action, *a, **kw):
            if action == "driven.set" and "kind" in a[0]:
                real(conn, action, *a, **kw)
                raise RuntimeError("db hiccup")
            return real(conn, action, *a, **kw)
        with mock.patch.object(actions, "perform", perform):
            r, st = self.start()
        self.assertEqual(self.launches, [])
        self.assert_taken_back(r)
        self.assertIn("db hiccup", st["handled"]["2026-10-29T22:00"]["error"])

    def test_a_launch_exception_takes_it_back(self):
        with mock.patch.object(ka, "fire", side_effect=RuntimeError("no launcher")):
            r, st = self.start()
        self.assert_taken_back(r)

    def test_a_timed_out_launch_without_its_tmux_session_is_taken_back(self):
        with mock.patch.object(ka, "fire", side_effect=subprocess.TimeoutExpired("ka_resume.sh", 120)):
            r, st = self.start()
        self.assert_taken_back(r)

    def test_a_timed_out_launch_with_its_tmux_session_is_kept_and_fails(self):
        launched = []

        def fire(*a, **kw):
            launched.append(1)
            raise subprocess.TimeoutExpired("ka_resume.sh", 120)
        with mock.patch.object(ka, "fire", fire), \
                mock.patch.object(ka, "tmux_has", lambda name: bool(launched)):
            r, st = self.start()
        self.assertEqual(r, "failed")
        sid = self.gamma()["manager_session"]
        self.assertTrue(sid)
        self.assertIsNone(store.get_driven_session(self.conn, sid)["ended_at"])
        self.assertIn("kept on the project", st["handled"]["2026-10-29T22:00"]["error"])
        ka.fail_stop.assert_called_once()

    def test_no_reply_is_an_error_but_the_session_stays(self):
        with mock.patch.object(ka, "verify_reply", lambda path, since: None):
            r, st = self.start()
        self.assertEqual(st["handled"]["2026-10-29T22:00"]["result"], "no-reply-within-timeout")
        self.assertIsNotNone(self.gamma()["manager_session"])
        self.assertIn("did not reply", ka.fail_stop.call_args[0][0])

    def test_a_dry_run_creates_nothing(self):
        r, st = self.start(args=DryArgs())
        self.assertEqual(self.launches, [])
        self.assertIsNone(self.gamma()["manager_session"])
        self.assertEqual(st["handled"]["2026-10-29T22:00"]["result"], "dry-run")
        self.assertTrue(any(ln.startswith("WOULD CREATE (dry-run): project 'gamma'") for ln in self.logs))
        self.assertEqual(self.run_log(), [])

    def test_a_project_without_path_is_an_error(self):
        self.conn.execute("UPDATE projects SET path=NULL WHERE name='gamma'")
        self.conn.commit()
        r, st = self.start()
        self.assertEqual(r, "failed")
        self.assertIn("has no path", st["handled"]["2026-10-29T22:00"]["error"])


class DryRunSecondProject(unittest.TestCase):
    """The S4 'done when' check: in testenv (--arm off) a second test project ranked first with a ready
    stage is picked and its session would be continued; the per-project message has the rules inline."""

    def setUp(self):
        testenv.fresh_db(self)
        self.addCleanup(testenv.unpause)
        conn = store.connect()
        self.addCleanup(conn.close)
        self.dir = tempfile.mkdtemp(prefix="afclaude-pick-")
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        store.add_project(conn, "AFClaude", path=ka.HERE)
        store.update_project(conn, "AFClaude", manager_session=SID_A)
        other = os.path.join(self.dir, "second")
        os.makedirs(other)
        store.add_project(conn, "second", "a test project", other, rank=1)
        store.update_project(conn, "second", manager_session=SID_B)
        store.add_task(conn, "do it", project="second")
        conn.commit()
        for n in ("STATE_FILE", "DEFER_FILE"):
            p = mock.patch.object(ka, n, os.path.join(self.dir, n))
            p.start()
            self.addCleanup(p.stop)
        self.transcript = os.path.join(self.dir, "b.jsonl")
        with open(self.transcript, "w") as fh:
            fh.write(json.dumps({"type": "user", "timestamp": "2026-10-29T20:00:00Z", "cwd": other}) + "\n")

    def test_it_picks_the_second_project_and_would_continue_it(self):
        logs = []
        with mock.patch.object(ka, "log", logs.append), mock.patch.object(ka, "progress_note"), \
                mock.patch.object(ka, "db_paused", lambda what: False), \
                mock.patch.object(ka, "preflight", lambda sid: (True, [], "send-keys")), \
                mock.patch.object(ka, "running_session", lambda now, st=None: None), \
                mock.patch.object(ka, "transcript_path", lambda sid: self.transcript if sid == SID_B else None), \
                mock.patch.object(ka, "usage_cache_checked", lambda: {}), \
                mock.patch.object(ka, "fire") as fire:
            st = {"handled": {}, "fires": {}}
            ka.handle_fire(ka.start_session(), {"uuid": "k", "timestamp": NOW, "budget": "b", "pick": True},
                           "window start, test", st, DryArgs())
        fire.assert_not_called()
        self.assertEqual(ka.start_session(), SID_B)                 # rank 1 is the anchor too
        rec = st["handled"]["k"]
        self.assertEqual((rec["result"], rec["session"], rec["project"]), ("dry-run", SID_B, "second"))
        would = next(ln for ln in logs if ln.startswith("WOULD FIRE"))
        self.assertIn(f"--session {SID_B}", would)
        self.assertIn("This run is for the project second.", would)
        self.assertIn(os.path.join(self.dir, "second", "PROGRESS.md"), would)
        self.assertNotIn(ka.load_prompt("rules_pointer")[:40], would)
        self.assertNotIn("AFClaude-repo", would.split("plan=send-keys", 1)[1].split("This run", 1)[0])


class Prompts(unittest.TestCase):
    """The tmux line budget: every message type to another project's task-manager (the case with the most
    text: its standing rules come by a command, not inline) measured against TMUX_LINE_MAX with a long
    install path and long variable parts, and it keeps a real margin: the limit used to be met within
    ~100 bytes, so one more prompt line or a longer path failed a start (an alert and a pause)."""
    MARGIN = 2000
    OTHER = "/srv/another-project"
    LONG_REPO = "/" + "r" * 119                                  # a 120-character install path
    PACE = "This run is for the project " + "x" * 64 + ". " + "PACE " * 120

    def messages(self, repo_dir):
        """One worst-case message per kind session_message types for a manager session (not hooked)."""
        tv = {"hooked": False, "repo": self.OTHER, "progress": "/p/PROGRESS.md"}
        sm = ka.session_message
        with mock.patch.object(ka.host, "repo_dir", lambda: repo_dir):
            return {
                "continue": sm("continue", reason="window start, " + "r" * 300, insert=self.PACE, **tv),
                "fillup": sm("fillup", reason="x" * 300, remaining="12.5", reset="00:00 CEST", insert=self.PACE, **tv),
                "last_mile": sm("last_mile", reason="x" * 300, **WORST_FINISH, insert=WORST_LAST_STRETCH_PACE + self.PACE, **tv),
                "manager_first_start": sm("manager_first_start", project="x" * 64, path=self.OTHER, desc="d" * 600,
                                          insert=self.PACE, **tv),
                "compact_after": sm("compact_after", resume="H" * 6000, hooked=False, repo=self.OTHER),
                "compact_after_waiting": sm("compact_after_waiting", resume="H" * 6000, hooked=False, repo=self.OTHER),
                "compact_after_run": sm("compact_after_run", resume="H" * 6000, threshold="150000", started="00:00",
                                        reason="x" * 300, budget="budget " * 10, pace=self.PACE, hooked=False,
                                        repo=self.OTHER),
                "compact_after_chat_run": sm("compact_after_chat_run", resume="H" * 6000, threshold="150000",
                                             started="00:00", reason="x" * 300, pace=self.PACE, hooked=False,
                                             repo=self.OTHER),
                "inbox_now": sm("inbox_now", at="x", id="1", notes="n", text="t" * 1000, hooked=False, repo=self.OTHER)}

    def test_every_message_type_keeps_a_margin_with_a_long_install_path(self):
        for repo_dir in ("/srv/afclaude", self.LONG_REPO):
            for kind, msg in self.messages(repo_dir).items():
                with self.subTest(kind=kind, path=len(repo_dir)):
                    self.assertLessEqual(len(msg.encode()) + self.MARGIN, TMUX_LINE_MAX)

    def test_after_a_clear_a_live_size_hand_off_fits_or_is_cut_with_a_pointer(self):
        # compact_after / compact_after_run carry the hand-off (store.HANDOFF_MAX: 12,000 characters of JSON) and
        # up to 3,000 characters of notes: the hand-off gets the room the message leaves, the notes what is left
        body = {"summary": "s " * 900, "next_steps": [f"step {i} " + "word " * 94 for i in range(14)],
                "lessons": [f"lesson {i} " + "word " * 94 for i in range(4)], "notes": "n " * 500}
        h = {"id": 1, "created_at": "2026-12-22", "body": body}
        self.assertGreaterEqual(len(json.dumps(body)), 11000)
        for repo_dir in ("/srv/afclaude", self.LONG_REPO):
            for hooked, repo in ((True, repo_dir), (False, self.OTHER)):
                for kind in ("compact_after", "compact_after_waiting", "compact_after_run", "compact_after_chat_run"):
                    def build(resume, notes, kind=kind, hooked=hooked, repo=repo):
                        if kind in ("compact_after", "compact_after_waiting"):
                            return ka.session_message(kind, repo=repo, hooked=hooked, resume=ka.with_notes(resume, notes))
                        budget = {"budget": "budget " * 10} if kind == "compact_after_run" else {}
                        return ka.session_message(kind, repo=repo, hooked=hooked, resume=resume, insert=notes,
                                                  threshold="150000", started="00:00", reason="x" * 300,
                                                  pace=self.PACE, **budget)
                    with self.subTest(kind=kind, hooked=hooked, path=len(repo_dir)), \
                            mock.patch.object(ka.host, "repo_dir", lambda: repo_dir):
                        room = ka.after_clear_room(build, "/p/PROGRESS.md", "mid-run")
                        self.assertGreaterEqual(room, 10000)
                        hand = store.render_handoff(h, room, "python3 /x/tasks.py handoff show --session S")
                        self.assertLessEqual(len(hand.encode()), room)
                        resume = ka.load_prompt("compact_resume").format(
                            handoff=hand, progress="/p/PROGRESS.md", tasks=ka.TASKS_PY, when="x", compaction="x" * 100)
                        msg = build(resume, None)
                        notes = "n" * ka.notes_room(build, resume)             # the notes fill the room exactly
                        self.assertEqual(len(build(resume, notes).encode()), TMUX_LINE_MAX)
                        self.assertLessEqual(len(msg.encode()) + ka.AFTER_CLEAR_RESERVE - 100, TMUX_LINE_MAX)
                        if len(store.render_handoff(h).encode()) > room:
                            self.assertIn("Part of this hand-off was cut to fit: run `python3 /x/tasks.py", hand)
                        else:
                            self.assertNotIn("was cut to fit", hand)

    def test_the_cut_loop_always_ends(self):
        # parts of 61-66 characters (just over the floor) used to come back at 66 and be cut again for ever
        import random
        rng = random.Random(7)
        for size in range(55, 75):
            for room in (150, 400, 2000):
                h = {"id": 1, "created_at": "t", "body": {"summary": "s" * size, "next_steps": ["n" * size] * 30}}
                with self.subTest(size=size, room=room):
                    try:
                        out = store.render_handoff(h, room, "python3 tasks.py handoff show")
                    except ValueError:
                        continue                                      # nothing left to cut: the designed error
                    self.assertLessEqual(len(out.encode()), room)
        def words(n):       # whitespace runs, tabs, newlines and two-byte characters: bytes are not characters
            return "".join(rng.choice("ab é\n\t  ") for _ in range(n))
        for _ in range(300):
            body = {"summary": words(rng.randint(0, 300)),
                    **{k: [words(rng.randint(1, 700)) for _ in range(rng.randint(0, 12))]
                       for k, _ in store.HANDOFF_LABELS}, "notes": words(rng.randint(0, 400))}
            h = {"id": 1, "created_at": "t", "body": body}
            room = rng.randint(100, 6000)
            try:
                out = store.render_handoff(h, room, "python3 tasks.py handoff show")
            except ValueError:
                continue
            self.assertLessEqual(len(out.encode()), room)

    def test_the_owners_words_and_the_lessons_are_cut_last(self):
        h = {"id": 1, "created_at": "t", "body": {"summary": "s", "owner_messages": ["O" * 400], "lessons": ["L" * 400],
                                                  "next_steps": ["N" * 300], "done": ["D" * 200]}}
        full = len(store.render_handoff(h).encode())
        out = store.render_handoff(h, full - 100 + 80, "python3 tasks.py handoff show")      # ~100 bytes to cut
        self.assertIn("O" * 400, out)
        self.assertIn("L" * 400, out)
        self.assertIn("[cut]", out)
        self.assertIn("run `python3 tasks.py handoff show` before going on", out)

    def test_a_hand_off_that_cannot_be_cut_to_fit_is_an_error(self):
        h = {"id": 1, "created_at": "t", "body": {"summary": "s", "next_steps": ["a step"] * 30}}
        with self.assertRaisesRegex(ValueError, "does not fit 100 bytes"):
            store.render_handoff(h, 100, "python3 tasks.py handoff show")
        with self.assertRaisesRegex(ValueError, "needs full_cmd"):
            store.render_handoff(h, 100)
        self.assertEqual(store.render_handoff(h), store.render_handoff(h, 10**6, "x"))      # fits: nothing cut

    def test_the_install_path_is_named_once_for_the_rules(self):
        # the longer the path, the more a repeated mention would cost: the rules' command is the one place
        short, long_ = self.messages("/srv/afclaude"), self.messages(self.LONG_REPO)
        grow = len(self.LONG_REPO) - len("/srv/afclaude")
        for kind in short:
            self.assertLessEqual(len(long_[kind].encode()) - len(short[kind].encode()), grow, kind)

    def test_another_projects_rules_come_by_a_command(self):
        # P3: the rules of a hook-less project are manager_project.md with its own values (here the defaults),
        # printed by the command the message names; the message keeps the guard rule
        msg = ka.session_message("continue", reason="window start, " + "r" * 300, progress="/p/PROGRESS.md",
                                 insert=self.PACE, hooked=False, repo=self.OTHER)
        self.assertIn(f"`python3 {ka.host.repo_dir()}/keepalive.py --rules-for {self.OTHER}`", msg)
        self.assertIn("Guard hooks may be disabled", msg)              # safety stays in the line
        self.assertNotIn("usage_report.py", msg)                       # manager_project.md is not in it ...
        self.assertNotIn(" ".join(ka.load_prompt("manager").split())[:60], msg)
        rules = ka.project_rules(self.OTHER)                           # ... it is in what the command prints
        self.assertIn("usage_report.py", rules)
        self.assertNotIn("tools/check_public.py", rules)               # without AFClaude's own lines
        self.assertIn(ka.load_prompt("manager").strip()[:60], rules)
        self.assertIn(ka.load_prompt("afk_rules").strip(), rules)
        self.assertIn(ka.load_prompt("guard_respect").strip(), rules)

    def test_a_failing_rules_command_prints_the_error_and_exits_without_an_alert(self):
        import io
        from contextlib import redirect_stderr
        err = io.StringIO()
        with mock.patch.object(ka, "project_rules", side_effect=RuntimeError("no database")), \
                mock.patch.object(ka, "fail_stop") as fs, redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            ka.print_project_rules(self.OTHER)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("could not be built: RuntimeError: no database", err.getvalue())
        fs.assert_not_called()

    def test_the_command_names_a_path_with_odd_whitespace_as_one_word(self):
        for path in ("/srv/my project", "/srv/a  b", "/srv/tab\there", "/srv/new\nline", "/srv/it's"):
            with self.subTest(path=path):
                cmd = ka.rules_command(path)
                self.assertEqual(" ".join(cmd.split()), cmd)               # the flat join leaves it as it is
                words = subprocess.run(["bash", "-c", "printf '%s\\0' " + cmd.split("--rules-for ", 1)[1]],
                                       capture_output=True, text=True).stdout.split("\0")
                self.assertEqual(words[0], path)

    def test_the_preview_fills_the_rules_command(self):
        import prompts
        self.assertEqual(prompts.preview_system(self.OTHER, {}, {"rules_command"})["rules_command"],
                         ka.rules_command(self.OTHER))

    def test_the_rules_command_prints_the_rules(self):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            ka.print_project_rules(self.OTHER)
        self.assertEqual(out.getvalue(), ka.project_rules(self.OTHER) + "\n")
        self.assertIn("\n", ka.project_rules(self.OTHER))              # newlines kept: not a tmux line

    def test_a_last_stretch_first_start_leaves_room_for_a_description(self):
        # D-368/D-389: the run-pace part of a first start is at its longest with the last-stretch text (in
        # place of run_pace.md) and the chain (keepalive.run_pace_text); a long description still fits
        pace = " ".join([ka.load_prompt("run_last_stretch").format(target="99", aim_min="15", pace=WORST_LAST_STRETCH_PACE, **WORST_FINISH),
                         ka.load_prompt("run_chain").format(next="00:00 CET", until="00:00 CET")])
        first = ka.session_message("manager_first_start", project="x" * 64, path="/p", desc="d" * 4000,
                                   progress="/p/PROGRESS.md", insert=pace, hooked=False, repo=self.OTHER)
        self.assertLessEqual(len(first.encode()) + self.MARGIN, TMUX_LINE_MAX)


class FirstStartDescription(Base):
    """D-374: a project description is saved whatever its length; the first start inlines it when the line
    fits and otherwise says it is too long and names the command that prints it in full (D-235: no cut)."""

    def msg(self, desc, name="gamma", insert=None, path=None):
        path = path or store.get_project(self.conn, name)["path"]
        return ka.first_start_message(name, path, desc, ka.run_pace_text("", {}, NOW, None) if insert is None else insert)

    def worst_pace(self):
        return " ".join([ka.load_prompt("run_last_stretch").format(target="99", aim_min="15", pace=WORST_LAST_STRETCH_PACE, **WORST_FINISH),
                         ka.load_prompt("run_chain").format(next="00:00 CEST", until="00:00 CEST")])

    def test_a_long_description_is_saved(self):
        actions.perform(self.conn, "project.edit", {"project": "gamma", "description": "d" * 5000},
                        actor="owner", via="cli")
        self.assertEqual(len(store.get_project(self.conn, "gamma")["description"]), 5000)
        actions.perform(self.conn, "project.add", {"name": "delta", "description": "d" * 5000,
                                                   "path": store.get_project(self.conn, "gamma")["path"] + "/d"},
                        actor="owner", via="cli")

    def test_a_short_description_is_inlined(self):
        m = self.msg("Build the thing, then ship it.", insert=self.worst_pace())
        self.assertIn("Build the thing, then ship it.", m)
        self.assertNotIn("project show", m)

    def test_a_long_description_goes_by_reference(self):
        desc = "goal " * 4000      # the rules go by a command, so the line has ~12 k bytes of room for a description
        m = self.msg(desc, insert=self.worst_pace())
        self.assertLess(len(m.encode()), TMUX_LINE_MAX)
        self.assertNotIn(desc[:200], m)
        self.assertIn("too long for this line (20000 bytes)", m)
        self.assertIn(f"python3 {ka.host.repo_dir()}/tasks.py project show gamma", m)
        # a description just over the line is referenced, one just under is inlined whole
        base = len(self.msg("", insert=self.worst_pace()).encode())
        room = TMUX_LINE_MAX - base
        fits = "d" * (room - 1)
        self.assertIn(fits, self.msg(fits, insert=self.worst_pace()))
        self.assertIn("project show", self.msg("d" * (room + 1), insert=self.worst_pace()))

    def test_the_reference_fits_the_worst_case(self):
        # bytes, not characters; the worst pace text, a 40-character name, an install directory of a usual length
        with mock.patch.object(ka.host, "repo_dir", lambda: "/srv/afclaude"):
            m = self.msg("é" * 8000, name="x" * 40, insert=self.worst_pace(), path="/srv/another-project")
        self.assertIn("16000 bytes", m)
        self.assertLessEqual(len(m.encode()), TMUX_LINE_MAX)

    def test_the_launch_refuses_a_line_that_is_over_even_by_reference(self):
        g = store.get_project(self.conn, "gamma")
        proj = {"name": "gamma", "path": g["path"], "project_id": g["id"]}
        with self.assertRaisesRegex(ValueError, "even with the description passed by reference"):
            ka.create_task_manager(proj, arm=False, insert="p" * TMUX_LINE_MAX)
        self.assertFalse(store.get_project(self.conn, "gamma")["manager_session"])

    def test_the_cli_prints_the_description_in_full(self):
        import io
        from contextlib import redirect_stdout
        import tasks
        store.update_project(self.conn, "gamma", description="d" * 5000)
        self.conn.commit()
        out = io.StringIO()
        with redirect_stdout(out):
            tasks.run_project(self.conn, tasks.parser().parse_args(["project", "show", "gamma"]))
        self.assertIn("d" * 5000, out.getvalue())


class Plumbing(Base):
    def test_a_deferred_entry_of_another_session_is_left_alone(self):
        key = "2026-10-29T22:00"
        with mock.patch.object(ka.schedule, "in_window", lambda now: True), \
                mock.patch.object(ka.schedule, "start_key", lambda now: key):
            ka.defer_window_start(key, SID_A, NOW + timedelta(hours=1), "r")
            self.assertIsNone(ka.deferred_plan(SID_B, NOW, {"handled": {}}))
            self.assertIn(key, ka.load_deferred())                  # beta's plan step does not drop alpha's
            self.assertEqual(ka.deferred_plan(SID_A, NOW, {"handled": {}})[0], key)

    def test_a_deferred_entry_follows_a_clear(self):
        # review S3 (D-328): an entry stored under the pre-/clear id is the new id's; another
        # session's stays another's
        key = "2026-10-29T22:00"
        new = "aaaaaaaa-0000-4000-8000-0000000000ff"
        st = {"handled": {}, "cleared": {SID_A: {"to": new, "at": NOW.isoformat()}}}
        ka.save_state(st)
        with mock.patch.object(ka.schedule, "in_window", lambda now: True), \
                mock.patch.object(ka.schedule, "start_key", lambda now: key):
            ka.defer_window_start(key, SID_A, NOW + timedelta(hours=1), "r")
            self.assertEqual(ka.deferred_plan(new, NOW, st)[0], key)
            self.assertEqual(ka.pending_deferral(new, NOW), NOW + timedelta(hours=1))
            self.assertIsNone(ka.deferred_plan(SID_B, NOW, st))
            self.assertIsNone(ka.pending_deferral(SID_B, NOW))

    def test_run_active_counts_only_its_own_sessions_fires(self):
        st = {"handled": {"k": {"at": NOW.isoformat(), "result": "continued-in-place", "session": SID_A}}}
        with mock.patch.object(ka, "transcript_path", lambda sid: None):
            self.assertIsNone(ka.run_active(SID_B, NOW, st))
        path = os.path.join(self.dir, "a.jsonl")
        with open(path, "w") as fh:
            fh.write("{}\n")
        with mock.patch.object(ka, "transcript_path", lambda sid: path), \
                mock.patch.object(ka, "last_message", lambda p: {}):
            now = datetime.now(UTC)
            st["handled"]["k"]["at"] = now.isoformat()
            self.assertEqual(ka.run_active(SID_A, now, st), now)
            self.assertIsNone(ka.run_active(SID_B, now, st))

    def test_running_session_is_the_registrys_running_one(self):
        with mock.patch.object(ka, "run_active", lambda sid, now, st=None: NOW if sid == SID_B else None):
            self.assertEqual(RUNNING(NOW, {}), SID_B)
        with mock.patch.object(ka, "run_active", lambda sid, now, st=None: None):
            self.assertIsNone(RUNNING(NOW, {}))

    def test_project_edit_allows_several_task_managers(self):
        actions.perform(self.conn, "project.edit", {"project": "gamma",
                                                    "manager_session": "cccccccc-0000-4000-8000-000000000003"},
                        actor="cli", via="cli")
        self.assertEqual(len(store.manager_sessions(self.conn)), 3)

    def test_run_log_add_checks_its_decision(self):
        with self.assertRaisesRegex(ValueError, "unknown run_log decision"):
            actions.run_log_add(self.conn, "keepalive", "NOPE", "x", actor="keepalive", via="runner")
        actions.run_log_add(self.conn, "keepalive", "HOLD", "x", actor="keepalive", via="runner")
        self.assertEqual(self.run_log(), [("HOLD", None, "x")])


if __name__ == "__main__":
    unittest.main()
