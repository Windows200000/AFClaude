#!/usr/bin/env python3
"""Offline tests for dispatcher.py: temp DB, fixture transcripts, and stubs on
PATH for ka_resume.sh, claude and tmux (so no real session or tmux session is
ever started, resumed or killed)."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import dispatcher as dp  # noqa: E402
import usage_split  # noqa: E402
import keepalive as ka  # noqa: E402
import stalled  # noqa: E402
import store  # noqa: E402
import pacing as budget  # noqa: E402
import afclaude_config  # noqa: E402
import host  # noqa: E402
import rc_continue  # noqa: E402

_CFG_DIR = tempfile.TemporaryDirectory()


_OLD_BUDGET = (budget.SAMPLES_FILE, budget.FIRE_FILES)


def setUpModule():
    # these tests use linear-rule usage numbers; BudgetModel below checks the budget model.
    # Hermetic: no real samples (the last mile's ratio is the default).
    testenv.setcfg(usage_model="linear")
    budget.SAMPLES_FILE = os.path.join(_CFG_DIR.name, "no_samples.jsonl")
    budget.FIRE_FILES = []


def tearDownModule():
    testenv.clear_settings()
    budget.SAMPLES_FILE, budget.FIRE_FILES = _OLD_BUDGET
    _CFG_DIR.cleanup()

UTC = timezone.utc
NOW = datetime(2026, 9, 29, 23, 0, tzinfo=UTC)          # 01:00 Berlin, inside the window
DAY = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)          # 14:00 Berlin, outside
WEEK_RESET = datetime(2026, 10, 1, 17, 0, tzinfo=UTC)


def sid(n):
    return f"{n:08x}-0000-4000-8000-000000000000"      # distinct first 8 = distinct tmux names


def usage(session=10.0, weekly=20.0):
    return {"fetched_at": NOW, "session": {"percent": session, "resets_at": NOW + timedelta(hours=3)},
            "weekly": {"percent": weekly, "resets_at": WEEK_RESET}}


def Z(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def user(u, ts, cwd):
    return {"type": "user", "uuid": u, "timestamp": Z(ts), "cwd": cwd, "isSidechain": False,
            "message": {"role": "user", "content": "do things"}}


def reply(u, ts, cwd, stop="end_turn", model="claude-opus-5-5"):
    return {"type": "assistant", "uuid": u, "timestamp": Z(ts), "cwd": cwd, "isSidechain": False,
            "message": {"role": "assistant", "model": model, "stop_reason": stop,
                        "content": [{"type": "text", "text": "ok"}]}}


def stall(u, ts, cwd, reset="9pm"):
    return {"type": "assistant", "uuid": u, "timestamp": Z(ts), "cwd": cwd, "isSidechain": False,
            "isApiErrorMessage": True, "error": "rate_limit",
            "message": {"role": "assistant", "model": "<synthetic>",
                        "content": [{"type": "text", "text": f"You've hit your session limit · resets {reset} (UTC)"}]}}


def tname(s):
    """A test session's stored tmux name (3b S2: readable, never computed by the code under test)."""
    return f"afc-t-{s[:8]}"


STUB_CLAUDE = """#!/bin/sh
echo "$@" >> {calls}
case "$*" in *agents*) echo '[]';; esac
exit 0
"""
STUB_TMUX = """#!/bin/sh
# alive.txt holds the names of the fake tmux sessions that exist; a name in alive.txt.stuck
# survives kill-session (exit 1), one in alive.txt.nocli is killed but tmux still exits 1 with
# "no current client" (as rename-session did in the 2026-10-22 05:16 incident)
echo "$@" >> {calls}
name=$(echo "$3" | sed 's/^=//')
case "$1" in
  has-session) grep -qx "$name" {alive} 2>/dev/null; exit $?;;
  kill-session)
    if grep -qx "$name" {alive}.stuck 2>/dev/null; then echo "can't kill $name" >&2; exit 1; fi
    grep -vx "$name" {alive} > {alive}.tmp; mv {alive}.tmp {alive}
    if grep -qx "$name" {alive}.nocli 2>/dev/null; then echo "no current client" >&2; exit 1; fi
    exit 0;;
esac
exit 1
"""
STUB_RESUME = """#!/bin/sh
printf '%s\\n' "$*" >> {calls}
[ -e {fail} ] && {{ echo "boom" >&2; exit 3; }}
T=""
while [ $# -gt 0 ]; do [ "$1" = --tmux ] && T="$2"; shift; done
[ -n "$T" ] || {{ echo "need --tmux" >&2; exit 2; }}
grep -qx "$T" {alive} 2>/dev/null && {{ echo "sent-keys $T"; exit 0; }}
echo "$T" >> {alive}
echo "started $T"
"""


class FinishingTaskOf(unittest.TestCase):
    """D-394: a finishing stage still belongs to its session for the D-204 guard (task_of)."""

    def test_task_of_sees_a_finishing_stage(self):
        with tempfile.TemporaryDirectory() as d:
            conn = store.connect(os.path.join(d, "t.db"), create=True)
            try:
                t = store.add_task(conn, "x", project="/p")["id"]
                store.start_task(conn, t, "sess-1")
                store.finishing_task(conn, t, "a night")
                self.assertEqual(dp.task_of(conn, "sess-1")["id"], t)
                self.assertIsNone(dp.task_of(conn, "sess-2"))
            finally:
                conn.close()


class Base(unittest.TestCase):
    def setUp(self):
        testenv.unpause()            # a failure in an earlier test paused automation (D-234/D-235)
        self.addCleanup(testenv.unpause)
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.proj = os.path.join(d, "projects")
        os.makedirs(os.path.join(self.proj, "-work"))
        self.work = os.path.join(d, "work")
        os.makedirs(self.work)
        self.bindir = os.path.join(d, "bin")
        os.makedirs(self.bindir)
        self.calls = {k: os.path.join(d, f"{k}.calls") for k in ("claude", "tmux", "resume")}
        self.alive = os.path.join(d, "alive.txt")
        open(self.alive, "w").close()
        self.failfile = os.path.join(d, "FAIL")
        for name, body in (("claude", STUB_CLAUDE.format(calls=self.calls["claude"])),
                           ("tmux", STUB_TMUX.format(calls=self.calls["tmux"], alive=self.alive)),
                           ("ka_resume.sh", STUB_RESUME.format(calls=self.calls["resume"], alive=self.alive,
                                                               fail=self.failfile))):
            p = os.path.join(self.bindir, name)
            with open(p, "w") as fh:
                fh.write(body)
            os.chmod(p, 0o755)
        self.saved = {"PATH": os.environ["PATH"], "ka": (ka.PROJECTS_DIR, ka.KA_RESUME, dict(ka.SCRUBBED_ENV),
                                                         ka.TAKE_OVER_IDLE, ka.IGNORE_WINDOW),
                      "dp": (dp.DATA_DIR, dp.STATE_FILE, dp.LOG_FILE, dp.LOCK_FILE, dp.CONFIG_FILE),
                      "own": stalled.OWN_LIST, "alert": ka.alert}
        self.alerts, self.logs = [], []
        # the owner's folders lie in the temp dir: one under a path named like AFClaude's own must not make them its own
        own = mock.patch.object(stalled, "OWN_CWD_MARKERS", tuple(m for m in stalled.OWN_CWD_MARKERS if m not in d))
        own.start()
        self.addCleanup(own.stop)
        self.saved["log"] = dp.log
        dp.log = self.logs.append                                    # quiet; tests read self.logs
        ka.alert = lambda subject, body="": self.alerts.append(subject)   # never ALERTS.md / a push
        os.environ["PATH"] = self.bindir + ":" + os.environ["PATH"]
        ka.PROJECTS_DIR = self.proj
        ka.KA_RESUME = os.path.join(self.bindir, "ka_resume.sh")
        ka.SCRUBBED_ENV["PATH"] = self.bindir + ":" + ka.SCRUBBED_ENV["PATH"]
        data = os.path.join(d, "data")
        dp.DATA_DIR, dp.STATE_FILE, dp.LOG_FILE = data, os.path.join(data, "st.json"), os.path.join(data, "d.log")
        dp.LOCK_FILE, dp.CONFIG_FILE = os.path.join(data, ".lock"), os.path.join(data, "cfg.json")
        self.own = stalled.OWN_LIST = os.path.join(d, "own_sessions.txt")
        self.db = testenv.fresh_db(self)       # the keep-alive's own reads (tmux_name) see the same DB
        self.conn = store.connect(self.db)
        self.cfg = dp.load_config(os.path.join(d, "none.json"), {"take_over_idle": False})
        self.st = dp.load_state()

    def tearDown(self):
        self.conn.close()
        os.environ["PATH"] = self.saved["PATH"]
        (ka.PROJECTS_DIR, ka.KA_RESUME, env, ka.TAKE_OVER_IDLE, ka.IGNORE_WINDOW) = self.saved["ka"]
        ka.SCRUBBED_ENV.clear()
        ka.SCRUBBED_ENV.update(env)
        (dp.DATA_DIR, dp.STATE_FILE, dp.LOG_FILE, dp.LOCK_FILE, dp.CONFIG_FILE) = self.saved["dp"]
        stalled.OWN_LIST = self.saved["own"]
        ka.alert = self.saved["alert"]
        dp.log = self.saved["log"]
        self.tmp.cleanup()

    # -- fixtures
    def transcript(self, s, entries):
        with open(os.path.join(self.proj, "-work", f"{s}.jsonl"), "w") as fh:
            for e in entries:
                fh.write(json.dumps(dict(e, sessionId=s)) + "\n")

    def stalled_session(self, s, prefix="", shared=(), extra_ts=None):
        t0 = datetime(2026, 9, 29, 17, 0, tzinfo=UTC)
        base = list(shared) or [user(f"{prefix}u1", t0, self.work),
                                reply(f"{prefix}a1", t0 + timedelta(minutes=5), self.work, model="claude-sonnet-test")]
        own = [user(f"{prefix}u2", extra_ts or t0 + timedelta(minutes=30), self.work),
               stall(f"{prefix}s", (extra_ts or t0 + timedelta(minutes=30)) + timedelta(minutes=1), self.work)]
        self.transcript(s, base + own)

    def scan(self):
        stalled.scan(self.conn, self.proj, self.own)

    def run_pass(self, arm=True, now=NOW, u=None, **cfg):
        self.cfg.update(cfg)
        return dp.run_pass(self.conn, self.cfg, self.st, now, arm, usage_getter=lambda n: u or usage())

    def resume_calls(self):
        if not os.path.exists(self.calls["resume"]):
            return []
        with open(self.calls["resume"]) as fh:
            return [ln.split() for ln in fh.read().splitlines() if ln]

    def resumed_sessions(self):
        return [c[c.index("--session") + 1] for c in self.resume_calls()]

    def project(self, name, rank=None, manager=None):
        path = os.path.join(self.d, name)
        os.makedirs(path, exist_ok=True)
        p = store.add_project(self.conn, name, path=path, rank=rank)
        if manager:
            p = store.update_project(self.conn, name, manager_session=manager)
        return p


class Stalled(Base):
    def test_approved_undecided_ignored(self):
        for n in (1, 2, 3):
            self.stalled_session(sid(n), prefix=f"x{n}")
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        store.decide_session(self.conn, sid(3), "ignore")
        rep = self.run_pass()
        self.assertEqual(self.resumed_sessions(), [sid(1)])
        call = self.resume_calls()[0]
        self.assertNotIn("--new", call)
        msg = " ".join(call)
        self.assertIn("The user asked AFClaude to continue", msg)   # continue_foreign.md: the user's session
        self.assertIn("Guard hooks", msg)
        self.assertNotIn("TASK-MANAGER", msg)                     # neutral: no manager rules
        self.assertEqual(call[call.index("--model") + 1], "claude-sonnet-test")   # its own model
        typed = self.conn.execute("SELECT driver, prompt, category, actor, text_sha256 FROM typed_messages "
                                  "WHERE session_id=?", (sid(1),)).fetchall()                # usage split S2
        self.assertEqual([tuple(r)[:4] for r in typed], [("auto", "continue_foreign", "continue", "runner:dispatcher")])
        sent = " ".join(call[call.index("--message") + 1:call.index("--cwd")])   # (the fake log splits on spaces)
        self.assertEqual(typed[0][4], usage_split.text_hash(sent))
        skips = "\n".join(rep["skip"])
        self.assertIn(f"{sid(2)[:8]}: undecided", skips)
        self.assertIn(f"{sid(3)[:8]}: ignored", skips)
        self.assertEqual(self.st["sessions"][sid(1)]["status"], "running")
        # the same stall is never continued twice
        rep = self.run_pass()
        self.assertEqual(len(self.resume_calls()), 1)
        self.assertTrue(any("already continued" in s for s in rep["skip"]))

    def test_continue_stores_a_readable_name_first(self):
        """3b S2: the continue chooses the session's tmux name (afc-stall-<title>-<id4>), stores its
        driven_sessions row before ka_resume.sh runs, and passes it as --tmux; the Remote Control
        name stays the owner's title. The next continue of the session keeps that name."""
        self.stalled_session(sid(1))
        self.scan()
        conn = store.connect(self.db)
        with store.transaction(conn):
            conn.execute("UPDATE sessions SET title='Fix the Überweisung bug' WHERE session_id=?", (sid(1),))
        conn.close()
        store.decide_session(self.conn, sid(1), "continue")
        self.run_pass()
        call = self.resume_calls()[0]
        self.assertEqual(call[call.index("--tmux") + 1], "afc-stall-fix-the-uberweisung-bug-0000")
        self.assertEqual(" ".join(call[call.index("--name") + 1:call.index("--name") + 5]), "Fix the Überweisung bug")
        row = store.get_driven_session(self.conn, sid(1))
        self.assertEqual((row["kind"], row["tmux"], row["ended_at"]), ("stall", "afc-stall-fix-the-uberweisung-bug-0000",
                                                                       None))
        self.assertEqual(self.st["sessions"][sid(1)]["tmux"], row["tmux"])
        audit = self.conn.execute("SELECT actor, action FROM audit_log WHERE target_id=?", (sid(1),)).fetchall()
        self.assertIn(("runner:dispatcher", "driven.set"), [tuple(a) for a in audit])
        self.assertEqual(ka.claim_tmux(sid(1), "stall", title="another title", conn=self.conn), row["tmux"])

    def test_a_taken_name_gets_a_suffix(self):
        """3b S2: a name another live row holds, or a running tmux session has: -2; a live stall row
        whose tmux session is gone gives its name up (ended)."""
        self.stalled_session(sid(1))
        self.scan()
        testenv.tmux_row(sid(8), "afc-stall-0000", kind="stall")             # live, its tmux runs
        with open(self.alive, "a") as fh:
            fh.write("afc-stall-0000\nafc-stall-0000-2\n")                 # and one tmux session without a row
        self.assertEqual(ka.claim_tmux(sid(1), "stall", conn=self.conn), "afc-stall-0000-3")
        open(self.alive, "w").close()                                      # all gone
        conn = store.connect(self.db)
        with store.transaction(conn):
            conn.execute("DELETE FROM driven_sessions WHERE session_id=?", (sid(1),))
        conn.close()
        self.assertEqual(ka.claim_tmux(sid(1), "stall", conn=self.conn), "afc-stall-0000")
        self.assertIsNotNone(store.get_driven_session(self.conn, sid(8))["ended_at"])

    def test_dry_run_stores_no_name(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        rep = self.run_pass(arm=False)
        self.assertEqual(rep["continue"][0]["tmux"], "afc-stall-0000")
        self.assertIsNone(store.get_driven_session(self.conn, sid(1)))

    def test_remote_control_follows_the_continue_setting(self):
        """D-269: a continue uses the "continue" category's Remote Control setting, not another's."""
        self.stalled_session(sid(1), prefix="x1")
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        for key in ("remote_control_task_manager", "remote_control_continue"):
            self.addCleanup(testenv.set_setting, key, None)
        testenv.set_setting("remote_control_task_manager", False)
        self.run_pass()
        self.assertNotIn("--no-remote-control", self.resume_calls()[0])
        testenv.set_setting("remote_control_continue", False)
        self.stalled_session(sid(2), prefix="x2")
        self.scan()
        store.decide_session(self.conn, sid(2), "continue")
        self.run_pass()
        self.assertEqual(self.resumed_sessions(), [sid(1), sid(2)])
        self.assertIn("--no-remote-control", self.resume_calls()[1])

    def test_waits_for_the_reset_then_continues_any_time(self):
        """D-206: an approved stall continues right at its reset (+ grace) at any time of day."""
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        rep = self.run_pass(now=datetime(2026, 9, 29, 20, 0, tzinfo=UTC))   # before the 21:00 UTC reset
        self.assertTrue(any("WAIT_RESET" in s for s in rep["skip"]))
        rep = self.run_pass(now=datetime(2026, 9, 29, 21, 1, tzinfo=UTC))   # inside the 90 s grace
        self.assertTrue(any("WAIT_RESET" in s for s in rep["skip"]))
        self.assertEqual(self.resume_calls(), [])
        rep = self.run_pass(now=datetime(2026, 9, 29, 21, 2, tzinfo=UTC))   # 23:02 Berlin
        self.assertEqual(self.resumed_sessions(), [sid(1)])
        self.assertIn("D-206", rep["continue"][0]["reason"])

    def test_outside_the_window_without_budget_gate(self):
        """D-206: no night window, no AFClaude budget/pacing gate, no session-usage stop, no cap."""
        for n in (1, 2, 3):
            self.stalled_session(sid(n), prefix=f"x{n}")
        self.scan()
        for n in (1, 2, 3):
            store.decide_session(self.conn, sid(n), "continue")
        rep = self.run_pass(now=DAY + timedelta(days=1), u=usage(session=90, weekly=80))   # 14:00 Berlin
        self.assertEqual(sorted(self.resumed_sessions()), [sid(1), sid(2), sid(3)])
        self.assertEqual(len(rep["continue"]), 3)
        self.assertNotIn("start", rep)

    def test_live_limit_still_on_waits(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        u = usage(session=100)                                         # resets NOW + 3 h
        rep = self.run_pass(u=u)
        self.assertEqual(self.resume_calls(), [])
        self.assertTrue(any("live usage still shows session limit 100%" in s for s in rep["skip"]))

    def test_task_managers_and_driven_sessions_are_never_continued(self):
        """3b S3: the exclusions come from the registry and driven_sessions, not from a setting or a scan
        of running watchers; a stall row (what the dispatcher itself continues) is not one."""
        self.project("p1", manager=sid(1))                          # a registered task-manager
        store.upsert_driven_session(self.conn, sid(2), kind="review")
        store.upsert_driven_session(self.conn, sid(3), kind="stall")
        self.conn.commit()
        for n in (1, 2, 3):
            self.stalled_session(sid(n), prefix=f"x{n}")            # no forks of each other
        self.scan()
        for n in (1, 2, 3):
            store.decide_session(self.conn, sid(n), "continue")
        ex = dp.excluded_sessions(self.cfg, self.conn)
        self.assertIn("task-manager of the project 'p1'", ex[sid(1)])
        self.assertIn("review", ex[sid(2)])
        self.assertNotIn(sid(3), ex)
        rep = self.run_pass()
        self.assertEqual(self.resumed_sessions(), [sid(3)], rep["skip"])
        self.assertTrue(any("p1" in s for s in rep["skip"]) and any("driven session (review)" in s for s in rep["skip"]))

    def test_a_retired_keepalive_sessions_key_is_accepted_quietly(self):
        path = os.path.join(self.d, "old.json")
        with open(path, "w") as fh:
            json.dump({"keepalive_sessions": [sid(1)], "exclude_sessions": [sid(2)]}, fh)
        cfg = dp.load_config(path)
        self.assertEqual(cfg["exclude_sessions"], [sid(2)])
        self.assertNotIn("keepalive_sessions", cfg)
        self.assertFalse(any("ignored" in x for x in self.logs), self.logs)


class Forks(Base):
    def fork_pair(self):
        t0 = datetime(2026, 9, 29, 17, 0, tzinfo=UTC)
        shared = [user("f-u1", t0, self.work), reply("f-a1", t0 + timedelta(minutes=5), self.work)]
        self.stalled_session(sid(1), prefix="one", shared=shared, extra_ts=t0 + timedelta(minutes=20))
        self.stalled_session(sid(2), prefix="two", shared=shared, extra_ts=t0 + timedelta(minutes=40))
        self.stalled_session(sid(3), prefix="other")                # unrelated
        self.scan()

    def test_family_detection(self):
        self.fork_pair()
        fams = dp.fork_families(self.conn)
        self.assertEqual(fams[sid(1)], [sid(1), sid(2)])
        self.assertNotIn(sid(3), fams)

    def test_most_recent_own_activity_wins(self):
        self.fork_pair()
        store.add_rule(self.conn, "project", self.work, "continue")
        rep = self.run_pass()
        self.assertEqual(sorted(self.resumed_sessions()), [sid(2), sid(3)])
        self.assertTrue(any(f"{sid(1)[:8]}: fork of {sid(2)[:8]}" in s for s in rep["skip"]))

    def test_explicit_decision_wins(self):
        self.fork_pair()
        store.add_rule(self.conn, "project", self.work, "continue")
        store.decide_session(self.conn, sid(1), "continue")          # one-off beats the project rule
        rep = self.run_pass()
        self.assertIn(sid(1), self.resumed_sessions())
        self.assertNotIn(sid(2), self.resumed_sessions())
        self.assertTrue(any("explicitly decided" in s for s in rep["skip"]))


class NoStarts(Base):
    """D-205: the 10-min pass starts no task sessions and no task-manager runs; D-204: AFClaude
    runs (task-managers, task sessions) are never continued at a limit reset."""
    def test_pending_tasks_are_never_started(self):
        self.project("p1")
        ts = [store.add_task(self.conn, f"t{i}", project="p1") for i in range(3)]
        for when in (NOW, DAY):
            rep = self.run_pass(now=when)
            self.assertEqual(self.resume_calls(), [])
            self.assertNotIn("start", rep)
        for t in ts:
            self.assertEqual(store.get_task(self.conn, t["id"])["status"], "pending")
        self.assertFalse(os.path.exists(self.own))
        self.assertFalse(hasattr(dp.Pass, "start_task"))

    def test_task_manager_of_a_managed_project_is_not_continued(self):
        mgr = sid(7)
        self.stalled_session(mgr)
        self.scan()
        self.project("managed", manager=mgr)
        store.add_task(self.conn, "managed stage", project="managed")
        rep = self.run_pass()                                       # undecided
        self.assertEqual(self.resume_calls(), [])
        self.assertTrue(any(f"{mgr[:8]}: skipped: task-manager of the project 'managed'" in s and "D-204" in s
                            for s in rep["skip"]), rep["skip"])
        store.decide_session(self.conn, mgr, "continue")            # even an explicit continue
        rep = self.run_pass(now=NOW + timedelta(hours=1))
        self.assertEqual(self.resume_calls(), [])
        self.assertEqual(rep["continue"], [])

    def test_managed_manager_ignored_or_kept_by_keepalive(self):
        mgr = sid(7)
        self.stalled_session(mgr)
        self.scan()
        self.project("managed", manager=mgr)
        rep = self.run_pass()                                      # a task-manager of the registry
        self.assertEqual(self.resume_calls(), [])
        self.assertTrue(any("task-manager of the project" in s for s in rep["skip"]))
        store.decide_session(self.conn, mgr, "ignore")
        rep = self.run_pass()
        self.assertEqual(self.resume_calls(), [])
        self.assertFalse(any(mgr[:8] in s for s in rep["skip"]))   # ignored: quietly left alone

    def test_task_session_is_not_continued(self):
        self.project("p1")
        t = store.add_task(self.conn, "long one", project="p1")
        s = sid(5)
        store.start_task(self.conn, t["id"], s)
        store.add_rule(self.conn, "session", s, "continue", note=f"dispatcher task #{t['id']}")
        t0 = NOW - timedelta(hours=6)
        self.transcript(s, [user("k1", t0, self.work), reply("k2", t0, self.work, stop="tool_use"),
                            stall("k3", t0 + timedelta(minutes=1), self.work, reset="9pm")])
        self.scan()
        rep = self.run_pass()
        self.assertEqual(self.resume_calls(), [])
        self.assertTrue(any(f"task #{t['id']}" in x and "D-204" in x for x in rep["skip"]), rep["skip"])
        store.finish_task(self.conn, t["id"], "ok")                 # an old tracked task session
        self.st["sessions"][s] = {"tmux": tname(s), "status": "ended", "kind": "task"}
        rep = self.run_pass()
        self.assertEqual(self.resume_calls(), [])


class Settings(Base):
    """The tunables are DB settings (D-146): load_config reads them on every pass; the file
    keeps only session ids, and a tunable left in a --config file is ignored (logged)."""
    def tearDown(self):
        testenv.setcfg(usage_model="linear")
        super().tearDown()

    def test_defaults_and_db_values(self):
        cfg = dp.load_config(os.path.join(self.d, "none.json"))
        self.assertEqual({k: cfg[k] for k in dp.SETTING_KEYS},
                         {"idle_cleanup_hours": 2.0, "finished_grace_minutes": 10.0, "verify_minutes": 15.0,
                          "take_over_idle": True})
        testenv.setcfg(usage_model="linear", cleanup_idle_hours=1, cleanup_finished_grace_minutes=3,
                       stall_verify_minutes=7, stall_take_over_idle=False)
        cfg = dp.load_config(os.path.join(self.d, "none.json"))
        self.assertEqual({k: cfg[k] for k in dp.SETTING_KEYS},
                         {"idle_cleanup_hours": 1.0, "finished_grace_minutes": 3.0, "verify_minutes": 7.0,
                          "take_over_idle": False})
        self.assertEqual(dp.load_config(os.path.join(self.d, "none.json"), {"verify_minutes": 2})["verify_minutes"],
                         2)                                          # an explicit override (tests) still wins

    def test_file_keeps_only_session_ids(self):
        p = os.path.join(self.d, "custom.json")
        with open(p, "w") as fh:
            json.dump({"exclude_sessions": [sid(9)], "verify_minutes": 1, "_comment": "x"}, fh)
        cfg = dp.load_config(p)
        self.assertEqual((cfg["exclude_sessions"], cfg["verify_minutes"]), ([sid(9)], 15.0))
        self.assertTrue(any("['verify_minutes'] ignored" in ln for ln in self.logs), self.logs)

    def test_verify_minutes_from_the_db(self):
        """The pass uses the DB value: a continue without a reply alerts after stall_verify_minutes."""
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        testenv.setcfg(usage_model="linear", stall_verify_minutes=5)
        self.cfg = dp.load_config(os.path.join(self.d, "none.json"), {"take_over_idle": False})
        self.run_pass()
        self.assertEqual(self.resumed_sessions(), [sid(1)])
        self.alerts.clear()
        self.run_pass(now=NOW + timedelta(minutes=6))
        self.assertTrue(any("did not reply within 5" in a for a in self.alerts), self.alerts)


class NoGate(Base):
    """D-206 with the budget model: an active owner, a week above the threshold, a full session
    window: none of them stops an approved stall (the windows and pacing are only for AFClaude)."""
    def setUp(self):
        super().setUp()
        testenv.setcfg(usage_model="pacing")
        self._bm = budget.minutes_since_user

    def tearDown(self):
        budget.minutes_since_user = self._bm
        testenv.setcfg(usage_model="linear")
        super().tearDown()

    def test_active_owner_does_not_postpone(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        budget.minutes_since_user = lambda now, rows=None: 2.0
        rep = self.run_pass(u=usage(session=86, weekly=95))
        self.assertEqual(self.resumed_sessions(), [sid(1)])
        self.assertNotIn("budget for this run", rep["continue"][0]["reason"])


class Cleanup(Base):
    def track(self, s, task_id=None, own_tmux=True):
        self.st["sessions"][s] = {"tmux": tname(s), "status": "running", "own_tmux": own_tmux,
                                  "task_id": task_id, "sent_at": Z(NOW - timedelta(hours=5)), "verified": True}
        testenv.tmux_row(s, tname(s), kind="stall")                  # its stored name (3b S2)
        with open(self.alive, "a") as fh:
            fh.write(tname(s) + "\n")

    def idle(self, s, minutes):
        self.transcript(s, [user(f"{s}-u", NOW - timedelta(minutes=minutes + 1), self.work),
                            reply(f"{s}-a", NOW - timedelta(minutes=minutes), self.work)])

    def killed(self):
        if not os.path.exists(self.calls["tmux"]):
            return []
        return [ln.split()[2].lstrip("=") for ln in open(self.calls["tmux"]).read().splitlines()
                if ln.startswith("kill-session")]

    def test_only_finished_own_sessions_are_killed(self):
        self.project("p1")
        done = store.add_task(self.conn, "done one", project="p1")
        store.start_task(self.conn, done["id"], sid(1))
        store.finish_task(self.conn, done["id"], "ok")
        busy = store.add_task(self.conn, "running one", project="p1")
        store.start_task(self.conn, busy["id"], sid(3))
        self.track(sid(1), done["id"]); self.idle(sid(1), 20)       # task done, idle 20 min -> kill
        self.track(sid(2)); self.idle(sid(2), 180)                  # idle 3 h -> kill
        self.track(sid(3), busy["id"]); self.idle(sid(3), 30)       # task running, idle 30 min -> keep
        self.track(sid(4))                                          # stalled -> keep
        self.transcript(sid(4), [user("s4u", NOW - timedelta(hours=5), self.work),
                                 stall("s4s", NOW - timedelta(hours=5), self.work)])
        self.track(sid(5)); self.transcript(sid(5), [user("s5u", NOW - timedelta(hours=4), self.work),
                                                     reply("s5a", NOW - timedelta(hours=4), self.work, "tool_use")])
        self.track(sid(6), own_tmux=False); self.idle(sid(6), 300)  # only typed into: release, never kill
        with open(self.alive, "a") as fh:                           # untracked + the manager
            fh.write("afc-99999999\n" + tname(sid(9)) + "\n")
        mgr = sid(9)
        self.st["sessions"][mgr] = {"tmux": tname(mgr), "status": "running", "own_tmux": True}
        testenv.tmux_row(mgr, tname(mgr))                           # its task-manager row: never killed
        self.idle(mgr, 600)
        rep = self.run_pass()
        self.assertEqual(sorted(self.killed()), sorted([tname(sid(1)), tname(sid(2))]))
        self.assertEqual({c["sid"] for c in rep["cleanup"]}, {sid(1), sid(2)})
        self.assertEqual(self.st["sessions"][sid(1)]["status"], "cleaned")
        self.assertEqual(self.st["sessions"][sid(6)]["status"], "released")
        for s in (sid(3), sid(4), sid(5)):
            self.assertEqual(self.st["sessions"][s]["status"], "running")
        alive = open(self.alive).read().split()
        self.assertIn("afc-99999999", alive)
        self.assertIn(tname(mgr), alive)
        self.assertIn(tname(sid(6)), alive)
        rows = {r["session_id"]: r for r in store.driven_sessions(self.conn)}   # 3b S2: a killed one's name is free
        self.assertEqual({s for s, r in rows.items() if r["ended_at"]}, {sid(1), sid(2)})
        self.assertIsNone(rows[mgr]["ended_at"])

    def test_a_transcript_only_notice_starts_no_turn(self):
        """A notice written transcript-only (queueTranscriptOnly, no turn) after the last entry:
        a stalled session stays stalled (kept), an idle finished one stays idle (killed)."""
        def note(u, ts):
            return dict(user(u, ts, self.work), queueTranscriptOnly=True)
        self.track(sid(1)); self.transcript(sid(1), [user("s1u", NOW - timedelta(hours=5), self.work),
                                                     stall("s1s", NOW - timedelta(hours=5), self.work),
                                                     note("s1n", NOW - timedelta(hours=4))])
        self.track(sid(2)); self.transcript(sid(2), [user("s2u", NOW - timedelta(hours=3, minutes=1), self.work),
                                                     reply("s2a", NOW - timedelta(hours=3), self.work),
                                                     note("s2n", NOW - timedelta(minutes=5))])
        self.run_pass()
        self.assertEqual(self.killed(), [tname(sid(2))])
        self.assertEqual(self.st["sessions"][sid(1)]["status"], "running")

    def test_cleanup_goes_by_the_stored_names_only(self):
        """3b S2: no name pattern; a tracked name the session's row doesn't hold is left alone,
        a task-manager's stored name is never killed, whatever its state says."""
        self.track(sid(1)); self.idle(sid(1), 180)
        self.track(sid(2)); self.idle(sid(2), 180)
        testenv.tmux_row(sid(2), "afc-renamed-elsewhere", kind="stall")     # its row names another one
        self.track(sid(3)); self.idle(sid(3), 180)
        conn = store.connect(self.db)
        with store.transaction(conn):
            store.upsert_driven_session(conn, sid(3), kind="task-manager")   # a task-manager after all
        conn.close()
        self.run_pass()
        self.assertEqual(self.killed(), [tname(sid(1))])

    def test_gone_session_with_open_task_alerts(self):
        self.project("p1")
        t = store.add_task(self.conn, "x", project="p1")
        store.start_task(self.conn, t["id"], sid(1))
        self.st["sessions"][sid(1)] = {"tmux": tname(sid(1)), "status": "running", "own_tmux": True,
                                       "task_id": t["id"], "verified": True}
        self.run_pass(now=DAY)
        self.run_pass(now=DAY)
        self.assertEqual(self.st["sessions"][sid(1)]["status"], "ended")
        self.assertEqual(len(self.alerts), 1)

    def approved(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")

    def test_verify_alerts_once_without_a_reply(self):
        self.approved()
        self.run_pass()
        s = self.resumed_sessions()[0]
        self.run_pass(now=NOW + timedelta(minutes=5))
        self.assertIsNone(self.st["sessions"][s]["verified"])
        self.run_pass(now=NOW + timedelta(minutes=20))
        self.run_pass(now=NOW + timedelta(minutes=30))
        self.assertFalse(self.st["sessions"][s]["verified"])
        self.assertEqual(len(self.alerts), 1)

    def test_verify(self):
        self.approved()
        self.run_pass()
        s = self.resumed_sessions()[0]
        self.assertIsNone(self.st["sessions"][s]["verified"])
        sent = store.parse_iso(self.st["sessions"][s]["sent_at"])
        self.transcript(s, [user("v1", sent, self.work), reply("v2", sent + timedelta(seconds=30), self.work)])
        rep = self.run_pass(now=DAY)
        self.assertTrue(self.st["sessions"][s]["verified"])
        self.assertIn(f"{s[:8]} verified", rep["verify"])


class FailStop(Base):
    """D-234/D-235: while automation is paused the pass continues and kills nothing; a failure
    (a launch that raises, a clean-up that fails, the host process list, an unreadable config,
    a failed usage reading) is an error that pauses automation."""
    track, idle, killed = Cleanup.track, Cleanup.idle, Cleanup.killed
    def paused(self):
        return afclaude_config.automation_pause()

    def test_paused_continues_and_kills_nothing(self):
        import failstop
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        self.track(sid(2)); self.idle(sid(2), 180)                  # would be killed (idle 3 h)
        with mock.patch.object(failstop, "paused", return_value={"paused": True, "reason": "owner looks"}):
            rep = self.run_pass()
        self.assertEqual((self.resumed_sessions(), self.killed()), ([], []))
        self.assertIn(f"stalled {sid(1)[:8]}: automation paused (owner looks)", rep["skip"])
        self.assertIn(f"cleanup {tname(sid(2))}: automation paused (owner looks)", rep["skip"])
        self.assertEqual(self.st["sessions"][sid(2)]["status"], "running")

    def test_a_launch_that_raises_is_recorded_and_pauses(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        with mock.patch.object(ka, "fire", side_effect=OSError("bridge down")):
            self.run_pass()
        h = next(iter(self.st["handled"].values()))
        self.assertEqual(h["result"], "launch-error")
        self.assertIn("bridge down", h["error"])
        self.assertIn("dispatcher: dispatcher continue of 00000001 failed: OSError", self.paused()["reason"])
        self.assertEqual(len(self.alerts), 1)

    def test_a_failed_usage_reading_never_continues(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        rep = dp.run_pass(self.conn, self.cfg, self.st, NOW, True, usage_getter=lambda n: None)
        self.assertEqual(self.resumed_sessions(), [])
        self.assertTrue(any("USAGE_FAILED" in x for x in rep["skip"]), rep["skip"])

    def test_a_failed_clean_up_pauses_and_the_others_go_on(self):
        self.track(sid(1)); self.idle(sid(1), 180)
        self.track(sid(2)); self.idle(sid(2), 180)
        with open(self.alive + ".stuck", "w") as fh:                 # sid(1)'s session survives the kill
            fh.write(tname(sid(1)) + "\n")
        self.run_pass()
        self.assertEqual(self.killed(), [tname(sid(1)), tname(sid(2))])
        self.assertEqual(self.st["sessions"][sid(1)]["status"], "running")
        self.assertEqual(self.st["sessions"][sid(2)]["status"], "cleaned")
        self.assertIsNone(store.get_driven_session(self.conn, sid(1))["ended_at"])
        self.assertIn(f"dispatcher clean-up of {tname(sid(1))} failed: RuntimeError", self.paused()["reason"])

    def test_a_kill_with_rc_1_no_current_client_is_a_success(self):
        # tmux killed it but exited 1 "no current client": judged by has-session, not rc
        self.track(sid(1)); self.idle(sid(1), 180)
        with open(self.alive + ".nocli", "w") as fh:
            fh.write(tname(sid(1)) + "\n")
        self.run_pass()
        self.assertEqual(self.killed(), [tname(sid(1))])
        self.assertEqual(self.st["sessions"][sid(1)]["status"], "cleaned")
        self.assertIsNotNone(store.get_driven_session(self.conn, sid(1))["ended_at"])
        self.assertEqual(self.alerts, [])
        self.assertFalse(self.paused()["paused"])
        self.assertTrue(any("no current client" in x and "verified gone" in x for x in self.logs), self.logs)

    def test_unreadable_config_is_an_error(self):
        import failstop
        path = os.path.join(self.d, "bad.json")
        with open(path, "w") as fh:
            fh.write("{not json")
        with self.assertRaises(failstop.Failed):
            dp.load_config(path)


class DryRun(Base):
    def test_dry_run_changes_nothing(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        self.project("p1")
        t = store.add_task(self.conn, "t", project="p1")
        s2 = sid(2)
        self.st["sessions"][s2] = {"tmux": tname(s2), "status": "running", "own_tmux": True}
        with open(self.alive, "a") as fh:
            fh.write(tname(s2) + "\n")
        self.transcript(s2, [user("d1", NOW - timedelta(hours=4), self.work),
                             reply("d2", NOW - timedelta(hours=3), self.work)])
        before_state = json.dumps(self.st, sort_keys=True)
        db = self.db
        dump = lambda: "\n".join(sqlite3.connect(db).iterdump())  # noqa: E731
        before_db = dump()
        rep = self.run_pass(arm=False)
        self.assertEqual([c["sid"] for c in rep["continue"]], [sid(1)])
        self.assertEqual(store.get_task(self.conn, t["id"])["status"], "pending")
        self.assertEqual([c["sid"] for c in rep["cleanup"]], [s2])
        self.assertEqual(self.resume_calls(), [])
        self.assertEqual(self.killed_calls(), [])
        self.assertEqual(json.dumps(self.st, sort_keys=True), before_state)
        self.assertEqual(dump(), before_db)
        self.assertFalse(os.path.exists(self.own))

    def killed_calls(self):
        if not os.path.exists(self.calls["tmux"]):
            return []
        return [ln for ln in open(self.calls["tmux"]).read().splitlines() if ln.startswith("kill")]

    def test_cli_dry_run(self):
        """The real CLI in a subprocess, dry-run: it never calls ka_resume."""
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        self.project("p1")
        store.add_task(self.conn, "t", project="p1")
        data = os.path.join(self.d, "clidata")
        env = dict(os.environ, AFCLAUDE_DB=self.db, AFCLAUDE_DATA=data,
                   KEEPALIVE_PROJECTS_DIR=self.proj, KEEPALIVE_KA_RESUME=ka.KA_RESUME,
                   AFCLAUDE_OWN_LIST=self.own, KA_TRUST_ROOT=self.d)
        # stub claude inside SCRUBBED_ENV too, and a fresh usage reading: an approved stall needs no
        # budget (D-206), but a reading (a failed one is an error, D-234/D-235)
        code = ("import sys, keepalive as ka, dispatcher as dp;"
                f"ka.SCRUBBED_ENV['PATH']={self.bindir!r}+':'+ka.SCRUBBED_ENV['PATH'];"
                f"ka.CLAUDE_JSON={os.path.join(self.d, 'no-claude.json')!r};"
                f"ka.USAGE_STATE_FILE={os.path.join(self.d, 'usage_state.json')!r};"
                "ka.fresh_usage=lambda now, force=False: {'fetched_at': now, 'session': {'percent': 5.0}};"
                "ka.alert=lambda s, b='': print('ALERT', s);"
                "sys.exit(dp.main(['--once', '--json']))")
        r = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env, capture_output=True, text=True,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY-RUN", r.stdout)
        self.assertIn("would continue 1", r.stdout)
        self.assertNotIn("ALERT", r.stdout)
        self.assertEqual(self.resume_calls(), [])
        self.assertFalse(os.path.exists(os.path.join(data, "dispatcher_state.json")))
        self.assertTrue(os.path.exists(os.path.join(data, "dispatcher.log")))

    def run_cli_into(self, data, out_path):
        """The CLI like cron runs it: `>> out_path 2>&1`."""
        env = dict(os.environ, AFCLAUDE_DB=self.db, AFCLAUDE_DATA=data,
                   KEEPALIVE_PROJECTS_DIR=self.proj, KEEPALIVE_KA_RESUME=ka.KA_RESUME,
                   AFCLAUDE_OWN_LIST=self.own, KA_TRUST_ROOT=self.d)
        code = ("import sys, keepalive as ka, dispatcher as dp;"
                f"ka.SCRUBBED_ENV['PATH']={self.bindir!r}+':'+ka.SCRUBBED_ENV['PATH'];"
                f"ka.CLAUDE_JSON={os.path.join(self.d, 'no-claude.json')!r};"
                f"ka.USAGE_STATE_FILE={os.path.join(self.d, 'usage_state.json')!r};"
                "ka.fresh_usage=lambda now, force=False: {'fetched_at': now, 'session': {'percent': 5.0}};"
                "ka.alert=lambda s, b='': None;"
                "sys.exit(dp.main(['--once']))")
        with open(out_path, "a") as out:
            r = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env, stdout=out,
                               stderr=subprocess.STDOUT, timeout=120)
        self.assertEqual(r.returncode, 0)

    def test_cron_redirect_logs_each_line_once(self):
        """Cron appends stdout+stderr to data/dispatcher.log, which log() also writes:
        every line must land there exactly once (it used to be twice)."""
        data = os.path.join(self.d, "clidata")
        os.makedirs(data)
        logf = os.path.join(data, "dispatcher.log")
        self.run_cli_into(data, logf)
        with open(logf) as fh:
            lines = fh.read().splitlines()
        self.assertEqual(sum("pass (DRY-RUN" in ln for ln in lines), 1, lines)
        self.assertTrue(lines)
        self.assertEqual(len(lines), len(set(lines)), lines)     # no line twice
        self.run_cli_into(data, logf)
        with open(logf) as fh:
            self.assertEqual(sum("pass (DRY-RUN" in ln for ln in fh), 2)
        # stdout elsewhere (a terminal, another file): still a full copy there
        other = os.path.join(self.d, "other.out")
        self.run_cli_into(data, other)
        with open(other) as a, open(logf) as b:
            self.assertEqual(sum("pass (DRY-RUN" in ln for ln in a), 1)
            self.assertEqual(sum("pass (DRY-RUN" in ln for ln in b), 3)

    def test_is_log_file(self):
        import io
        os.makedirs(dp.DATA_DIR, exist_ok=True)
        self.assertFalse(dp.is_log_file(io.StringIO()))
        with open(dp.LOG_FILE, "a") as fh:
            self.assertTrue(dp.is_log_file(fh))
        with open(os.path.join(dp.DATA_DIR, "x.log"), "a") as fh:
            self.assertFalse(dp.is_log_file(fh))


class Prompts(Base):
    def test_messages_are_one_line_and_filled(self):
        c = ka.session_message("continue_foreign", manager=False, reason="r", context="ctx")
        self.assertIn("ctx", c)
        self.assertNotIn("{", c)
        self.assertNotIn("TASK-MANAGER", c)

    def test_rc_server_argv(self):
        server = ["claude", "rc"]
        child = ["/home/u/.local/share/claude/versions/2.1.283", "--print", "--sdk-url", "https://x/y",
                 "--session-id", "cse_1", "--input-format", "stream"]
        self.assertTrue(ka.is_rc_server(server))
        self.assertTrue(ka.is_rc_server(["claude", "remote-control"]))
        self.assertFalse(ka.is_rc_server(child))
        self.assertFalse(ka.is_rc_server(["claude", "--resume", sid(1), "--remote-control"]))
        self.assertFalse(ka.rc_held(os.getpid()))                   # this test process: no rc server

    def test_keepalive_message_keeps_all_manager_rules(self):
        import actions
        conn = store.connect()      # AFClaude's own project with its migrated values (P3), as a deploy leaves it
        try:
            store.add_project(conn, "AFClaude", path=ka.HERE)
            actions.perform(conn, "prompt_var.migrate", {}, actor="runner:deploy", via="runner")
        finally:
            conn.close()
        m = ka.project_rules()          # what the message's command prints (the message itself only names it)
        for part in ("TASK-MANAGER", "usage_report.py", "tasks.py question ask", "PUBLIC", "worktree"):
            self.assertIn(part, m)


class HolderBase(Base):
    """preflight with fake holder processes: an rc-server thread is never taken over,
    an idle plain interactive holder (terminal, `claude --resume` in a tty) is."""
    PROCS = {100: (50, ["/x/versions/2.1.283", "--print", "--sdk-url", "https://x", "--session-id", "cse_1"]),
             50: (1, ["claude", "rc"]),
             200: (10, ["claude", "--resume", sid(1), "--remote-control"]),
             10: (1, ["-bash"])}

    def setUp(self):
        super().setUp()
        self.orig = (ka.agent_entries, ka.pid_alive, ka.proc_argv, ka.proc_ppid, ka.SESSIONS_DIR)
        self.sessdir = tempfile.TemporaryDirectory()
        ka.SESSIONS_DIR = self.sessdir.name                         # empty registry: never the real one
        self.rows = []
        ka.agent_entries = lambda s: list(self.rows)
        ka.pid_alive = lambda pid: pid in self.PROCS
        ka.proc_argv = lambda pid: self.PROCS.get(pid, (None, []))[1]
        ka.proc_ppid = lambda pid: self.PROCS.get(pid, (None, []))[0]

    def tearDown(self):
        ka.agent_entries, ka.pid_alive, ka.proc_argv, ka.proc_ppid, ka.SESSIONS_DIR = self.orig
        self.sessdir.cleanup()
        super().tearDown()

    def approved_stall(self):
        self.stalled_session(sid(1))
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")

    def stall_key(self):
        r = next(r for r in store.stalled_decisions(self.conn) if r["session_id"] == sid(1))
        return r.get("stall_uuid") or r.get("stalled_since")


class Holders(HolderBase):
    def test_preflight(self):
        ka.TAKE_OVER_IDLE = True
        self.rows = [{"sessionId": sid(1), "pid": 100, "kind": "interactive", "status": "idle"}]
        ok, problems, plan = ka.preflight(sid(1))
        self.assertFalse(ok)                                        # 3b S2: no stored tmux name, no guess
        self.assertIn("no driven_sessions row with its tmux name", problems[0])
        testenv.tmux_row(sid(1), tname(sid(1)), kind="stall")
        ok, problems, plan = ka.preflight(sid(1))
        self.assertFalse(ok)
        self.assertTrue(problems[0].startswith(ka.RC_HELD))
        self.rows = [{"sessionId": sid(1), "pid": 50, "kind": "interactive", "status": "idle"}]   # the server
        self.assertFalse(ka.preflight(sid(1))[0])
        self.rows = [{"sessionId": sid(1), "pid": 100, "kind": "interactive", "status": "busy"}]
        self.assertTrue(ka.preflight(sid(1))[1][0].startswith(ka.RC_HELD))
        self.rows = [{"sessionId": sid(1), "pid": 200, "kind": "interactive", "status": "idle"}]
        self.assertEqual(ka.preflight(sid(1)), (True, [], "take-over:200"))
        ka.TAKE_OVER_IDLE = False
        self.assertFalse(ka.preflight(sid(1))[0])

    def test_live_rc_holder_without_registry_entry_is_an_error(self):
        """A live rc thread child is messaged now (D-288), so one the registry doesn't list is an error."""
        self.approved_stall()
        self.rows = [{"sessionId": sid(1), "pid": 100, "kind": "interactive", "status": "idle"}]
        with mock.patch.object(host, "rc_send", side_effect=AssertionError("no send")):
            rep = self.run_pass(take_over_idle=True)                 # the default, and still no take-over
        self.assertEqual(self.resume_calls(), [])
        self.assertTrue(any("no ~/.claude/sessions registry entry" in s for s in rep["skip"]), rep["skip"])
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("dispatcher did NOT continue the rc thread 00000001", self.alerts[0])
        self.assertEqual(self.st["handled"][self.stall_key()]["result"], "rc-send-error")

    def test_exited_rc_thread_is_left_to_the_app_quietly(self):
        """The child has exited (latest entry sdk-cli, nothing alive): only an app message re-serves
        it. Skipped quietly, retried every pass, and the stall's state says so ("app-only")."""
        self.stalled_session(sid(1))
        path = os.path.join(self.proj, "-work", f"{sid(1)}.jsonl")
        with open(path) as fh:
            lines = [dict(json.loads(ln), entrypoint="sdk-cli") for ln in fh]
        self.transcript(sid(1), lines)
        self.scan()
        store.decide_session(self.conn, sid(1), "continue")
        with mock.patch.object(host, "rc_send", side_effect=AssertionError("no send")):
            for _ in range(3):
                rep = self.run_pass(take_over_idle=True)
                self.assertTrue(any("continue it from the app" in s for s in rep["skip"]), rep["skip"])
        self.assertEqual((self.resume_calls(), self.alerts, self.st["handled"]), ([], [], {}))
        self.assertEqual(self.st["rc_held"][self.stall_key()]["state"], "app-only")
        self.assertEqual(sum("not continuing" in ln for ln in self.logs), 1)   # logged once per stall

    def test_dispatcher_refuses_a_busy_holder_outside_the_window(self):
        """D-206 drops the window and budget gates, never the preflight."""
        self.approved_stall()
        self.rows = [{"sessionId": sid(1), "pid": 200, "kind": "interactive", "status": "busy"}]
        rep = self.run_pass(now=DAY + timedelta(days=1), take_over_idle=True)
        self.assertEqual(self.resume_calls(), [])
        self.assertTrue(any("preflight refused" in s for s in rep["skip"]), rep["skip"])
        self.assertEqual(len(self.alerts), 1)

    def test_dispatcher_takes_over_plain_idle_holder(self):
        self.approved_stall()
        self.rows = [{"sessionId": sid(1), "pid": 200, "kind": "interactive", "status": "idle"}]
        rep = self.run_pass(arm=False, take_over_idle=True)          # dry-run: no SIGTERM to a fake pid
        self.assertEqual([(c["sid"], c["plan"]) for c in rep["continue"]], [(sid(1), "take-over:200")])
        self.assertEqual(self.resume_calls(), [])


def sender_out(name, result="Message sent to that session's inbox.", is_error=False, uses=1, target=None, rc=0,
               text="x"):
    """The Haiku sender's stream-json (host.rc_send's CompletedProcess)."""
    evs = [{"type": "system", "subtype": "init"}]
    for i in range(uses):
        evs.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": "SendMessage", "input": {"to": target or name, "message": text}}]}})
        evs.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": result, "is_error": is_error}]}})
    evs.append({"type": "result", "subtype": "success", "is_error": False, "result": result})
    return subprocess.CompletedProcess(["claude"], rc, "\n".join(map(json.dumps, evs)) + "\n", "")


class RcThreads(HolderBase):
    """D-288 (docs/rc_server_mode.md §4.1, §8): an approved continue of a stall held by a live
    `claude rc` thread child messages it through the Haiku sender (host.rc_send, mocked here), by
    the registry name read at send time, verified in its transcript. Fake registry and pids only:
    nothing is started or signalled."""
    PROCS = {**HolderBase.PROCS, 300: (50, ["/x/versions/2.1.314", "--print", "--sdk-url", "https://x",
                                         "--permission-mode", "bypassPermissions"])}

    def setUp(self):
        super().setUp()
        self.saved_rc = (rc_continue.VERIFY_SECONDS, rc_continue.POLL_SECONDS)
        rc_continue.VERIFY_SECONDS, rc_continue.POLL_SECONDS = 0, 0   # no real wait: one look
        self.sent = []
        self.approved_stall()

    def tearDown(self):
        rc_continue.VERIFY_SECONDS, rc_continue.POLL_SECONDS = self.saved_rc
        super().tearDown()

    def register(self, pid=100, name="work-a1", status="idle", **kw):
        with open(os.path.join(self.sessdir.name, f"{pid}.json"), "w") as fh:
            json.dump(dict({"pid": pid, "sessionId": sid(1), "entrypoint": "sdk-cli", "kind": "interactive",
                            "name": name, "status": status}, **kw), fh)

    def thread_answers(self, user=True, answer=True):
        """What the rc thread does with a delivered message: its transcript gets the entries."""
        path = os.path.join(self.proj, "-work", f"{sid(1)}.jsonl")
        t = NOW + timedelta(minutes=1)
        with open(path, "a") as fh:
            if user:
                fh.write(json.dumps({"type": "user", "timestamp": Z(t), "isSidechain": False, "entrypoint": "sdk-cli",
                                     "message": {"role": "user", "content": '<cross-session-message from="x" '
                                                 'from-mode="prompting">[AFClaude] go</cross-session-message>'}}) + "\n")
            if answer:
                fh.write(json.dumps(dict(reply("rc-a", t, self.work), entrypoint="sdk-cli")) + "\n")

    def sender(self, out=None, **thread):
        def fake(name, text, timeout):
            self.sent.append((name, text))
            if out is None:
                self.thread_answers(**thread)
                return sender_out(name, text=text)
            return out(name, text) if callable(out) else out
        return mock.patch.object(host, "rc_send", side_effect=fake)

    def test_idle_thread_is_messaged_and_verified(self):
        self.register()
        with self.sender():
            rep = self.run_pass()
            self.assertEqual(self.alerts, [])
            self.assertEqual(self.resume_calls(), [])                # never resumed or taken over
            self.assertEqual([(n, t.startswith("[AFClaude] Your usage limit has reset")) for n, t in self.sent],
                             [("work-a1", True)])
            self.assertEqual([(c["plan"], c["thread"]) for c in rep["continue"]], [("rc-send", "work-a1")])
            h = self.st["handled"][self.stall_key()]
            self.assertEqual((h["result"], h["thread"]), ("rc-delivered", "work-a1"))
            self.run_pass()                                          # one continue per stall (D-206)
        self.assertEqual(len(self.sent), 1)

    def test_the_continue_is_recorded_as_an_auto_typed_row(self):
        """Usage split S2: rc_continue.send has no fire, so the dispatcher records the text itself, before
        the send (the sampler matches the thread's transcript prompt against it)."""
        self.register()
        with self.sender():
            self.run_pass()
        rows = self.conn.execute("SELECT driver, prompt, category, actor, text_sha256 FROM typed_messages "
                                 "WHERE session_id=?", (sid(1),)).fetchall()
        self.assertEqual([tuple(r)[:4] for r in rows], [("auto", "continue_foreign", "continue", "runner:dispatcher")])
        self.assertEqual(rows[0][4], usage_split.text_hash(self.sent[0][1]))

    def test_a_failed_record_means_no_send(self):
        self.register()
        with self.sender(), mock.patch.object(ka, "record_typed", side_effect=RuntimeError("db down")):
            rep = self.run_pass()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.st["handled"][self.stall_key()]["result"], "rc-send-error")
        self.assertTrue(any("db down" in x for x in rep["skip"]), rep["skip"])

    def test_dry_run_sends_nothing(self):
        self.register()
        with self.sender():
            rep = self.run_pass(arm=False)
        self.assertEqual((self.sent, self.alerts, self.st["handled"]), ([], [], {}))
        self.assertEqual([c["plan"] for c in rep["continue"]], ["rc-send"])

    def test_busy_thread_is_left_for_the_next_pass(self):
        self.register(status="busy")
        with self.sender():
            rep = self.run_pass()
            self.assertEqual((self.sent, self.alerts, self.st["handled"]), ([], [], {}))
            self.assertTrue(any("is busy" in s for s in rep["skip"]), rep["skip"])
            self.assertEqual(self.st["rc_held"][self.stall_key()]["state"], "busy")
            self.register(status="idle")                             # the owner's turn ended: now it goes
            self.run_pass()
        self.assertEqual([n for n, _ in self.sent], ["work-a1"])
        self.assertEqual(self.alerts, [])

    def test_bypass_thread_is_an_error_before_sending(self):
        self.register(pid=300)
        with self.sender():
            rep = self.run_pass()
        self.assertEqual(self.sent, [])
        self.assertTrue(any("bypassPermissions" in s for s in rep["skip"]), rep["skip"])
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.st["handled"][self.stall_key()]["result"], "rc-send-error")

    def test_a_sender_that_cannot_log_in_is_the_plain_login_error(self):
        """D-320/D-685: an expired Claude login is told as that, once and without a pause; the stall stays open, no further
        sender runs while it lasts, and the pass after the sign-in delivers the message."""
        import claude_auth
        self.addCleanup(claude_auth.record_ok, "test", ka.USAGE_STATE_FILE)
        self.register()
        bad = {"type": "result", "is_error": True,
               "result": "Failed to authenticate: OAuth session expired and could not be refreshed"}
        with self.sender(lambda n, t: subprocess.CompletedProcess(["claude"], 1, json.dumps(bad) + "\n", "")):
            self.run_pass()
            rep = self.run_pass()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(any(claude_auth.WAITS in s for s in rep["skip"]), rep["skip"])
        self.assertEqual(self.alerts, [claude_auth.SUBJECT])
        self.assertFalse(dp.failstop.paused()["paused"])
        self.assertNotIn(self.stall_key(), self.st["handled"])
        self.assertTrue(claude_auth.is_expired(ka.USAGE_STATE_FILE))
        claude_auth.record_ok("test", ka.USAGE_STATE_FILE)
        with self.sender(lambda n, t: sender_out(n, text=t)):
            self.run_pass()
        self.assertEqual(len(self.sent), 2)

    def test_held_message_is_an_error(self):
        """The thread's mode changed to bypass since it started: the message is held, so the thread's
        transcript never shows it (no keyword guess on the result text: the transcript is the proof)."""
        self.register()
        with self.sender(lambda n, t: sender_out(n, text=t, result="The message is held until accepted.")):
            rep = self.run_pass()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(any("no <cross-session-message> entry" in s for s in rep["skip"]), rep["skip"])
        self.assertEqual(len(self.alerts), 1)
        self.assertTrue(dp.failstop.paused()["paused"])                # D-235: automation paused

    def test_name_changed_since_the_scan(self):
        """Names change on every server restart: the one read at send time is used ..."""
        self.register(name="work-a1")
        self.assertEqual(rc_continue.thread_entry(sid(1))["name"], "work-a1")
        self.register(name="work-4f")                                # the server restarted
        with self.sender():
            self.run_pass()
        self.assertEqual([n for n, _ in self.sent], ["work-4f"])
        self.assertEqual(self.alerts, [])

    def test_name_changed_after_the_read_is_an_error(self):
        """... and a name that is gone by the time the sender runs: "No agent named … is reachable"."""
        self.register()
        with self.sender(lambda n, t: sender_out(n, text=t, result=f"No agent named {n} is reachable.",
                                                 is_error=True)):
            rep = self.run_pass()
        self.assertTrue(any("is reachable" in s for s in rep["skip"]), rep["skip"])
        self.assertEqual(len(self.alerts), 1)

    def test_child_gone_at_send_time_is_an_error(self):
        """preflight saw a live holder (a `claude agents` row), but the registry's child is dead."""
        self.rows = [{"sessionId": sid(1), "pid": 100, "kind": "interactive", "status": "idle"}]
        self.register(pid=400)                                       # no such process
        with self.sender():
            rep = self.run_pass()
        self.assertEqual(self.sent, [])
        self.assertTrue(any("no live child" in s for s in rep["skip"]), rep["skip"])
        self.assertEqual(len(self.alerts), 1)

    def test_verify_timeout_is_an_error(self):
        for thread in ({"user": False, "answer": False}, {"user": True, "answer": False}):
            with self.subTest(thread=thread):
                testenv.unpause()
                self.st["handled"].clear()                          # as if never tried (the DB holds the mark)
                self.st["alerted"].clear()
                self.alerts.clear()
                self.register()
                with self.sender(**thread):
                    rep = self.run_pass()
                why = "no real model reply followed" if thread["user"] else "no <cross-session-message> entry"
                self.assertTrue(any(why in s for s in rep["skip"]), rep["skip"])
                self.assertEqual(len(self.alerts), 1)
                self.assertEqual(self.st["handled"][self.stall_key()]["result"], "rc-send-error")

    def test_marked_before_the_sender_and_a_killed_pass_never_sends_again(self):
        """The stall is recorded as rc-sending (and saved) before the sender starts. A pass killed in the
        sender leaves that mark: the next pass sends nothing and alerts (delivery unknown)."""
        class Killed(BaseException):
            pass
        self.register()
        seen = []

        def fake(name, text, timeout):
            self.sent.append((name, text))
            h = dp.load_state()["handled"][self.stall_key()]                  # what a killed pass leaves in the DB
            seen.append((h["result"], h["thread"]))
            raise Killed()
        with mock.patch.object(host, "rc_send", side_effect=fake):
            with self.assertRaises(Killed):
                self.run_pass()
        self.assertEqual(seen, [("rc-sending", "work-a1")])
        self.st = dp.load_state()                                              # the next pass
        with self.sender():
            rep = self.run_pass()
        self.assertEqual(len(self.sent), 1)                                    # not sent again
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("interrupted", self.alerts[0])
        self.assertTrue(dp.failstop.paused()["paused"])
        self.assertEqual(rep["continue"], [])
        testenv.unpause()
        self.run_pass()                                                        # the alert is once per stall
        self.assertEqual((len(self.sent), len(self.alerts)), (1, 1))

    def test_busy_thread_leaves_no_mark(self):
        self.register(status="busy")
        with self.sender():
            self.run_pass()
        self.assertEqual(dp.load_state()["handled"], {})

    def test_a_failure_stops_the_remaining_continues_of_the_pass(self):
        PROCS2 = {**self.PROCS, 101: (50, ["/x/versions/2.1.314", "--print", "--sdk-url", "https://x"])}
        self.stalled_session(sid(2), prefix="b")
        self.scan()
        store.decide_session(self.conn, sid(2), "continue")
        self.register()
        with open(os.path.join(self.sessdir.name, "101.json"), "w") as fh:
            json.dump({"pid": 101, "sessionId": sid(2), "entrypoint": "sdk-cli", "name": "work-b2",
                       "status": "idle"}, fh)
        with mock.patch.object(type(self), "PROCS", PROCS2), \
                mock.patch.object(ka, "pid_alive", lambda pid: pid in PROCS2), \
                mock.patch.object(ka, "proc_argv", lambda pid: PROCS2.get(pid, (None, []))[1]), \
                mock.patch.object(ka, "proc_ppid", lambda pid: PROCS2.get(pid, (None, []))[0]), \
                self.sender(lambda n, t: sender_out(n, text=t, rc=124)):
            rep = self.run_pass()
        self.assertEqual(len(self.sent), 1)                                    # the second stall is not tried
        self.assertEqual(len(self.alerts), 1)
        self.assertTrue(any("automation paused" in s for s in rep["skip"]), rep["skip"])

    def test_the_lock_wait_covers_a_pass_with_an_rc_send(self):
        import runner
        import runner_jobs
        rc_s = rc_continue.SEND_TIMEOUT + rc_continue.VERIFY_SECONDS
        self.assertGreaterEqual(dp.CONTINUE_LOCK_WAIT.total_seconds(), rc_s)
        self.assertGreaterEqual(dp.CONTINUE_LOCK_WAIT, timedelta(minutes=runner.JOBS["dispatcher"].timeout_min))
        inner = runner_jobs.tick_inner("dispatcher")
        self.assertEqual((inner["rc_continue.SEND_TIMEOUT"], inner["rc_continue.VERIFY_SECONDS"]),
                         (timedelta(seconds=rc_continue.SEND_TIMEOUT), timedelta(seconds=rc_continue.VERIFY_SECONDS)))


class KillTmux(unittest.TestCase):
    """kill_tmux judges by tmux's state (has-session), never by kill-session's rc."""
    def run_kill(self, kill_rc, kill_err, has_rc):
        calls = []

        def fake(argv, **kw):
            calls.append(argv[1])
            rc, err = (kill_rc, kill_err) if argv[1] == "kill-session" else (has_rc, "")
            return subprocess.CompletedProcess(argv, rc, "", err)
        with mock.patch.object(dp.host, "run_on_host", side_effect=fake):
            try:
                return dp.kill_tmux("afc-t-00000001")
            finally:
                self.assertEqual(calls, ["kill-session", "has-session"])

    def test_rc_1_no_current_client_but_gone_is_a_success(self):
        self.assertEqual(self.run_kill(1, "no current client\n", 1), (1, "no current client"))

    def test_rc_0_and_gone_is_a_success(self):
        self.assertEqual(self.run_kill(0, "", 1), (0, ""))

    def test_still_running_after_the_kill_raises(self):
        for kill_rc in (0, 1):
            with self.assertRaisesRegex(RuntimeError, "still runs: rc=%d" % kill_rc):
                self.run_kill(kill_rc, "", 0)

    def test_a_failed_has_session_check_raises(self):
        with self.assertRaisesRegex(OSError, "has-session afc-t-00000001 failed rc=255"):
            self.run_kill(1, "no current client", 255)


class Store(unittest.TestCase):
    def test_manager_session_column(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "old.db")
            # a v3 projects table from before the column
            raw = sqlite3.connect(db)
            raw.execute(store.PROJECTS_DDL.replace("manager_session TEXT,", ""))
            raw.execute("INSERT INTO projects(name, rank, created_at, updated_at) VALUES ('p', 1, 'x', 'x')")
            raw.commit()
            self.assertNotIn("manager_session", [r[1] for r in raw.execute("PRAGMA table_info(projects)")])
            raw.close()
            c = store.connect(db)
            self.assertIsNone(store.get_project(c, "p")["manager_session"])
            p = store.update_project(c, "p", manager_session=sid(1))
            self.assertEqual(p["manager_session"], sid(1))
            self.assertEqual(store.list_projects(c)[0]["manager_session"], sid(1))
            self.assertIsNone(store.update_project(c, "p", manager_session="")["manager_session"])
            self.assertEqual(store.get_meta(c, "schema_version"), str(store.SCHEMA_VERSION))
            c.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
