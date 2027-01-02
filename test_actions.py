#!/usr/bin/env python3
"""Offline tests for actions.py (the shared write path) and the schema v4 upgrade
(temp DBs only; never data/afclaude.db).

    python3 -m unittest test_actions
"""
import contextlib
import hashlib
import io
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
import testenv  # noqa: E402,F401  (hermetic: a temp DB, config and data dir; before the AFClaude
                                   # imports, so a plain `discover` run -- this file sorts first --
                                   # does not bind afclaude_config.CONFIG_FILE to the live repo path)
import actions  # noqa: E402
import afclaude_config  # noqa: E402
import prompts  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402

UTC = timezone.utc
SID = "00000000-0000-4000-8000-000000000001"
SID2 = "00000000-0000-4000-8000-000000000002"
AUTO = "00000000-0000-4000-8000-0000000000aa"
KEY = "req-0001-abcdef"

# Schema v3 exactly as main's store.py (3a19687) creates it, comments dropped.
V3_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY, project_dir TEXT, path TEXT, cwd TEXT, title TEXT, title_rank INTEGER,
    first_seen TEXT, last_activity TEXT, own INTEGER NOT NULL DEFAULT 0,
    last_scanned_offset INTEGER NOT NULL DEFAULT 0, last_scanned_size INTEGER NOT NULL DEFAULT 0,
    last_msg_uuid TEXT, last_msg_type TEXT, last_msg_ts TEXT, stalled INTEGER NOT NULL DEFAULT 0,
    stalled_since TEXT, stall_kind TEXT, stall_reset_at TEXT, stall_text TEXT, stall_uuid TEXT, updated_at TEXT);
CREATE TABLE limit_hits (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(session_id),
    entry_uuid TEXT UNIQUE, ts TEXT, kind TEXT, reset_at TEXT, text TEXT);
CREATE INDEX limit_hits_session ON limit_hits(session_id, ts);
CREATE INDEX sessions_stalled ON sessions(stalled);
CREATE TABLE projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, rank INTEGER NOT NULL, description TEXT,
    path TEXT, manager_session TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX projects_path ON projects(path) WHERE path IS NOT NULL;
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT,
    project_id INTEGER REFERENCES projects(id), stage_seq INTEGER, project TEXT,
    priority TEXT NOT NULL DEFAULT 'high', status TEXT NOT NULL DEFAULT 'pending',
    kind TEXT NOT NULL DEFAULT 'task', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    created_by_session TEXT, assigned_session TEXT, blocked_question TEXT, blocked_at TEXT, answer TEXT,
    answered_at TEXT, result_summary TEXT, done_at TEXT);
CREATE INDEX tasks_order ON tasks(status, priority, project_id, stage_seq);
CREATE TABLE task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL REFERENCES tasks(id),
    ts TEXT NOT NULL, event TEXT NOT NULL, detail TEXT);
CREATE INDEX task_events_task ON task_events(task_id, id);
CREATE TRIGGER task_events_no_update BEFORE UPDATE ON task_events
BEGIN SELECT RAISE(ABORT, 'task_events is append-only'); END;
CREATE TRIGGER task_events_no_delete BEFORE DELETE ON task_events
BEGIN SELECT RAISE(ABORT, 'task_events is append-only'); END;
CREATE TABLE session_decisions (
    session_id TEXT PRIMARY KEY, decision TEXT NOT NULL, decided_at TEXT NOT NULL, note TEXT, stall_ref TEXT);
CREATE TABLE standing_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, match TEXT NOT NULL, decision TEXT NOT NULL,
    created_at TEXT NOT NULL, note TEXT);
CREATE UNIQUE INDEX standing_rules_scope_match ON standing_rules(scope, match);
INSERT INTO meta(key, value) VALUES ('schema_version', '3');
"""

V4_TABLES = {"settings", "prompt_overrides", "audit_log", "idempotency_keys", "run_log", "driven_sessions",
             "action_requests"}


class Clock:
    def __init__(self):
        self.t = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)

    def __call__(self):
        self.t += timedelta(seconds=1)
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.db = os.path.join(t, "db", "t.db")
        self.clock = Clock()
        self._saved = (store._utcnow, actions.OWN_LIST, actions.PROMPTS_DIR, afclaude_config.CONFIG_FILE)
        store._utcnow = self.clock
        actions.OWN_LIST = os.path.join(t, "own_sessions.txt")
        actions.PROMPTS_DIR = os.path.join(t, "prompts")
        afclaude_config.CONFIG_FILE = os.path.join(t, "afclaude.json")    # tunables: code defaults
        with open(afclaude_config.CONFIG_FILE, "w") as fh:    # identity only: manager_session has no
            json.dump({"manager_session": SID}, fh)           # code default any more (D-235)
        os.makedirs(actions.PROMPTS_DIR)
        with open(os.path.join(actions.PROMPTS_DIR, "continue.md"), "w") as fh:
            fh.write("Continue ({reason}). Progress: {progress}. Literal {{braces}}.\n")
        with open(os.path.join(actions.PROMPTS_DIR, "manager.md"), "w") as fh:
            fh.write("Act as a project manager; notes in {progress_location}.\n")
        self.conn = store.connect(self.db, create=True)

    def tearDown(self):
        store._utcnow, actions.OWN_LIST, actions.PROMPTS_DIR, afclaude_config.CONFIG_FILE = self._saved
        self.conn.close()
        self.tmp.cleanup()

    def do(self, _action, /, actor="cli", via="cli", idem=None, autonomous=False, **params):
        return actions.perform(self.conn, _action, params, actor=actor, via=via, key=idem, autonomous=autonomous)

    def task_manager(self, project):
        """The actor of `project`'s task-manager session (identity.py), registered without an audit row."""
        store.update_project(self.conn, project, manager_session=SID)
        self.conn.commit()
        return "task-manager:" + SID

    def audit(self, **kw):
        return list(reversed(store.audit_log(self.conn, limit=1000, **kw)))

    def stall(self, sid, uuid="n1", cwd="/home/x/proj"):
        store.upsert_session(self.conn, sid, cwd=cwd, project_dir="-home-x-proj", stalled=1,
                             stalled_since="2026-10-01T09:00:00.000Z", stall_kind="session",
                             stall_reset_at="2026-10-01T12:00:00Z", stall_uuid=uuid, stall_text="hit")
        self.conn.commit()

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# ---------------------------------------------------------------- the write path itself

class Validation(Base):
    def test_unknown_action_param_actor_via_key(self):
        with self.assertRaisesRegex(ValueError, "unknown action"):
            self.do("task.fly", title="x")
        with self.assertRaisesRegex(ValueError, r"unknown parameter\(s\) \['colour'\]"):
            self.do("task.add", title="x", colour="red")
        with self.assertRaisesRegex(ValueError, r"missing parameter\(s\) \['title'\]"):
            self.do("task.add")
        with self.assertRaisesRegex(ValueError, "via must be"):
            self.do("task.add", via="web", title="x")
        for bad in ("root", "mcp:", "mcp:a b", "", None):
            with self.assertRaisesRegex(ValueError, "bad actor"):
                self.do("task.add", actor=bad, title="x")
        for bad in ("short", "x" * 129, "with space!!", 12345678):
            with self.assertRaisesRegex(ValueError, "idempotency key"):
                self.do("task.add", idem=bad, title="x")
        t = self.do("task.add", title="x")
        with self.assertRaisesRegex(ValueError, "version must be an integer"):
            self.do("task.edit", task_id=t["id"], version="0", title="y")
        self.assertEqual(self.count("tasks"), 1)

    def test_store_validation_passes_through_and_changes_nothing(self):
        t = self.do("task.add", title="x")
        n_audit = self.count("audit_log")
        with self.assertRaisesRegex(ValueError, "priority must be one of"):
            self.do("task.priority", task_id=t["id"], priority="urgent")
        with self.assertRaisesRegex(ValueError, "title must not be empty"):
            self.do("task.edit", task_id=t["id"], title="  ")
        with self.assertRaises(store.NotFound):
            self.do("task.cancel", task_id=999)
        with self.assertRaises(store.InvalidTransition):
            self.do("task.answer", task_id=t["id"], answer="a")             # not blocked
        with self.assertRaisesRegex(ValueError, "not editable"):
            self.do("task.update", task_id=t["id"], fields={"status": "done"})
        self.assertEqual(self.count("audit_log"), n_audit)                   # failures leave no audit row
        self.assertEqual(store.get_task(self.conn, t["id"])["title"], "x")

    def test_dashboard_size_limits_only_for_the_dashboard(self):
        long = "t" * 201
        with self.assertRaisesRegex(ValueError, "title is too long"):
            self.do("task.add", actor="owner", via="dashboard", title=long)
        t = self.do("task.add", title=long)                                  # CLI: unchanged behaviour
        self.do("task.block", task_id=t["id"], question="q?")
        with self.assertRaisesRegex(ValueError, "answer is too long"):
            self.do("task.answer", actor="owner", via="dashboard", task_id=t["id"], answer="a" * 8193)
        with self.assertRaisesRegex(ValueError, "title is too long"):              # nested fields too
            self.do("task.update", actor="owner", via="dashboard", task_id=t["id"], fields={"title": long})

    def test_failed_action_rolls_back_everything(self):
        t = self.do("task.add", title="x", project="P")
        with self.assertRaises(store.InvalidTransition):                     # fields ok, status fails
            self.do("task.update", task_id=t["id"], fields={"title": "renamed"}, status="pending")
        self.assertEqual(store.get_task(self.conn, t["id"])["title"], "x")
        self.do("task.block", task_id=t["id"], question="q")
        with self.assertRaisesRegex(store.InvalidTransition, "answer it with afclaude_answer_task"):
            self.do("task.update", task_id=t["id"], fields={"title": "renamed"}, status="pending")
        self.assertEqual(store.get_task(self.conn, t["id"])["title"], "x")

    def test_inside_a_caller_transaction(self):
        with store.transaction(self.conn):
            self.do("task.add", title="a")
            self.assertTrue(self.conn.in_transaction)                        # savepoint, caller commits
        self.assertEqual(self.count("audit_log"), 1)


class Audit(Base):
    def test_rows_actor_via_and_changed_fields_only(self):
        t = self.do("task.add", title="x", description="d", project="P", idem=KEY)
        tm = self.task_manager("P")
        self.do("task.edit", actor=tm, via="mcp", task_id=t["id"], title="y")
        self.do("task.edit", task_id=t["id"], title="y")                     # no-op: no row
        rows = self.audit()
        self.assertEqual([(r["action"], r["actor"], r["via"], r["target_type"], r["target_id"]) for r in rows],
                         [("task.add", "cli", "cli", "task", str(t["id"])),
                          ("task.edit", tm, "mcp", "task", str(t["id"]))])
        self.assertIsNone(rows[0]["before"])
        self.assertEqual((rows[0]["after"]["title"], rows[0]["after"]["project"]), ("x", "P"))
        self.assertEqual(rows[0]["request_id"], KEY)
        self.assertEqual((rows[1]["before"], rows[1]["after"]), ({"title": "x"}, {"title": "y"}))
        self.assertIsNone(rows[1]["request_id"])

    def test_append_only(self):
        self.do("task.add", title="x")
        for sql in ("UPDATE audit_log SET actor='owner'", "DELETE FROM audit_log"):
            with self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"):
                self.conn.execute(sql)
        self.conn.rollback()
        self.assertEqual(self.count("audit_log"), 1)

    def test_cli_and_mcp_style_callers_write_audit_rows(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = tasks.main(["--db", self.db, "add", "from the cli", "--project", "P", "--json"])
        self.assertEqual(rc, 0)
        tid = json.loads(out.getvalue())["id"]
        with contextlib.redirect_stdout(io.StringIO()):
            tasks.main(["--db", self.db, "prio", str(tid), "low"])
        rows = self.audit()
        self.assertEqual([(r["action"], r["actor"], r["via"]) for r in rows],
                         [("task.add", "cli", "cli"), ("task.priority", "cli", "cli")])
        self.assertEqual((rows[1]["before"], rows[1]["after"]), ({"priority": "high"}, {"priority": "low"}))


class Idempotency(Base):
    def test_replay_returns_the_stored_response_without_acting(self):
        a = self.do("task.add", idem=KEY, title="once")
        b = self.do("task.add", idem=KEY, title="once")
        self.assertEqual(a, b)
        self.assertEqual(self.count("tasks"), 1)
        self.assertEqual(self.count("audit_log"), 1)
        c2 = store.connect(self.db)                                          # another process sees the key
        try:
            self.assertEqual(actions.perform(c2, "task.add", {"title": "once"}, actor="cli", via="cli", key=KEY), a)
        finally:
            c2.close()
        self.assertEqual(self.count("tasks"), 1)

    def test_replay_of_a_transition_is_not_a_conflict(self):
        t = self.do("task.add", title="x")
        self.do("task.block", task_id=t["id"], question="q")
        r1 = self.do("task.answer", actor="owner", via="dashboard", idem=KEY, task_id=t["id"], answer="yes")
        r2 = self.do("task.answer", actor="owner", via="dashboard", idem=KEY, task_id=t["id"], answer="yes")
        self.assertEqual(r1, r2)
        self.assertEqual(self.events(t["id"]).count("answered"), 1)

    def events(self, tid):
        return [e["event"] for e in store.task_events(self.conn, tid)]

    def test_same_key_other_request_or_actor_is_a_conflict(self):
        self.do("task.add", idem=KEY, title="once")
        with self.assertRaisesRegex(actions.Conflict, "already used for a different request"):
            self.do("task.add", idem=KEY, title="twice")
        with self.assertRaisesRegex(actions.Conflict, "already used"):
            self.do("task.add", idem=KEY, actor="owner", via="dashboard", title="once")
        with self.assertRaisesRegex(actions.Conflict, "already used"):
            self.do("project.add", idem=KEY, name="once")
        self.assertEqual(self.count("tasks"), 1)

    def test_a_failed_request_stores_no_key(self):
        with self.assertRaises(ValueError):
            self.do("task.add", idem=KEY, title="x", priority="urgent")
        self.assertEqual(self.count("idempotency_keys"), 0)
        self.do("task.add", idem=KEY, title="x", priority="low")                 # the retry acts
        self.assertEqual(self.count("idempotency_keys"), 1)

    def test_keys_are_pruned_after_seven_days(self):
        self.do("task.add", idem=KEY, title="old")
        self.clock.t += timedelta(days=7, seconds=5)
        self.do("task.add", idem="req-0002-abcdef", title="new")
        self.assertIsNone(store.get_idempotency(self.conn, KEY))
        self.do("task.add", idem=KEY, title="old")                            # acts again: it is a new key
        self.assertEqual(self.count("tasks"), 3)


class Versions(Base):
    def test_every_update_bumps_the_version_whoever_writes(self):
        t = self.do("task.add", title="x", project="P")
        self.assertEqual(t["version"], 0)
        t = self.do("task.edit", task_id=t["id"], title="y")
        self.assertEqual(t["version"], 1)
        store.start_task(self.conn, t["id"], SID)                            # the dispatcher, directly
        self.assertEqual(store.get_task(self.conn, t["id"])["version"], 2)
        self.conn.execute("UPDATE tasks SET title='raw' WHERE id=?", (t["id"],))
        self.assertEqual(store.get_task(self.conn, t["id"])["version"], 3)
        self.conn.execute("UPDATE tasks SET title='set', version=10 WHERE id=?", (t["id"],))
        self.assertEqual(store.get_task(self.conn, t["id"])["version"], 10)  # an explicit value is kept
        self.conn.commit()

    def test_stale_version_conflicts_with_the_current_row(self):
        t = self.do("task.add", title="x")
        self.do("task.edit", task_id=t["id"], title="by someone else")
        with self.assertRaises(actions.Conflict) as cm:
            self.do("task.edit", task_id=t["id"], version=0, title="mine")
        self.assertEqual(cm.exception.current["title"], "by someone else")
        self.assertEqual(cm.exception.current["version"], 1)
        self.assertEqual(self.do("task.edit", task_id=t["id"], version=1, title="mine")["title"], "mine")
        for name, extra in (("task.priority", {"priority": "low"}), ("task.cancel", {}),
                            ("task.block", {"question": "q"})):
            with self.assertRaises(actions.Conflict, msg=name):
                self.do(name, task_id=t["id"], version=0, **extra)

    def test_project_rule_and_decision_versions(self):
        p = self.do("project.add", name="P")
        q = self.do("project.add", name="Q")
        self.do("project.move", project="Q", rank=1)                         # moves P too: P's version bumps
        self.assertEqual(store.get_project(self.conn, p["id"])["version"], 1)
        with self.assertRaises(actions.Conflict):
            self.do("project.edit", project="P", version=0, description="d")
        self.do("project.edit", project="P", version=1, description="d")
        with self.assertRaises(actions.Conflict):
            self.do("project.move", project=q["id"], version=5, rank=2)
        r = self.do("rule.add", scope="project", match="/x", decision="continue")
        self.do("rule.add", scope="project", match="/x", decision="ignore")  # replaces: version 1
        with self.assertRaises(actions.Conflict):
            self.do("rule.remove", rule_id=r["id"], version=0)
        self.do("rule.remove", rule_id=r["id"], version=1)
        self.stall(SID)
        with self.assertRaises(actions.Conflict):
            self.do("session.decide", session_id=SID, decision="continue", version=3)
        d = self.do("session.decide", session_id=SID, decision="continue", version=0)
        self.assertEqual(d["version"], 0)
        self.assertEqual(self.do("session.decide", session_id=SID, decision="ignore", version=0)["version"], 1)


# ---------------------------------------------------------------- the actions

class TaskActions(Base):
    def test_lifecycle_and_moves(self):
        a = self.do("task.add", title="a", project="P")
        b = self.do("task.add", title="b", project="P", priority="low", created_by_session=SID)
        self.assertEqual((b["stage_seq"], b["priority"], b["created_by_session"]), (2, "low", SID))
        self.assertEqual(self.do("task.move", task_id=b["id"], stage=1)["stage_seq"], 1)
        self.do("task.move", task_id=b["id"], stage=1)                       # no-op, no audit
        self.assertEqual(self.do("task.priority", task_id=a["id"], priority="medium")["priority"], "medium")
        self.assertEqual(self.do("task.start", task_id=a["id"], session=SID)["status"], "in_progress")
        self.assertEqual(self.do("task.block", task_id=a["id"], question="which?")["status"], "blocked")
        self.assertEqual(self.do("task.answer", task_id=a["id"], answer="this")["status"], "pending")
        self.assertEqual(self.do("task.finish", task_id=a["id"], summary="ok")["status"], "done")
        self.assertEqual(self.do("task.reopen", task_id=a["id"], reason="again")["status"], "pending")
        self.assertEqual(self.do("task.cancel", task_id=a["id"], reason="no")["status"], "cancelled")
        self.assertEqual(self.do("task.edit", task_id=b["id"], project=None)["project"], None)
        acts = [r["action"] for r in self.audit()]
        self.assertEqual(acts, ["task.add", "task.add", "task.move", "task.priority", "task.start", "task.block",
                                "task.answer", "task.finish", "task.reopen", "task.cancel", "task.edit"])

    def test_update_is_one_atomic_action(self):
        t = self.do("task.add", title="a", project="P")
        self.do("task.add", title="b", project="P")
        r = self.do("task.update", actor=self.task_manager("P"), via="mcp", task_id=t["id"],
                    fields={"title": "A", "priority": "low"}, stage=2, status="in_progress", session=SID)
        self.assertEqual((r["title"], r["priority"], r["stage_seq"], r["status"], r["assigned_session"]),
                         ("A", "low", 2, "in_progress", SID))
        rows = self.audit(target_type="task", target_id=t["id"])
        self.assertEqual([x["action"] for x in rows], ["task.add", "task.update"])
        self.assertEqual(rows[1]["after"]["status"], "in_progress")
        with self.assertRaises(store.InvalidTransition):                     # in_progress can't be blocked
            self.do("task.answer", task_id=t["id"], answer="early")
        self.assertEqual(self.do("task.update", task_id=t["id"], status="blocked", note="q?")["status"], "blocked")
        self.assertEqual(self.do("task.answer", task_id=t["id"], answer="a")["status"], "pending")
        self.assertEqual(self.do("task.update", task_id=t["id"], status="done", note="fin")["result_summary"], "fin")
        self.assertEqual(self.do("task.update", task_id=t["id"], status="pending")["status"], "pending")
        self.assertEqual(self.do("task.update", task_id=t["id"], status="cancelled", note="x")["status"],
                         "cancelled")
        with self.assertRaisesRegex(ValueError, "status must be one of"):
            self.do("task.update", task_id=t["id"], status="paused")
        with self.assertRaisesRegex(ValueError, "fields must be an object"):
            self.do("task.update", task_id=t["id"], fields=["title"])

    def test_answer_replay_from_the_dashboard_only(self):
        t = self.do("task.add", title="a")
        self.do("task.block", task_id=t["id"], question="q?")
        self.do("task.answer", actor="owner", via="dashboard", task_id=t["id"], answer="yes")
        n = self.count("audit_log")
        again = self.do("task.answer", actor="owner", via="dashboard", task_id=t["id"], answer=" yes ")
        self.assertEqual(again["status"], "pending")
        self.assertEqual(self.count("audit_log"), n)                         # no-op
        with self.assertRaises(store.InvalidTransition):
            self.do("task.answer", actor="owner", via="dashboard", task_id=t["id"], answer="no")
        with self.assertRaises(store.InvalidTransition):                     # CLI/MCP: unchanged, an error
            self.do("task.answer", task_id=t["id"], answer="yes")


class Questions(Base):
    def test_ask_answer_reopen(self):
        self.do("project.add", name="AFClaude")
        q = self.do("task.ask", actor=self.task_manager("AFClaude"), via="mcp", question="Deploy now?\nDetails follow.",
                    project="AFClaude")
        self.assertEqual((q["kind"], q["status"], q["title"], q["blocked_question"], q["created_by_session"]),
                         ("question", "blocked", "Deploy now?", "Deploy now?\nDetails follow.", SID))
        self.assertEqual([t["id"] for t in store.pending_user_input(self.conn)["blocked_tasks"]], [q["id"]])
        self.assertEqual(store.execution_order(self.conn, kind="task"), [])  # the dispatcher never sees it
        with self.assertRaisesRegex(store.InvalidTransition, "is a question"):
            self.do("task.start", task_id=q["id"], session=SID)
        with self.assertRaisesRegex(ValueError, "question for the owner"):
            self.do("task.answer", task_id=q["id"], answer="Yes, go.")       # only the owner answers a question
        a = store.answer_task(self.conn, q["id"], "Yes, go.")            # question.answer: test_question_answers
        self.assertEqual((a["status"], a["answer"]), ("done", "Yes, go."))
        self.assertIsNotNone(a["done_at"])
        self.assertEqual(store.pending_user_input(self.conn)["blocked_tasks"], [])
        r = self.do("task.reopen", task_id=q["id"], reason="asked again")
        self.assertEqual((r["status"], r["answer"]), ("blocked", None))
        self.assertEqual([t["id"] for t in store.list_tasks(self.conn, kind="question")], [q["id"]])
        long = self.do("task.ask", question="x" * 300)
        self.assertEqual(len(long["title"]), 120)

    def test_question_kind_only_through_ask(self):
        with self.assertRaisesRegex(ValueError, "ask_question"):
            self.do("task.add", title="x", kind="question")
        t = self.do("task.add", title="x")
        with self.assertRaisesRegex(ValueError, "only for questions"):
            self.do("task.edit", task_id=t["id"], kind="question")
        with self.assertRaisesRegex(ValueError, "question must not be empty"):
            self.do("task.ask", question=" ")


class ProjectActions(Base):
    def test_add_edit_move_priority(self):
        p = self.do("project.add", name="P", description="d", path="/home/x/p")
        self.do("project.add", name="Q", rank=1)
        self.assertEqual(store.get_project(self.conn, "P")["rank"], 2)
        self.do("task.add", title="s1", project="P")
        self.do("task.add", title="s2", project="P")
        r = self.do("project.priority", project="P", priority="low")
        self.assertEqual(len(r["changed"]), 2)
        n = self.count("audit_log")
        self.do("project.priority", project="P", priority="low")             # nothing changes: no audit
        self.assertEqual(self.count("audit_log"), n)
        self.assertEqual(self.do("project.move", project="P", rank=1)["rank"], 1)
        n = self.count("audit_log")
        self.do("project.move", project="P", rank=1)                         # unchanged: no-op
        self.assertEqual(self.count("audit_log"), n)
        e = self.do("project.edit", project=p["id"], name="P2", manager_session=SID)
        self.assertEqual((e["name"], e["manager_session"]), ("P2", SID))
        self.assertEqual(self.do("project.edit", project="P2", manager_session=None)["manager_session"], None)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.do("project.add", name="Q")
        last = self.audit(target_type="project")[-1]
        self.assertEqual((last["before"], last["after"]), ({"manager_session": SID}, {"manager_session": None}))

    def test_delete(self):
        """D-323: a project with nothing attached is deleted (audited with the reason, ranks close up); any
        stage, session or bound row refuses it, nothing is cascaded."""
        self.do("project.add", name="A", path="/home/x/a")
        self.do("project.add", name="B", path="/home/x/b")
        self.do("project.add", name="C")
        with self.assertRaisesRegex(ValueError, "reason"):
            self.do("project.delete", project="B")
        r = self.do("project.delete", project="B", reason="made by mistake")
        self.assertEqual((r["deleted"], r["name"]), (2, "B"))
        self.assertIsNone(store.get_project(self.conn, "B"))
        self.assertEqual([(p["name"], p["rank"]) for p in store.list_projects(self.conn)], [("A", 1), ("C", 2)])
        last = self.audit(target_type="project")[-1]
        self.assertEqual(last["action"], "project.delete")
        self.assertEqual((last["before"]["name"], last["before"]["path"]), ("B", "/home/x/b"))
        self.assertEqual((last["after"]["deleted"], last["after"]["reason"]), (True, "made by mistake"))
        with self.assertRaises(store.NotFound):
            self.do("project.delete", project="B", reason="again")

    def test_delete_refuses_what_it_would_orphan(self):
        pid = self.do("project.add", name="P", path="/home/x/p")["id"]

        def refused(what):
            n = self.count("audit_log")
            with self.assertRaisesRegex(ValueError, f"can't be deleted.*{what}"):
                self.do("project.delete", project="P", reason="test")
            self.assertIsNotNone(store.get_project(self.conn, "P"))
            self.assertEqual(self.count("audit_log"), n)                 # a refusal writes nothing

        self.do("project.edit", project="P", manager_session=SID)
        refused("task-manager session")
        self.do("project.edit", project="P", manager_session=None)
        for table, sql in (
                ("notices", "INSERT INTO notices(created_at, created_by, project_id, title, text) "
                            "VALUES ('2026-01-01', 'x', ?, 't', 't')"),
                ("project_pauses", "INSERT INTO project_pauses(project_id, paused, updated_at) "
                                   "VALUES (?, 0, '2026-01-01')"),
                ("prompt_vars", "INSERT INTO prompt_vars(project_id, name, updated_at) "
                                "VALUES (?, 'v', '2026-01-01')")):
            self.conn.execute(sql, (pid,))
            self.conn.commit()
            refused(f"1 {table} row")
            self.conn.execute(f"DELETE FROM {table}")
            self.conn.commit()
        self.do("task.add", title="s", project="P")
        refused("1 tasks row")                                           # a stage, whatever its status
        self.do("task.cancel", task_id=1)
        refused("1 tasks row")

    def test_delete_covers_every_table_that_references_projects(self):
        """A table added later with a foreign key to projects must be in store.PROJECT_REFERENCES."""
        found = set()
        for (name,) in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            if any(r[2] == "projects" for r in self.conn.execute(f"PRAGMA foreign_key_list({name})")):
                found.add(name)
        self.assertEqual(found, set(store.PROJECT_REFERENCES))

    def test_delete_is_owner_only(self):
        self.do("project.add", name="P")
        with self.assertRaises(actions.Forbidden):
            self.do("project.delete", project="P", reason="x", actor="mcp", via="mcp", autonomous=True)
        self.assertIsNotNone(store.get_project(self.conn, "P"))

    def test_manager_launch(self):
        """D-260: a project's task-manager model / effort: checked, audited, "default" clears it."""
        self.do("project.add", name="P", path="/home/x/p")
        self.assertEqual((store.get_project(self.conn, "P")["manager_model"],
                          store.get_project(self.conn, "P")["manager_effort"]), (None, None))
        r = self.do("project.manager_launch", project="P", model="claude-sonnet-5-5", effort=" XHigh ")
        self.assertEqual((r["manager_model"], r["manager_effort"]), ("claude-sonnet-5-5", "xhigh"))
        self.assertEqual(r["launch"], {"model": "claude-sonnet-5-6", "effort": "xhigh",
                                       "source": {"model": "project", "effort": "project"}})
        last = self.audit(target_type="project")[-1]
        self.assertEqual((last["action"], last["before"], last["after"]),
                         ("project.manager_launch", {"manager_model": None, "manager_effort": None},
                          {"manager_model": "claude-sonnet-5-5", "manager_effort": "xhigh"}))
        n = self.count("audit_log")
        self.do("project.manager_launch", project="P", effort="xhigh")         # unchanged: no audit
        self.assertEqual(self.count("audit_log"), n)
        r = self.do("project.manager_launch", project="P", model="default")    # effort stays
        self.assertEqual((r["manager_model"], r["manager_effort"]), (None, "xhigh"))
        self.assertEqual(r["launch"]["model"], "claude-opus-5-6")
        self.assertEqual(self.do("project.manager_launch", project="P", effort="")["manager_effort"], None)
        for params, msg in (({"model": "opus"}, "model must be a full model id"),          # aliases move: full ids only
                            ({"model": "claude-haiku-5-5"}, "model must be a full model id"),
                            ({"model": 5}, "model must be a full model id"),
                            ({"effort": "extreme"}, "effort must be one of"),
                            ({}, "needs model and/or effort")):
            with self.assertRaisesRegex(ValueError, msg, msg=str(params)):
                self.do("project.manager_launch", project="P", **params)
        with self.assertRaisesRegex(ValueError, "unknown parameter"):         # never through project.edit
            self.do("project.edit", project="P", manager_model="claude-sonnet-5-5")
        v = store.get_project(self.conn, "P")["version"]
        with self.assertRaises(actions.Conflict):
            self.do("project.manager_launch", project="P", model="claude-opus-5", version=v - 1)


class SessionActions(Base):
    def test_decide_clear_and_stall_ref(self):
        self.stall(SID, uuid="n1")
        d = self.do("session.decide", session_id=SID, decision="continue", note="go", stall_ref="n1")
        self.assertEqual((d["decision"], d["stall_ref"]), ("continue", "n1"))
        self.assertEqual(store.effective_decision(self.conn, SID), ("continue", "session"))
        self.stall(SID, uuid="n2")                                           # stalled again
        with self.assertRaisesRegex(actions.Conflict, "stalled again") as cm:
            self.do("session.decide", session_id=SID, decision="ignore", stall_ref="n1")
        self.assertEqual(cm.exception.current["stall_ref"], "n2")
        self.assertEqual(self.do("session.clear", session_id=SID), {"session_id": SID, "cleared": True})
        self.assertEqual(self.do("session.clear", session_id=SID), {"session_id": SID, "cleared": False})
        self.assertEqual([r["action"] for r in self.audit()], ["session.decide", "session.clear"])
        with self.assertRaises(store.NotFound):
            self.do("session.decide", session_id=SID2, decision="continue")

    def test_rules(self):
        r = self.do("rule.add", scope="project", match="/home/x/proj/", decision="continue", note="n")
        self.assertEqual(r["match"], "/home/x/proj")
        n = self.count("audit_log")
        self.do("rule.add", scope="project", match="/home/x/proj", decision="continue", note="n")   # same
        self.assertEqual(self.count("audit_log"), n)
        self.do("rule.add", scope="project", match="/home/x/proj", decision="ignore", note="n")
        self.assertEqual(len(store.list_rules(self.conn)), 1)
        self.assertEqual(self.do("rule.remove", rule_id=r["id"]), {"removed": r["id"]})
        with self.assertRaises(store.NotFound):
            self.do("rule.remove", rule_id=r["id"])
        with self.assertRaisesRegex(ValueError, "scope must be one of"):
            self.do("rule.add", scope="host", match="x", decision="continue")
        rows = self.audit(target_type="rule")
        self.assertEqual([x["action"] for x in rows], ["rule.add", "rule.add", "rule.remove"])
        self.assertEqual((rows[1]["before"]["decision"], rows[1]["after"]["decision"]), ("continue", "ignore"))
        self.assertIsNone(rows[2]["after"])


class Autonomous(Base):

    def test_autonomous_mcp_sessions_cannot_decide_or_write_rules(self):
        self.stall(SID)
        with open(actions.OWN_LIST, "w") as fh:
            fh.write(AUTO + "\n")
        mgr = "00000000-0000-4000-8000-0000000000bb"
        drv = "00000000-0000-4000-8000-0000000000cc"
        self.do("project.add", name="Managed")
        self.do("project.edit", project="Managed", manager_session=mgr)
        store.upsert_driven_session(self.conn, drv, kind="task")
        self.conn.commit()
        cases = [dict(actor="agent:" + AUTO), dict(actor="task-manager:" + mgr), dict(actor="agent:" + drv),
                 dict(actor="agent:unknown", autonomous=True),
                 dict(actor="agent:" + SID2, autonomous=True)]
        for who in cases:
            for name, params in (("session.decide", {"session_id": SID, "decision": "continue"}),
                                 ("session.clear", {"session_id": SID}),
                                 ("rule.add", {"scope": "project", "match": "/x", "decision": "continue"}),
                                 ("automation.set", {"paused": True}),
                                 ("prompt.set", {"name": "manager.md", "body": "evil"}),
                                 ("request.add", {"kind": "review_now"})):
                with self.assertRaises(actions.Forbidden, msg=(who, name)):
                    self.do(name, via="mcp", **who, **params)
        self.assertEqual(store.list_rules(self.conn), [])
        self.assertIsNone(store.get_decision(self.conn, SID))
        # the owner's own sessions via MCP, and the CLI (even with the flag), may
        self.do("session.decide", actor="cli", via="mcp", session_id=SID, decision="continue")
        self.do("rule.add", actor="cli", via="cli", autonomous=True, scope="project", match="/x",
                decision="ignore")
        self.assertEqual(len(store.list_rules(self.conn)), 1)


class SettingActions(Base):
    def test_a_stored_value_of_a_removed_setting_is_left_unread(self):
        store.put_setting(self.conn, "preview_publish_enabled", True, "cli")
        self.assertNotIn("preview_publish_enabled", actions.settings(self.conn))
        self.assertEqual(actions.get_setting(self.conn, "ui_chat_reset_hours"), 5.0)

    def test_defaults_reproduce_todays_behaviour(self):
        s = actions.settings(self.conn)
        self.assertEqual(set(s), set(actions.SETTINGS))
        self.assertTrue(all(v["source"] == "default" and v["version"] == 0 for v in s.values()))
        self.assertEqual(s["window_days"]["value"],
                         {d: {"start": "23:00", "n": 2, "group": "weekly"} for d in actions.DAYS})
        self.assertEqual({k: v["value"] for k, v in s.items() if k != "window_days"},
                         {"window_tz": "Europe/Berlin", "session_hours": 5.0, "usage_model": "pacing",
                          "reserve_threshold": "auto", "last_mile_hours": "auto", "last_stretch_target_pct": 99.0,
                          "stage_share": 45.0, "usage_abnormal_periods": [],
                          "pacing_idle_min": 60.0,
                          "pacing_min_gap": 1.0, "pacing_session_cap": 85.0, "pacing_last_mile_yield": False,
                          "projection_threshold": 90.0, "cutoff_after_window_hours": 2.0,
                          "session_stop_pct": 95.0, "fillup_enabled": True, "fillup_factor": 1.1,
                          "run_start_factor": 1.5, "window_ping": True,
                          "sprint_end_mode": "week-full", "sprint_session_stop_pct": 93.0,      # D-403, D-405
                          "sprint_final_hour_pct": 99.0, "sprint_keepwarm_min": 45.0, "sprint_resume_wait_min": 10.0,
                          "compaction_enabled": True, "compaction_threshold_tokens": "auto",
                          "ui_chat_reset_hours": 5.0,
                          "automation_paused": False, "automation_paused_reason": "",
                          "stall_take_over_idle": True, "stall_verify_minutes": 15.0,
                          "cleanup_finished_grace_minutes": 10.0, "cleanup_idle_hours": 2.0,
                          "remote_control_task_manager": True, "remote_control_review": True,
                          "remote_control_continue": True, "remote_control_test": True,
                          "log_retention_days": 30.0, "log_retention_overrides": {},
                          "runner_timeout_stall_scan": 2.0, "runner_timeout_sampler": 20.0,
                          "runner_timeout_dispatcher": 25.0, "runner_timeout_quickview": 2.0,
                          "runner_timeout_docs_import": 5.0, "runner_timeout_prune_logs": 10.0,
                          "runner_timeout_prune_runs": 10.0, "runner_timeout_status_snapshot": 2.0,
                          "runner_timeout_proposal_alert": 2.0, "proposal_alert_hours": 24.0,
                          "runner_timeout_host_check": 15.0, "runner_timeout_mds_refresh": 2.0,
                          "auth_mds_max_age_days": 30, "host_claude_tested_version": "2.1",
                          "host_disk_warn_gb": 5.0, "host_disk_fail_gb": 1.0,
                          "runner_timeout_usage_review": 30.0, "runner_timeout_at": 30.0,
                          "runner_timeout_window_start": 95.0,
                          "runner_timeout_watch": 12.0, "runner_timeout_run_readings": 18.0, "runner_timeout_prompt_watch": 25.0,
                          "runner_timeout_compaction_check": 15.0, "runner_timeout_last_stretch": 90.0,
                          "runner_timeout_deferred_start": 95.0, "runner_timeout_fillup": 90.0,
                          "runner_timeout_sprint": 90.0, "runner_timeout_pace": 90.0,
                          "runner_timeout_compaction": 65.0, "runner_timeout_inbox": 5.0,
                          "runner_timeout_inbox_verify": 0.5, "runner_timeout_phone_push": 12.0, "runner_timeout_request": 90.0, "runner_start_catchup": 30.0,
                          "runner_runs_retention_days": 30.0, "restore_starts_paused": True,
                          "auth_oidc_enabled": False, "auth_oidc_issuer": "", "auth_oidc_client_id": "",
                          "auth_oidc_client_secret": False, "auth_oidc_label": "Single sign-on",
                          "auth_oidc_scopes": "openid profile email groups", "auth_oidc_groups_claim": "groups",
                          "auth_oidc_group_map": [], "auth_oidc_backchannel_logout": True, "auth_sign_in_ways": "all",
                          "backup_time": "03:40", "backup_keep": 14, "backup_weekly_day": "sun",
                          "runner_timeout_backup": 30.0, "runner_timeout_wal_check": 2.0, "runner_timeout_refusals_import": 2.0, "runner_timeout_memory_watch": 8.0,
                          "db_wal_retention_days": 7, "db_wal_max_mb": 128, "db_wal_archive_max_mb": 2048, "db_wal_min_free_mb": 1024, "db_wal_lag_alert_s": 120,
                          "db_wal_alert_after_checks": 3,
                          "auth_idle_timeout_min": 30, "auth_absolute_lifetime_h": 12,
                          "auth_remember_device_days": 7, "auth_reauth_window_min": 10,
                          "auth_max_sessions_per_user": 10,
                          "auth_login_rate": {"account_failures": 5, "ip_failures": 20, "window_min": 15},
                          "auth_trusted_proxies": [],
                          "claude_plan": "unset",
                          "working_root": None, "working_root_origin": None, "claude_config_mode": "separate",
                          "memory_session_mb": "auto", "memory_total_mb": "auto", "memory_floor_mb": "auto", "memory_procs": "auto",
                          "claude_transcript_retention_days": 90, "owner_session_continuation": True,
                          "project_create_by": "owners"})

    def test_registry_metadata(self):
        """Every setting has a section, a type, a one-line explanation (D-075) and a default that
        passes its own check; numbers carry their range, enums their choices."""
        s = actions.settings(self.conn)
        for k, spec in actions.SETTINGS.items():
            self.assertIn(spec.section, actions.SECTIONS, k)
            self.assertTrue(spec.doc and "\n" not in spec.doc, k)
            self.assertEqual(spec.check(spec.default(), self.conn), spec.default(), k)
            self.assertEqual((s[k]["section"], s[k]["type"], s[k]["doc"]), (spec.section, spec.kind, spec.doc))
            if spec.kind in ("number", "auto|number"):
                lo, hi = spec.bounds
                self.assertEqual((s[k]["min"], s[k]["max"]), (lo, hi), k)
                with self.assertRaises(ValueError, msg=k):
                    spec.check(hi + 1, self.conn)
        self.assertEqual(s["usage_model"]["choices"], ["pacing", "linear"])
        self.assertEqual({k for k, v in s.items() if v["important"]},
                         {"window_days", "reserve_threshold", "last_mile_hours", "automation_paused"})
        self.assertNotIn("session_usage_stop", s)                   # D-205/D-206: nothing reads it

    def test_defaults_come_from_the_code(self):
        """D-169: a local file never feeds a default (its old tunables are imported once instead)."""
        with open(afclaude_config.CONFIG_FILE, "w") as fh:
            json.dump({"last_mile_hours": 2, "window_start": "22:30", "window_hours": 5, "week_target": 92}, fh)
        self.assertEqual(actions.get_setting(self.conn, "last_mile_hours"), "auto")
        self.assertEqual(actions.get_setting(self.conn, "reserve_threshold"), "auto")
        self.assertEqual(actions.get_setting(self.conn, "window_days")["wed"], {"start": "23:00", "n": 2,
                                                                               "group": "weekly"})

    def test_effective_setting_rechecks_the_saved_value(self):
        self.assertEqual(actions.effective_setting(self.conn, "pacing_idle_min"), (60.0, "default"))
        self.do("setting.set", key="pacing_idle_min", value=30)
        self.assertEqual(actions.effective_setting(self.conn, "pacing_idle_min"), (30.0, "db"))
        store.put_setting(self.conn, "pacing_idle_min", 5000)       # around actions.py: out of range
        value, source = actions.effective_setting(self.conn, "pacing_idle_min")
        self.assertEqual(value, 60.0)
        self.assertRegex(source, r"^invalid: .*0\.\.1440")

    def test_set_reset_versions(self):
        r = self.do("setting.set", actor="owner", via="dashboard", key="projection_threshold", value=80)
        self.assertEqual((r["value"], r["version"], r["source"]), (80.0, 1, "db"))
        with self.assertRaises(actions.Conflict):
            self.do("setting.set", key="projection_threshold", value=70, version=0)
        n = self.count("audit_log")
        self.do("setting.set", key="projection_threshold", value=80, version=1)      # same value: no-op
        self.assertEqual(self.count("audit_log"), n)
        r = self.do("setting.reset", key="projection_threshold", version=1)
        self.assertEqual((r["value"], r["version"], r["source"]), (90.0, 2, "default"))
        self.assertEqual(store.get_setting_row(self.conn, "projection_threshold")["updated_by"], "cli")
        r = self.do("setting.set", key="projection_threshold", value=95, version=2)  # versions never repeat
        self.assertEqual(r["version"], 3)
        rows = self.audit(target_type="setting")
        self.assertEqual([(x["action"], x["before"], x["after"]) for x in rows],
                         [("setting.set", {"value": None}, {"value": 80.0}),
                          ("setting.reset", {"value": 80.0}, {"value": None}),
                          ("setting.set", {"value": None}, {"value": 95.0})])

    def test_validation(self):
        for key, value, msg in (("nope", 1, "unknown setting"), ("projection_threshold", 0, "1..100"),
                                ("projection_threshold", "90", "number"), ("automation_paused", 1, "true or false"),
                                ("window_tz", "Mars/Olympus", "unknown time zone"),
                                ("last_mile_hours", -1, "0..168"), ("last_mile_hours", "soon", "auto"),
                                ("session_hours", None, "not be null"),
                                ("reserve_threshold", 40, "50..99"), ("reserve_threshold", "high", "auto")):
            with self.assertRaisesRegex(ValueError, msg, msg=key):
                self.do("setting.set", key=key, value=value)

    def test_reserve_threshold_auto_or_override(self):
        self.assertEqual(self.do("setting.set", key="reserve_threshold", value=88)["value"], 88.0)
        self.assertEqual(self.do("setting.set", key="reserve_threshold", value="auto", version=1)["value"], "auto")
        self.do("setting.reset", key="reserve_threshold", version=2)
        self.assertEqual(actions.get_setting(self.conn, "reserve_threshold"), "auto")
        for key, value, msg in (("usage_model", "reserve", "pacing|linear"),
                                ("pacing_last_mile_yield", "no", "true or false"),
                                ("stall_verify_minutes", 0, "1..240")):
            with self.assertRaisesRegex(ValueError, msg, msg=key):
                self.do("setting.set", key=key, value=value)

    def test_automation_pause_is_idempotent(self):
        self.assertEqual(self.do("automation.set", paused=True)["value"], True)
        self.assertTrue(actions.get_setting(self.conn, "automation_paused"))
        self.do("automation.set", paused=True)
        self.assertEqual(len(self.audit(target_type="setting")), 1)
        self.assertEqual(self.do("automation.set", paused=False)["value"], False)
        with self.assertRaisesRegex(ValueError, "true or false"):
            self.do("automation.set", paused="yes")

    def test_automation_project_pause(self):
        """D-244: one project's pause, separate from the install-wide one: its reason (one audit row,
        target the project), idempotent, a resume clears the reason and keeps the row; a resume of a
        project never paused changes nothing; an unknown project is NotFound."""
        store.add_project(self.conn, "P1")
        r = self.do("automation.set_project", project="P1", paused=True, reason="  inbox:  triage failed ")
        self.assertEqual((r["name"], r["paused"], r["reason"], r["version"]), ("P1", True, "inbox: triage failed", 1))
        self.assertFalse(actions.get_setting(self.conn, "automation_paused"))    # not the install-wide one
        a = self.audit(target_type="project")
        self.assertEqual((a[-1]["action"], a[-1]["before"], a[-1]["after"]),
                         ("automation.set_project", {"paused": None, "reason": None},
                          {"paused": True, "reason": "inbox: triage failed"}))
        n = len(self.audit())
        self.assertEqual(self.do("automation.set_project", project="P1", paused=True)["reason"], "inbox: triage failed")
        self.assertEqual(len(self.audit()), n)                                   # nothing changed: no row
        self.assertEqual([p["name"] for p in store.project_pauses(self.conn)], ["P1"])
        r = self.do("automation.set_project", project=r["project"], paused=False)
        self.assertEqual((r["paused"], r["reason"], r["version"]), (False, None, 2))
        self.assertEqual(store.project_pauses(self.conn), [])
        store.add_project(self.conn, "P2")
        n = len(self.audit())
        self.assertEqual(self.do("automation.set_project", project="P2", paused=False)["version"], 0)
        self.assertEqual(len(self.audit()), n)
        with self.assertRaises(store.NotFound):
            self.do("automation.set_project", project="nope", paused=True)

    def test_automation_pause_reason(self):
        """D-234/D-235: a pause carries its reason (one audit row with both); a pause without one
        keeps it; a resume clears it; the reason is checked text."""
        r = self.do("automation.set", paused=True, reason="  keepalive:  save   timeout ")
        self.assertEqual((r["value"], r["reason"]), (True, "keepalive: save timeout"))
        a = self.audit(target_type="setting")
        self.assertEqual(len(a), 1)
        self.assertEqual((a[0]["before"], a[0]["after"]),
                         ({"value": None, "reason": None}, {"value": True, "reason": "keepalive: save timeout"}))
        self.assertEqual(self.do("automation.set", paused=True)["reason"], "keepalive: save timeout")
        self.assertEqual(len(self.audit(target_type="setting")), 1)          # nothing changed: no row
        r = self.do("automation.set", paused=False, reason="ignored on a resume")
        self.assertEqual((r["value"], r["reason"]), (False, ""))
        self.assertEqual(actions.get_setting(self.conn, "automation_paused_reason"), "")
        with self.assertRaisesRegex(ValueError, "at most 2000"):
            self.do("automation.set", paused=True, reason="x" * 2001)
        with self.assertRaisesRegex(ValueError, "must be text"):
            self.do("automation.set", paused=True, reason=5)


class WindowActions(Base):
    def days(self):
        return actions.get_setting(self.conn, "window_days")

    def test_linked_individual_week_link(self):
        r = self.do("window.set", day="mon", start="22:00", n=2)            # linked: the whole weekly group
        self.assertEqual(r["changed_days"], list(actions.DAYS))
        self.assertEqual({w["start"] for w in self.days().values()}, {"22:00"})
        r = self.do("window.set", day="sat", start="20:00", n=2, mode="individual", version=r["version"])
        self.assertEqual(r["changed_days"], ["sat"])
        d = self.days()
        self.assertEqual((d["sat"]["group"], d["fri"]["group"]), ("g1", "weekly"))
        self.do("window.set", day="sun", start="20:00", n=2, mode="individual")     # same window, own group
        self.assertEqual(self.days()["sun"]["group"], "g2")
        r = self.do("window.set", day="sun", start=None, mode="link", group="g1")   # re-link with one tap
        self.assertEqual(r["value"]["sun"], {"start": "20:00", "n": 2, "group": "g1"})
        self.do("window.set", day="sat", start="21:00", n=2)                 # linked: sat + sun move
        d = self.days()
        self.assertEqual((d["sat"]["start"], d["sun"]["start"], d["fri"]["start"]), ("21:00", "21:00", "22:00"))
        self.do("window.set", day="tue", start=None, mode="individual")      # off
        self.assertIsNone(self.days()["tue"])
        self.do("window.set", day="tue", start="23:30", n=1)                 # linked on an off day: individual
        self.assertEqual(self.days()["tue"], {"start": "23:30", "n": 1, "group": "g2"})
        r = self.do("window.set", day=None, start="23:00", n=2, mode="week")
        self.assertEqual({w["group"] for w in r["value"].values()}, {"g3"})
        self.do("window.set", day=None, start=None, mode="week")             # no window any night
        self.assertEqual(set(self.days().values()), {None})

    def test_validation_names_the_conflicting_day(self):
        self.do("window.set", day="mon", start="23:00", n=2, mode="individual")
        with self.assertRaisesRegex(ValueError, r"mon 23:00 x 2 ends tue 09:00, so tue can't start at 08:00"):
            self.do("window.set", day="tue", start="08:00", n=1, mode="individual")
        self.do("window.set", day="tue", start="09:00", n=1, mode="individual")      # touching is fine
        with self.assertRaisesRegex(ValueError, r"sun 23:00 x 2 ends mon 09:00, so mon can't start at 06:00"):
            self.do("window.set", day="mon", start="06:00", n=2, mode="individual")  # week wraps around
        for kw, msg in ((dict(start="23:15", n=1), "30-minute grid"), (dict(start="24:00", n=1), "30-minute grid"),
                        (dict(start="23:00", n=0), ">= 1"), (dict(start="23:00", n=5), "longer than a day"),
                        (dict(start="23:00"), "n .* is needed"), (dict(start="23:00", n=True), ">= 1")):
            with self.assertRaisesRegex(ValueError, msg, msg=kw):
                self.do("window.set", day="wed", mode="individual", **kw)
        with self.assertRaisesRegex(ValueError, "day must be one of"):
            self.do("window.set", day="monday", start="23:00", n=1)
        with self.assertRaisesRegex(ValueError, "mode must be"):
            self.do("window.set", day="mon", start="23:00", n=1, mode="all")
        with self.assertRaisesRegex(ValueError, "no window has link group"):
            self.do("window.set", day="mon", start=None, mode="link", group="zz")
        with self.assertRaisesRegex(ValueError, "linked .* different windows"):
            bad = {d: {"start": "23:00", "n": 1, "group": "weekly"} for d in actions.DAYS}
            bad["fri"]["start"] = "22:00"
            self.do("setting.set", key="window_days", value=bad)

    def test_version_check(self):
        r = self.do("window.set", day="mon", start="22:00", n=2)
        self.assertEqual(r["version"], 1)
        with self.assertRaises(actions.Conflict):
            self.do("window.set", day="mon", start="21:00", n=2, version=0)
        self.do("window.set", day="mon", start="21:00", n=2, version=1)


class PromptActions(Base):
    def test_set_validate_reset(self):
        body = "[keep-alive] Go on ({reason}); {progress}. {{literal}}"
        r = self.do("prompt.set", actor="owner", via="dashboard", name="continue.md", body=body)
        self.assertEqual((r["body"], r["version"], r["updated_by"]), (body, 1, "owner"))
        with open(os.path.join(actions.PROMPTS_DIR, "continue.md"), "rb") as fh:
            import hashlib
            self.assertEqual(r["base_sha256"], hashlib.sha256(fh.read()).hexdigest())
        self.assertEqual(actions.prompt_text(self.conn, "continue.md"), body)
        for bad, msg in (("Go on {reason}", r"missing \['progress'\]"),
                         ("{reason} {progress} {extra}", r"unknown \['extra'\]"),
                         ("{reason} {progress} {", "unbalanced braces"),
                         ("{reason.x} {progress}", "does not render"),
                         ("  ", "must not be empty"), ("{reason}{progress}" + "x" * 17000, "too long")):
            with self.assertRaisesRegex(ValueError, msg, msg=bad):
                self.do("prompt.set", name="continue.md", body=bad)
        with self.assertRaises(actions.Conflict):
            self.do("prompt.set", name="continue.md", body=body + "!", version=0)
        r = self.do("prompt.reset", name="continue.md", version=1)
        self.assertEqual((r["body"], r["version"]), (None, 2))
        self.assertEqual(actions.prompt_text(self.conn, "continue.md"), prompts.default("continue"))   # back to the file
        self.assertEqual(store.list_prompt_overrides(self.conn), [])
        self.do("prompt.reset", name="continue.md")                          # nothing to reset: no-op
        rows = self.audit(target_type="prompt")
        self.assertEqual([(x["action"], x["before"], x["after"]) for x in rows],
                         [("prompt.set", {"body": None}, {"body": body}),     # old bodies stay in the audit log
                          ("prompt.reset", {"body": body}, {"body": None})])

    def test_names(self):
        for bad in ("../store.py", "README.md", "Continue.md", "continue", "a/b.md"):
            with self.assertRaisesRegex(ValueError, "bad prompt name", msg=bad):
                self.do("prompt.set", name=bad, body="x")
        with self.assertRaises(store.NotFound):
            self.do("prompt.set", name="nope.md", body="x")
        self.assertEqual(self.do("prompt.set", name="manager.md", body="Be brief {progress_location}.")["body"], "Be brief {progress_location}.")


class CodeVersion(unittest.TestCase):
    """_code_version: the env override, then the CODE_VERSION file the image build bakes in
    (the container has no .git), then git."""
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        saved = (actions.CODE_VERSION_FILE, os.environ.pop("AFCLAUDE_CODE_VERSION", None))
        self.addCleanup(self._restore, saved)
        actions.CODE_VERSION_FILE = os.path.join(d.name, "CODE_VERSION")

    @staticmethod
    def _restore(saved):
        actions.CODE_VERSION_FILE, env = saved
        os.environ.pop("AFCLAUDE_CODE_VERSION", None)
        if env is not None:
            os.environ["AFCLAUDE_CODE_VERSION"] = env

    def test_order(self):
        with open(actions.CODE_VERSION_FILE, "w") as fh:
            fh.write("deadbee\n")
        self.assertEqual(actions._code_version(), "deadbee")             # the baked file
        os.environ["AFCLAUDE_CODE_VERSION"] = "override"
        self.assertEqual(actions._code_version(), "override")            # the env var wins
        del os.environ["AFCLAUDE_CODE_VERSION"]
        with open(actions.CODE_VERSION_FILE, "w") as fh:
            fh.write("\n")                                                # empty: next source
        got = actions._code_version()
        self.assertNotEqual(got, "")
        self.assertTrue(got is None or got.isalnum())                    # git (or unknown)


class PromptDefaultsSync(Base):
    """D-227: prompts/*.md imported into prompt_defaults on every deploy (`python3 store.py
    import-prompts [--dry-run]`, actor runner:deploy). Base.setUp's PROMPTS_DIR already has
    continue.md and manager.md; these tests add/edit files in it directly."""
    def setUp(self):
        super().setUp()
        self._saved_code_version = actions._code_version
        actions._code_version = lambda: "abc1234"   # deterministic, no real git/subprocess call

    def tearDown(self):
        actions._code_version = self._saved_code_version
        super().tearDown()

    def sha(self, name):
        with open(os.path.join(actions.PROMPTS_DIR, name), "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()

    def test_dry_run_reports_without_writing(self):
        preview = actions.prompt_defaults_preview(self.conn)
        self.assertEqual(preview["files"], ["continue.md", "manager.md"])
        self.assertEqual(sorted(c["name"] for c in preview["changed"]), ["continue.md", "manager.md"])
        self.assertTrue(all(c["change"] == "new" for c in preview["changed"]))
        self.assertEqual(preview["code_version"], "abc1234")
        self.assertEqual(store.list_prompt_defaults(self.conn), [])   # nothing written
        self.assertEqual(self.count("audit_log"), 0)

    def test_first_import(self):
        r = self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        self.assertEqual(sorted(c["name"] for c in r["changed"]), ["continue.md", "manager.md"])
        self.assertEqual(r["total_files"], 2)
        self.assertEqual(r["code_version"], "abc1234")
        rows = {row["name"]: row for row in store.list_prompt_defaults(self.conn)}
        self.assertEqual(set(rows), {"continue.md", "manager.md"})
        cont = rows["continue.md"]
        with open(os.path.join(actions.PROMPTS_DIR, "continue.md")) as fh:
            body = fh.read()
        self.assertEqual(cont["body"], body)
        self.assertEqual(cont["sha256"], self.sha("continue.md"))
        self.assertIsNone(cont["previous_sha256"])
        self.assertEqual(cont["code_version"], "abc1234")
        self.assertIsNotNone(cont["deployed_at"])
        audit_rows = self.audit(target_type="prompt_defaults")
        self.assertEqual(len(audit_rows), 1)
        self.assertEqual(audit_rows[0]["action"], "prompt.defaults_sync")

    def test_idempotent_second_run_writes_nothing(self):
        self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        before = store.list_prompt_defaults(self.conn)
        n_audit = self.count("audit_log")
        r = self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        self.assertEqual(r["changed"], [])
        self.assertEqual(store.list_prompt_defaults(self.conn), before)   # byte-identical rows
        self.assertEqual(self.count("audit_log"), n_audit)                # no audit row: no-op

    def test_a_changed_file_updates_and_records_the_previous_sha(self):
        self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        old_sha = self.sha("continue.md")
        old_deployed_at = store.get_prompt_default(self.conn, "continue.md")["deployed_at"]
        with open(os.path.join(actions.PROMPTS_DIR, "continue.md"), "w") as fh:
            fh.write("Continue differently ({reason}). Progress: {progress}.\n")
        r = self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        self.assertEqual([c["name"] for c in r["changed"]], ["continue.md"])
        self.assertEqual(r["changed"][0]["previous_sha256"], old_sha)
        new = store.get_prompt_default(self.conn, "continue.md")
        self.assertEqual(new["sha256"], self.sha("continue.md"))
        self.assertNotEqual(new["sha256"], old_sha)
        self.assertEqual(new["previous_sha256"], old_sha)
        self.assertNotEqual(new["deployed_at"], old_deployed_at)
        # manager.md was untouched: still a no-op, not re-listed as changed
        self.assertEqual(self.count("audit_log"), 2)                      # one per sync that changed something

    def test_readme_is_skipped(self):
        with open(os.path.join(actions.PROMPTS_DIR, "README.md"), "w") as fh:
            fh.write("# Prompts\nNot a prompt default.\n")
        preview = actions.prompt_defaults_preview(self.conn)
        self.assertEqual(preview["files"], ["continue.md", "manager.md"])
        r = self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        self.assertEqual(sorted(c["name"] for c in r["changed"]), ["continue.md", "manager.md"])
        self.assertIsNone(store.get_prompt_default(self.conn, "README.md"))

    def test_marks_an_override_s_base_outdated_against_the_current_default(self):
        self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        self.do("prompt.set", actor="owner", via="dashboard", name="continue.md",
                body="[keep-alive] Go on ({reason}); {progress}.")
        self.assertEqual(store.get_prompt_override(self.conn, "continue.md")["base_outdated"], 0)   # made against the current one
        self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")  # default unchanged: still matches
        self.assertEqual(store.get_prompt_override(self.conn, "continue.md")["base_outdated"], 0)
        with open(os.path.join(actions.PROMPTS_DIR, "continue.md"), "w") as fh:
            fh.write("Continue now ({reason}). Progress: {progress}.\n")
        self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")  # the default moved on
        self.assertEqual(store.get_prompt_override(self.conn, "continue.md")["base_outdated"], 1)

    def test_setting_the_same_body_again_reconfirms_it_against_the_new_default(self):
        self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        body = "[keep-alive] Go on ({reason}); {progress}."
        r = self.do("prompt.set", actor="owner", via="dashboard", name="continue.md", body=body)
        again = self.do("prompt.set", actor="owner", via="dashboard", name="continue.md", body=body)
        self.assertEqual(again["version"], r["version"])              # nothing moved: still a no-op
        self.assertEqual(len(self.audit(target_type="prompt")), 1)
        with open(os.path.join(actions.PROMPTS_DIR, "continue.md"), "w") as fh:
            fh.write("Continue now ({reason}). Progress: {progress}.\n")
        self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        row = store.get_prompt_override(self.conn, "continue.md")
        self.assertEqual((row["base_outdated"], row["base_sha256"] == self.sha("continue.md")), (1, False))
        r = self.do("prompt.set", actor="owner", via="dashboard", name="continue.md", body=body)   # re-confirm
        self.assertEqual((r["base_outdated"], r["base_sha256"], r["body"]), (0, self.sha("continue.md"), body))
        self.assertEqual(r["version"], row["version"] + 1)
        last = self.audit(target_type="prompt")[-1]
        self.assertEqual((last["action"], last["before"]["base_outdated"], last["after"]["base_outdated"]),
                         ("prompt.set", 1, 0))
        self.assertEqual(self.do("prompt.set", name="continue.md", body=body)["version"], r["version"])   # a no-op again

    def test_an_override_that_no_longer_fits_is_listed_and_alerted_not_a_failed_deploy(self):
        r = self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        self.assertEqual(r["unfit_overrides"], [])
        # as if a deploy changed the prompt's variables after the edit: written past prompt.set's check
        store.put_prompt_override(self.conn, "continue.md", "Go on ({reason}).", self.sha("continue.md"), "owner")
        self.conn.commit()
        r = self.do("prompt.defaults_sync", actor="runner:deploy", via="runner")
        self.assertEqual(r["unfit_overrides"], ["continue"])
        alerts = []
        saved = store.NOTIFY
        store.NOTIFY = lambda s, b="": alerts.append(s) or "sent"
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(store.main(["import-prompts", "--db", self.db]), 0)
        finally:
            store.NOTIFY = saved
        self.assertEqual(len(alerts), 1)
        self.assertIn("continue", alerts[0])


class RequestActions(Base):
    def test_one_open_request_per_kind_and_target(self):
        self.stall(SID)
        r = self.do("request.add", actor="owner", via="dashboard", kind="continue_now", target=SID)
        self.assertEqual((r["status"], r["actor"], r["target"]), ("open", "owner", SID))
        again = self.do("request.add", actor="owner", via="dashboard", kind="continue_now", target=SID)
        self.assertEqual(again["id"], r["id"])
        rv = self.do("request.add", kind="review_now")
        self.assertNotEqual(rv["id"], r["id"])
        self.assertEqual(self.do("request.add", kind="review_now")["id"], rv["id"])
        self.assertEqual(self.count("action_requests"), 2)
        self.assertEqual(len(self.audit(target_type="request")), 2)
        self.conn.execute("UPDATE action_requests SET status='done' WHERE id=?", (rv["id"],))
        self.conn.commit()
        self.assertNotEqual(self.do("request.add", kind="review_now")["id"], rv["id"])
        with self.assertRaises(store.NotFound):
            self.do("request.add", kind="continue_now", target=SID2)
        with self.assertRaisesRegex(ValueError, "target is required"):
            self.do("request.add", kind="continue_now")
        with self.assertRaisesRegex(ValueError, "takes no target"):
            self.do("request.add", kind="review_now", target=SID)
        with self.assertRaisesRegex(ValueError, "kind must be one of"):
            self.do("request.add", kind="deploy")


class LogRetention(Base):
    """app_log retention (phase 2d part 2, D-161/D-130): log_retention_days /
    log_retention_overrides, the dry-run preview and the audited log.prune action. The gated
    DELETE path itself (batching, the trigger) is covered at the store.py level in
    test_runner_state.py; this is the settings/action layer on top of it."""
    def seed(self, component, days_old, now=datetime(2026, 10, 1, 0, 0, tzinfo=UTC)):
        entries = [(store.iso(now - timedelta(days=d)), "info", f"{component} {d}d old") for d in days_old]
        actions.app_log_append(self.conn, component, entries, actor=f"runner:{component}", via="runner")

    def test_retention_math_default_and_per_component_override(self):
        self.seed("host_exec", [1, 10, 13, 15, 20, 40])
        self.seed("keepalive", [1, 20, 40])
        self.do("setting.set", key="log_retention_overrides", value={"host_exec": 14})
        preview = actions.log_prune_preview(self.conn)
        self.assertEqual(preview["would_delete"], {"host_exec": 3, "keepalive": 1})   # host_exec: 15/20/40d; keepalive (30d default): 40d
        self.assertEqual(preview["total"], 4)
        self.assertEqual(self.count("app_log"), 9)                            # the dry-run changed nothing
        self.assertNotIn("sampler", preview["would_delete"])                  # nothing seeded, nothing due

    def test_dry_run_changes_nothing_and_is_not_audited(self):
        self.seed("sampler", [40, 40])
        n_audit, n_rows = self.count("audit_log"), self.count("app_log")
        for _ in range(2):
            preview = actions.log_prune_preview(self.conn)
        self.assertEqual(preview["would_delete"], {"sampler": 2})
        self.assertEqual(self.count("audit_log"), n_audit)
        self.assertEqual(self.count("app_log"), n_rows)

    def test_log_prune_deletes_through_the_gate_and_is_always_audited(self):
        self.seed("host_exec", [1, 40])
        self.seed("watchdog", [40, 45])
        r = self.do("log.prune", actor="owner", via="dashboard")
        self.assertEqual(r["deleted"], {"host_exec": 1, "watchdog": 2})
        self.assertEqual(r["total"], 3)
        self.assertEqual(self.count("app_log"), 1)                            # only the 1d-old host_exec line
        rows = self.audit(target_type="app_log")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["action"], rows[0]["after"]["deleted"]), ("log.prune", r["deleted"]))
        n = self.count("audit_log")
        self.do("log.prune")                                                  # nothing due: still one audit row
        self.assertEqual(self.count("audit_log"), n + 1)
        self.assertEqual(self.audit(target_type="app_log")[-1]["after"]["deleted"], {})

    def test_setting_validation(self):
        for key, value, msg in (("log_retention_days", 0, "1..3650"), ("log_retention_days", 3651, "1..3650"),
                                ("log_retention_days", "30", "number"),
                                ("log_retention_overrides", ["x"], "must be an object"),
                                ("log_retention_overrides", {"nope": 10}, "unknown log component"),
                                ("log_retention_overrides", {"host_exec": 0}, "1..3650"),
                                ("log_retention_overrides", {"host_exec": "14"}, "1..3650")):
            with self.assertRaisesRegex(ValueError, msg, msg=key):
                self.do("setting.set", key=key, value=value)
        r = self.do("setting.set", key="log_retention_overrides", value={"host_exec": 14, "sampler": 7})
        self.assertEqual(r["value"], {"host_exec": 14.0, "sampler": 7.0})

    def test_batch_size_validation(self):
        with self.assertRaisesRegex(ValueError, "1..100000"):
            self.do("log.prune", batch_size=0)
        with self.assertRaisesRegex(ValueError, "1..100000"):
            self.do("log.prune", batch_size=True)


class EveryAction(Base):
    def test_every_registered_action_writes_one_audit_row(self):
        def staged():       # file.add: an upload waiting in the tmp folder
            import files
            directory = files.folder(self.conn)
            self.addCleanup(shutil.rmtree, directory, True)
            os.makedirs(os.path.join(directory, files.TMP), exist_ok=True)
            with open(os.path.join(directory, files.TMP, "up-x"), "wb") as f:
                f.write(b"x")
            return "up-x"

        def big_picture():      # file.compress: a picture stored with no compression
            from test_storage import big_png
            with store.transaction(self.conn):
                return store.add_pictures(self.conn, [{"mime": "image/png", "data": big_png(), "sha256": "s",
                                                       "caption": None}], "cli", notice_id=1)[0]["id"]

        def day(n):
            return (datetime.now(UTC) + timedelta(days=n)).isoformat()
        self.stall(SID)
        src = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False)     # a synthetic decision source
        self.addCleanup(os.remove, src.name)
        with src:
            src.write("### D-001 A decision\n- **Keywords:** k\n- **Status:** active\n")
        bdir = tempfile.mkdtemp(prefix="afclaude-bk-")                         # a recorded bundle (phase 5c B3)
        self.addCleanup(shutil.rmtree, bdir, True)
        bfile, bfile2 = ("afclaude-backup-0123abcd-2026102%dT031200123Z.tar.gz" % d for d in (1, 2))
        for f in (bfile, bfile2):
            with open(os.path.join(bdir, f), "wb") as fh:
                fh.write(b"x" * 10)
        manifest = {"install_id": "0123abcd" * 4, "install_epoch": 0, "schema_version": store.SCHEMA_VERSION,
                    "created_at": "2026-10-22T03:12:00.123Z"}
        script = [
            ("task.add", {"title": "t", "project": "P"}), ("task.ask", {"question": "q?"}),
            ("task.edit", {"task_id": 1, "description": "d"}), ("task.priority", {"task_id": 1, "priority": "low"}),
            ("task.add", {"title": "t2", "project": "P"}), ("task.move", {"task_id": 3, "stage": 1}),
            ("task.start", {"task_id": 1, "session": SID}), ("task.block", {"task_id": 1, "question": "?"}),
            ("task.answer", {"task_id": 1, "answer": "!"}), ("task.finish", {"task_id": 1}),
            ("task.reopen", {"task_id": 1}), ("task.start", {"task_id": 1, "session": SID}),
            ("task.finishing", {"task_id": 1, "waits_for": "a night"}), ("task.cancel", {"task_id": 1}),
            ("task.update", {"task_id": 3, "fields": {"title": "T2"}}),
            ("question.close", {"task_id": 2, "reason": "settled"}),
            ("project.add", {"name": "Q"}), ("project.edit", {"project": "Q", "description": "d"}),
            ("project.move", {"project": "Q", "rank": 1}), ("project.priority", {"project": "P", "priority": "low"}),
            ("project.manager_launch", {"project": "Q", "model": "claude-sonnet-5-5"}),
            ("project.add", {"name": "Gone"}), ("project.delete", {"project": "Gone", "reason": "mistake"}),
            ("session.decide", {"session_id": SID, "decision": "continue"}), ("session.clear", {"session_id": SID}),
            ("rule.add", {"scope": "session", "match": SID, "decision": "ignore"}),
            ("rule.remove", {"rule_id": 1}),
            ("setting.set", {"key": "stall_verify_minutes", "value": 20}),
            ("setting.reset", {"key": "stall_verify_minutes"}), ("automation.set", {"paused": True}),
            ("automation.set_project", {"project": "P", "paused": True, "reason": "inbox error"}),
            ("setting.import", {"source": "data/dispatcher.json", "values": {"cleanup_idle_hours": 3}}),
            ("window.set", {"day": "fri", "start": "22:00", "n": 2, "mode": "individual"}),
            ("prompt.set", {"name": "manager.md", "body": "{progress_location}"}), ("prompt.reset", {"name": "manager.md"}),
            ("prompt.defaults_sync", {}),
            ("prompt_var.set", {"project": "P", "name": "project_notes", "value": "n"}),
            ("prompt_var.reset", {"project": "P", "name": "project_notes"}),
            ("project.add", {"name": "Here", "path": __import__("prompts").HERE}),
            ("prompt_var.migrate", {}),
            ("request.add", {"kind": "continue_now", "target": SID}),
            ("request.start", {"request_id": 1, "tmux": "afc-00000000", "run_id": 7}),
            ("request.add", {"kind": "work_on_now", "target": "P"}),
            ("request.finish", {"request_id": 2, "status": "refused", "reason": "running"}),
            ("driven.set", {"session_id": SID, "kind": "review", "tmux": "afc-review"}),
            ("driven.set", {"session_id": "cccccccc-1111-4111-8111-cccccccccccc", "kind": "review", "tmux": "afc-r2"}),
            ("driven.launched", {"session_id": SID, "config_dir": "default", "cwd": "/srv/work/p"}),    # 5d X1
            ("driven.link", {"session_id": SID, "bridge_id": "session_madeUp0000000001"}),          # 6c S8b
            ("session.cleared", {"old_session": "cccccccc-1111-4111-8111-cccccccccccc",
                                 "new_session": "dddddddd-1111-4111-8111-dddddddddddd"}),
            ("handoff.write", {"session_id": SID, "body": {"summary": "s"}}),
            ("handoff.consume", {"handoff_id": 1, "start_key": "window-start-2026-10-09"}),
            ("start_insert.set", {"session_id": SID, "text": "AFClaude moved.", "source": "cutover-5e"}),   # 5e
            ("start_insert.consume", {"session_ids": [SID], "by": "window-start-2026-10-09"}),
            ("log.prune", {}), ("runner.prune", {}),
            ("file.add", {"name": "n", "mime": "text/plain", "size": 1, "sha256": "0" * 64, "staged": staged()}),
            ("file.remove", {"files": [1], "reason": "done"}),
            ("file.compress", {"pictures": [big_picture()]}),
            ("file.prune", {}),
            ("host.renew_claim", {"by": "cli"}),
            ("user_model.set", {"doc": {"schema": "afclaude.user_model/1", "weeks_of_data": 1}}),
            ("cost_model.set", {"doc": __import__("compact_timing").BUILTIN}),
            ("doc.append", {"project": "P", "name": "progress", "text": "- x\n"}),
            ("doc.set", {"project": "P", "name": "goals", "text": "g\n"}),
            ("doc.sync", {"project": "P", "name": "progress", "text": "- x\n- y\n"}),
            ("docs.mirror", {"project": "P", "changed": [{"path": "a.md", "left_out": None, "size": 1, "mtime_ns": 1,
                                                          "sha256": store.sha256_text("a"), "body": "a"}],
                             "removed": [], "unread": "", "more": 0}),
            ("inbox.post", {"text": "q?", "session_id": SID}),
            ("inbox.triage", {"message_id": 1, "verdict": "now", "reason": "a question"}),
            ("inbox.hold", {"message_id": 1, "reason": "the owner is typing"}),
            ("inbox.deliver", {"message_id": 1, "plan": "send-keys"}),
            ("inbox.redeliver", {"message_id": 1, "reason": "x"}),
            ("inbox.deliver", {"message_id": 1, "plan": "send-keys"}),
            ("inbox.reply", {"message_id": 1, "answer": "a"}),
            ("inbox.dismiss", {"message_id": 1}),
            ("inbox.post", {"text": "a note", "session_id": SID}),
            ("inbox.triage", {"message_id": 2, "verdict": "note", "reason": "later"}),
            ("inbox.include", {"message_ids": [2], "by": "window-start-2026-10-09"}),
            ("inbox.post", {"text": "x", "session_id": SID}),
            ("inbox.triage_hold", {"message_id": 3, "reason": "the session limit", "retry_after": "2026-10-09T14:00:00Z"}),
            ("inbox.fail", {"message_id": 3, "error": "Haiku timed out"}),
            ("inbox.retry", {"message_id": 3}),
            ("inbox.post", {"text": "y", "session_id": SID}),
            ("inbox.triage", {"message_id": 4, "verdict": "now", "reason": "a question"}),
            ("inbox.defer", {"message_id": 4, "reason": "its writer is an editor"}),
            ("notice.post", {"title": "t", "text": "x", "project": "P"}),
            ("notice.dismiss", {"notice_id": 1}),
            ("notice.post_once", {"title": "t", "text": "x", "source": "test:once"}),
            ("refusal.import", {"rows": [{"uid": "a", "at": "2026-10-09T14:00:00+00:00", "session": SID, "tool": "Bash",
                                          "cause": "run a command: ls", "cwd": ""}]}),
            ("refusal.followed", {"rows": [{"id": 1, "did_next": "Bash: pwd"}]}),
            ("refusal.solve", {"cause_id": 1, "note": "a rule"}),
            ("refusal.reopen", {"cause_id": 1}),
            ("decision.import", {"path": src.name}),
            ("decision.keywords", {"decision": "D-001", "op": "add", "keywords": ["k2"]}),
            ("decision.add", {"project": "none", "title": "Native", "topics": ["t"], "words": "w", "author": "owner"}),
            ("decision.edit", {"decision": "D-002", "title": "Native 2"}),
            ("decision.topics", {"decision": "D-002", "op": "add", "topics": ["u"]}),
            ("decision.link", {"decision": "D-002", "to": "D-001", "kind": "refines"}),
            ("decision.undo", {"decision": "D-002"}),
            ("decision.move", {"ids": ["D-002"], "project": "P"}),
            ("decision.add", {"project": "none", "title": "Base", "topics": ["t"], "words": "w", "author": "owner"}),
            ("decision.add", {"project": "none", "title": "Prop", "topics": ["t"], "author": "task-manager", "supersedes": ["D-003"]}),
            ("decision.confirm", {"decision": "D-004"}),
            ("decision.expire", {"decision": "D-004"}),
            ("decision.delete", {"decision": "D-002", "reason": "r"}),
            ("install.restored", {"source": {"install_id": store.get_meta(self.conn, "install_id"),
                                             "install_epoch": 0, "created_at": "2026-10-22T03:00:00.000Z",
                                             "app_version": None, "schema_version": store.SCHEMA_VERSION,
                                             "bundle_sha256": "0" * 64, "kind": "backup"}}),
            ("install.stamp", {}),
            ("install.legacy_root", {"root": "/srv/work"}),                  # 5d X1: the deploy step
            ("install.claude_config", {"record": {                           # 5d X2: what the config dir provisioning applied
                "applied_at": "2026-12-21T10:00:00Z", "config_dir": "/srv/work/.claude-afclaude", "config_id": "afclaude",
                "root": "/srv/work", "root_index": 0, "spec_sha256": "b" * 64, "files": {"settings.json": "c" * 64},
                "hooks_root_index": 1, "hooks": [{"name": "guard.sh", "source": "/srv/o/.claude/hooks/guard.sh",
                                                  "sha256": "d" * 64, "copied_at": "2026-12-21T10:00:00Z"}]}}),
            ("install.setup_step", {"step": "data_dir", "detail": {}}),      # 5d X3: the setup's first step
            ("install.setup_setting", {"key": "claude_plan", "value": "team"}),   # 5d X3b: the answers file's plan
            ("install.moved", {"bundle": "afclaude-move-x.tar.gz", "sha256": "a" * 64, "undo_history": "leave"}),
            ("install.unfenced", {}),
            ("writers.set", {"value": "host"}),     # a marked database (set below): the rollback changes it
            ("models.forget", {"family": "opus"}),  # an adopted one (stored below)
            ("masterkey.check", {"value": "ab" * 32, "key_id": "abcdef012345"}),
            ("backup.record", {"file": bfile, "tier": "daily", "manifest": manifest, "sha256": "e" * 64, "size": 10,
                               "directory": bdir}),
            ("backup.record", {"file": bfile2, "tier": "daily", "manifest": manifest, "sha256": "f" * 64, "size": 10,
                               "directory": bdir}),
            ("backup.prune", {"keep": 0}),       # deletes the first; the latest daily stays
            ("backup.problem_set", {"source": "backup", "kind": "scheduled", "cause": "disk", "subject": "s",
                                    "detail": "d"}),
            ("backup.problem_clear", {"source": "backup"}),
            ("setup.mint_code", {"kind": "first_owner", "code_hash": "f" * 64, "ttl_hours": 24}),
            ("setup.claim_code", {"id": 1, "kind": "first_owner"}),
            ("typed.record", {"session_id": "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa", "driver": "auto",
                              "category": "task_manager", "prompt": "continue", "text_sha256": "7" * 64}),
            ("auth.session_login", {"user_id": 7, "id_sha256": "1" * 64, "csrf_sha256": "2" * 64,
                                    "factors": ["passkey_hw"]}),
            ("auth.session_rotate", {"id_sha256": "1" * 64, "new_id_sha256": "3" * 64, "new_csrf_sha256": "4" * 64,
                                     "authenticated": True}),
            ("auth.session_logout", {"id_sha256": "3" * 64}),
            ("auth.session_login", {"user_id": 7, "id_sha256": "5" * 64, "csrf_sha256": "6" * 64,
                                    "factors": ["oidc"]}),
            ("auth.session_revoke", {"user_id": 7}),
            # phase 5a A1: machine 1 (registered with a code), person 2 (made by hand: 6a creates them)
            ("machine.code", {"code_sha256": "a" * 64}),
            ("machine.register", {"code_sha256": "a" * 64, "token_sha256": "b" * 64, "hostname": "host-a"}),
            ("grant.set", {"user_id": 1, "scope": "project", "project": "P", "level": "editor"}),
            ("machine.seen", {"token_id": 1, "hostname": "host-b"}),        # a second host: the audit row
            ("grant.remove", {"user_id": 1, "scope": "project", "project": "P"}),
            ("machine.rename", {"user_id": 1, "label": "build box"}),
            ("user.rename", {"user_id": 1, "label": "build box 2"}),
            ("grant.sync_groups", {"user_id": 2, "groups": ["eng"], "provider": "idp",
                                   "group_map": [{"group": "eng", "grant": "project:P:viewer"}]}),
            ("user.revoke", {"user_id": 2}),
            ("machine.revoke", {"user_id": 1}),
            # phase 5a A4: a proposal an agent made (stored by perform in enforcing mode; here by hand), rejected
            ("proposal.review", {"proposal_id": 1, "decision": "reject", "note": "not now"}),
            # phase 5a A4 part 2: a subagent's run, the owner alert's mark, an agent-blocked task forwarded
            ("run.open", {"session": SID, "agent_id": "sub1", "project": "P"}),
            ("run.close", {"session": SID, "agent_id": "sub1", "reason": "SubagentStop"}),
            ("run.deliver", {"ids": [3]}),
            ("proposal.alert", {"ids": [1]}),
            ("health.tell", {"changes": [["disk", None, "fail:2026-01-01T00:00:00Z"]]}),      # D-717
            ("task.forward", {"task_id": 3}),
            # phase 5a A5: the inbox job wakes a task-manager for a separate session's proposal
            ("request.wake", {"project": "P"}),
            # sprint mode S1 (D-403): the runner's row writes
            ("sprint.start", {"project": "P", "mode": "extra-reset", "session_id": SID, "stop_pct": 90}),
            ("sprint.update", {"sprint_id": 1, "status": "waiting_extra_reset"}),
            ("sprint.end", {"sprint_id": 1, "reason": "week full"}),
            # phase 6a S4: the local login, person 3 (values as dashboard/credentials.py hashes and seals them)
            ("user.create_person", {"label": "Login", "username": "login"}),
            ("user.set_display_tz", {"user_id": 3, "tz": "UTC"}),
            ("auth.set_password", {"user_id": 3, "phc": "$argon2id$v=19$m=65536,t=4,p=4$" + "a" * 22 + "$" + "b" * 43}),
            ("auth.rehash_password", {"user_id": 3, "phc": "$argon2id$v=19$m=65536,t=3,p=4$" + "a" * 22 + "$" + "b" * 43,
                                      "credential_id": 1, "version": 1}),
            ("auth.set_totp", {"user_id": 3, "sealed": "v1:000000000000:AAAA:AAAA", "step": 5}),
            ("auth.use_totp_step", {"user_id": 3, "step": 6, "credential_id": 3, "version": 1}),
            ("auth.set_recovery_codes", {"user_id": 3, "sealed_pepper": "v1:000000000000:AAAA:AAAA",
                                         "hashes": [f"{i:064x}" for i in range(10)]}),
            ("auth.use_recovery_code", {"user_id": 3, "code_id": 1}),
            ("auth.remember_device", {"user_id": 3, "token_sha256": "9" * 64}),
            ("auth.forget_devices", {"user_id": 3}),
            # phase 6b P2: the metadata list, a ceremony's challenge (the login page's), a synced passkey of person 3
            ("auth.mds_store", {"serial": 1, "fetched_at": "2026-10-22T12:00:00.000Z", "next_update": "2026-11-01",
                                "sha256": "a" * 64, "payload": "eA==", "entry_count": 1}),
            ("auth.mds_retry", {"failures": 1, "since": "2026-10-22T12:00:00.000Z",
                                "next_try": "2026-10-22T13:00:00.000Z", "error": "timeout"}),
            ("auth.challenge_begin", {"session_sha256": "1" * 64, "purpose": "login", "challenge": "c" * 64,
                                      "uv": "required"}),
            ("auth.challenge_claim", {"session_sha256": "1" * 64, "purpose": "login"}),
            ("passkey.register", {"user_id": 3, "credential_id": "d" * 64, "public_key": "e" * 154, "sign_count": 0,
                                  "aaguid": "11111111-1111-1111-1111-111111111111", "kind": "synced",
                                  "reason": "backup_eligible", "backup_eligible": True, "backed_up": True,
                                  "attestation_format": "none"}),
            ("passkey.confirm", {"user_id": 3, "passkey_id": 1}),
            ("passkey.rename", {"user_id": 3, "passkey_id": 1, "label": "Key"}),
            ("grant.set", {"user_id": 3, "scope": "project", "project": "P", "level": "viewer"}),
            ("colors.share", {"version": 0, "meanings": {"done": "#112233"}}),
            ("user.set_preference", {"user_id": 3, "key": "own_colors", "value": True}),
            ("notice.put_away", {"notice_id": 1}),
            ("postbox.put_away", {"entry_id": 1}),
            ("passkey.used", {"user_id": 3, "passkey_id": 1, "old_count": 0, "sign_count": 1, "backed_up": True}),
            ("passkey.disable", {"user_id": 3, "passkey_id": 1, "reason": "counter_not_increased"}),
            ("passkey.remove", {"user_id": 3, "passkey_id": 1}),
            ("auth.clear_factors", {"user_id": 3}),
            ("auth.record_failure", {"keys": ["8" * 64]}),
            ("auth.clear_failures", {"user_id": 3, "keys": ["8" * 64]}),
            ("goal.set", {"at": day(1), "kind": "full_by", "weekly_reset": day(3), "week_pct": 50, "read_at": day(0)}),
            ("goal.clear", {}),
            ("host.renew", {}),          # refused near a window start, so the schedule is emptied below
        ]
        for name in ("latest_session_start", "next_session_start"):
            patched = mock.patch("schedule." + name, lambda *a, **k: None)
            patched.start()
            self.addCleanup(patched.stop)
        patched = mock.patch("host_renew.db_busy", lambda conn, now: None)    # its refusals: test_host_renew
        patched.start()
        self.addCleanup(patched.stop)
        patched = mock.patch("host_renew.ASK_WAIT", timedelta(0))             # the claim above is not "in course"
        patched.start()
        self.addCleanup(patched.stop)
        # a new action needs a line here; decision.seed is CLI-only (refused for the dashboard), its audit rows
        # are in test_decisions_seed; question.decide writes the entry's rows too and question.answer an inbox row
        # (both in test_questions); question.import is CLI-only too (test_question_import), so is
        # decision.activate_own (test_decisions_d322); decision.resolve and decision.ask need an open conflict
        # (test_decisions_conflicts), decision.covered an owner message (test_decisions_conflicts)
        self.assertEqual({n for n, _ in script},
                         set(actions.ACTIONS) - {"decision.seed", "question.decide", "question.answer",
                                                 "question.import", "decision.activate_own",
                                                 "decision.resolve", "decision.ask", "decision.covered",
                                                 "goal.moved",        # excluded: needs the stored goal's time (test_week_goal)
                                                 "decision.judge",    # excluded: needs two entries (test_decisions_conflicts)
                                                 # excluded: a proposal and the owner's click (test_decision_compaction)
                                                 "decision.compact_add", "decision.compact_close", "decision.compact_duplicates",
                                                 "decision.compact_confirm", "decision.compact_decline",
                                                 "decision.compact_sentences", "decision.compact_by",
                                                 "decision.compact_approve", "decision.compact_reject",
                                                 "decision.compact_undo",
                                                 "install.working_root",    # excluded: it refuses where install.legacy_root ran (test_setup_steps)
                                                 "masterkey.rotate",        # excluded: CLI only (test_key_rotate)
                                                 "install.path_map",        # excluded: needs a restore's staged bundle (test_restore_claude)
                                                 "usage.correct",           # excluded: needs a stored sample (test_usage_move)
                                                 "install.validation",      # excluded: needs a restore record (test_validate_restore)
                                                 "auth.reset_user",         # excluded: only a signed-in owner (test_passkey_store)
                                                 "inbox.put_away",          # excluded: its writer on the message (test_dashboard_page_talk)
                                                 # the sign-in provider's: need a set-up provider (test_dashboard_oidc)
                                                 "auth.oidc_configure", "auth.oidc_begin", "auth.oidc_claim_flow",
                                                 "auth.oidc_identity", "auth.oidc_refused",
                                                 "auth.oidc_backchannel_logout",
                                                 "auth.sso_only_off", "auth.oidc_link",
                                                 "auth.oidc_unlink"})       # test_signin_options
        extra = 0                               # decision.confirm also audits the deletion of what it replaces
        for i, (name, params) in enumerate(script, 1):
            if name == "grant.sync_groups":     # a person user, as phase 6a will create them
                store.add_user(self.conn, "person", "someone", "owner")
                self.conn.commit()
            if name == "proposal.review":       # what perform stores for an agent's write when roles are enforced
                store.add_proposal(self.conn, 1, None, "agent:" + SID, "task.edit", {"task_id": 3, "title": "x"},
                                   None, "task.edit #3: title='x'")
                self.conn.commit()
            if name == "run.deliver":           # a closed run with something to report (an empty one is delivered at close)
                self.conn.execute("UPDATE agent_runs SET delivered_at=NULL WHERE kind='subagent'")
                self.conn.commit()
            if name == "task.forward":          # a task an agent blocked (perform sets blocked_by when enforced)
                store.block_task(self.conn, 3, "q?", blocked_by="agent:" + SID)
                self.conn.commit()
            if name == "install.stamp":         # a one-off for a database that predates the marker
                self.conn.execute("DELETE FROM meta WHERE key='install_id'")
                self.conn.commit()
            own_session = name.startswith("auth.session_") and name != "auth.session_revoke"   # the user's own
            if own_session:                   # that user exists while its session acts (the matrix asks), id 7
                seq = self.conn.execute("SELECT seq FROM sqlite_sequence WHERE name='users'").fetchone()
                self.conn.execute("INSERT INTO users(id, kind, label, created_at, created_by) "
                                  "VALUES (7, 'person', 'login', ?, 'owner')", (store.now_iso(),))
                self.conn.commit()
            with contextlib.ExitStack() as stack:
                if name == "sprint.start":      # refused until sprint mode's S4 is in (test_sprint.Guard)
                    stack.enter_context(mock.patch.object(actions, "SPRINT_READY", True))
                if name == "decision.undo":     # the chat change it takes back is test_decision_chat's
                    stack.enter_context(mock.patch.object(actions, "chat_change",
                                                          return_value=(1, {"title": "Native"}, [])))
                if name == "models.forget":
                    store.state_set(self.conn, "models", '["newest", "opus"]', '{"model": "claude-opus-90"}', "runner:models", "runner")
                    self.conn.commit()
                if name == "writers.set":       # a marked database, so setting it back to host changes something
                    stack.enter_context(mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1"}))
                    store.set_meta(self.conn, store.WRITERS_KEY, store.WRITERS_CONTAINER)
                    self.conn.commit()
                actor = "user:7" if own_session else "owner"
                if name.startswith("auth.challenge_"):      # the login page's own
                    actor = "login"
                elif name.startswith("passkey.") or name == "user.set_preference":      # only the person's own
                    actor = f"user:{params['user_id']}"
                elif name.endswith(".put_away"):            # a person's own mark (D-635)
                    actor = "user:3"
                self.do(name, actor=actor, via="dashboard", idem=f"every-{i:04d}", **params)
            if own_session:                   # gone again: the script's own users keep their ids
                self.conn.execute("DELETE FROM users WHERE id=7")
                self.conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name='users'", (seq[0] if seq else 0,))
                self.conn.commit()
            rows = self.audit()
            extra += name == "decision.confirm"
            self.assertEqual(len(rows), i + extra, name)
            self.assertEqual((rows[-1]["action"], rows[-1]["request_id"]), (name, f"every-{i:04d}"))


# ---------------------------------------------------------------- compaction hand-offs (D-144, D-155)

class SessionCleared(Base):
    """D-328: session.cleared, the keep-alive's step after a /clear (runner only)."""
    NEW = "dddddddd-1111-4111-8111-dddddddddddd"

    def setUp(self):
        super().setUp()
        self.do("project.add", name="P")
        self.do("project.edit", project="P", manager_session=SID)
        self.do("driven.set", actor="keepalive", via="runner", session_id=SID, kind="task-manager", tmux="afc-mgr", project="P")

    def post(self, text, status=None):
        m = self.do("inbox.post", text=text, session_id=SID)
        if status:
            self.do("inbox.triage", message_id=m["id"], verdict="note" if status == "noted" else "now", reason="r")
        if status in ("delivered", "dismissed"):
            self.do("inbox.deliver", message_id=m["id"], plan="send-keys")
        if status == "dismissed":
            self.do("inbox.reply", message_id=m["id"], answer="a")
            self.do("inbox.dismiss", message_id=m["id"])
        return m["id"]

    def test_it_moves_the_session_row_the_project_and_the_inbox(self):
        pending, noted, delivered, dismissed = (self.post("a"), self.post("b", "noted"), self.post("c", "delivered"),
                                                self.post("d", "dismissed"))
        store.upsert_driven_session(self.conn, SID, holder_kind="rc", rc_url="https://rc.example/x",
                                    last_seen="2026-11-05T10:00:00.000Z")
        self.conn.commit()
        r = self.do("session.cleared", actor="keepalive", via="runner", old_session=SID, new_session=self.NEW)
        old, new = store.get_driven_session(self.conn, SID), store.get_driven_session(self.conn, self.NEW)
        self.assertIsNotNone(old["ended_at"])
        self.assertEqual((new["kind"], new["tmux"], new["ended_at"]), ("task-manager", "afc-mgr", None))
        self.assertEqual(new["project_id"], store.get_project(self.conn, "P")["id"])
        self.assertEqual((new["holder_kind"], new["rc_url"], new["last_seen"]),     # review note: copied too
                         ("rc", "https://rc.example/x", "2026-11-05T10:00:00.000Z"))
        self.assertEqual(store.get_project(self.conn, "P")["manager_session"], self.NEW)
        status = {m: (self.conn.execute("SELECT session_id, status FROM inbox_messages WHERE id=?", (m,)).fetchone())
                  for m in (pending, noted, delivered, dismissed)}
        self.assertEqual({m: tuple(v) for m, v in status.items()},
                         {pending: (self.NEW, "pending"), noted: (self.NEW, "noted"), delivered: (self.NEW, "delivered"),
                          dismissed: (SID, "answered")})                    # an answered message stays with its session
        self.assertEqual((r["cleared_from"], r["projects"], r["inbox_moved"]), (SID, ["P"], 3))
        row = self.audit()[-1]
        self.assertEqual((row["action"], row["target_id"], row["actor"], row["via"]),
                         ("session.cleared", self.NEW, "keepalive", "runner"))

    def link(self):
        for path, payload in actions.state_flatten("keepalive", {"cleared": {SID: {"to": self.NEW, "at": "t"}}}).items():
            store.state_set(self.conn, "keepalive", path, payload, "keepalive", "runner")

    def test_a_follow_up_and_a_retry_go_to_the_new_id(self):
        """Review B1: a thread answered before the clear, an error message: never the pre-/clear id."""
        answered, failed = self.post("q", "dismissed"), self.post("e", "delivered")
        self.do("inbox.fail", actor="keepalive", via="runner", message_id=failed, error="boom")
        self.do("session.cleared", actor="keepalive", via="runner", old_session=SID, new_session=self.NEW)
        self.link()
        self.assertEqual(actions.current_session(self.conn, SID), self.NEW)
        self.assertEqual(actions.current_session(self.conn, SID2), SID2)
        f = self.do("inbox.post", text="more", parent=answered)
        self.assertEqual(f["session_id"], self.NEW)
        self.do("inbox.retry", message_id=failed)
        self.assertEqual(store.inbox_row(self.conn, failed)["session_id"], self.NEW)

    def test_two_follows_keep_both_links(self):
        """Review S2: "cleared" is a split part of the keepalive state: two writers each add a link."""
        base = store.state_rows(self.conn, "keepalive")
        for old in ("a", "b"):
            doc = actions.state_unflatten("keepalive", base)
            doc["cleared"][old] = {"to": old + "2", "at": "t"}
            actions.state_save(self.conn, "keepalive", doc, base=base, actor="keepalive", via="runner")
        links = actions.state_unflatten("keepalive", store.state_rows(self.conn, "keepalive"))["cleared"]
        self.assertEqual(sorted(links), ["a", "b"])

    def test_refusals_move_nothing(self):
        with self.assertRaisesRegex(actions.Forbidden, "runner's step"):
            self.do("session.cleared", via="mcp", old_session=SID, new_session=self.NEW)
        for old, new, msg in ((SID, SID, "same"), (SID2, self.NEW, "no live driven row"),
                              (SID, SID, "same")):
            with self.assertRaisesRegex(ValueError, msg):
                self.do("session.cleared", actor="keepalive", via="runner", old_session=old, new_session=new)
        self.do("session.cleared", actor="keepalive", via="runner", old_session=SID, new_session=self.NEW)
        with self.assertRaisesRegex(ValueError, "no live driven row"):       # the old row has ended: not twice
            self.do("session.cleared", actor="keepalive", via="runner", old_session=SID, new_session=SID2)
        self.do("driven.set", actor="keepalive", via="runner", session_id=SID2, kind="review", tmux="afc-r")
        with self.assertRaisesRegex(ValueError, "driven row already"):
            self.do("session.cleared", actor="keepalive", via="runner", old_session=SID2, new_session=self.NEW)
        self.assertEqual(store.get_project(self.conn, "P")["manager_session"], self.NEW)


class Handoffs(Base):
    BODY = {"summary": "Phase 2 merged; compaction in review.", "done": ["merged p2"], "in_progress": "review",
            "next_steps": ["merge compaction", "live test"], "open_question_ids": [7], "notes": "see D-214"}

    def test_table_is_additive_without_a_version_bump(self):
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(handoffs)")}
        self.assertEqual(cols, {"id", "session_id", "project_id", "created_at", "created_by", "body", "consumed_at",
                                "consumed_by_start"})
        self.assertEqual(store.SCHEMA_VERSION, 5)     # the decisions rebuild (Q1) is the one bump; handoffs add none

    def test_write_validates_normalizes_and_audits(self):
        h = self.do("handoff.write", session_id=SID, body=self.BODY)
        self.assertEqual(h["body"]["in_progress"], ["review"])          # a single string is one item
        self.assertEqual((h["session_id"], h["consumed_at"], h["created_by"]), (SID, None, "cli"))
        self.assertEqual(self.audit()[-1]["action"], "handoff.write")
        h2 = self.do("handoff.write", session_id=SID, body=json.dumps({"summary": "later"}))   # JSON text too
        self.assertEqual(h2["body"], {"summary": "later", "done": [], "in_progress": [], "next_steps": [],
                                      "categories": [], "owner_messages": [], "in_flight": [], "held_workers": [], "lessons": [],
                                      "working_notes": [],
                                      "open_question_ids": [], "notes": None})
        for bad, msg in (({"done": ["x"]}, "summary is required"), ({"summary": "s", "colour": 1}, "unknown"),
                         ({"summary": "s", "done": [1]}, "must be a string"),
                         ({"summary": "s", "open_question_ids": ["7"]}, "must be an integer"),
                         ({"summary": "x" * 2001}, "too long"), ("not json", "not valid JSON"),
                         ({"summary": "s", "next_steps": ["x"] * 31}, "too many")):
            with self.assertRaisesRegex(ValueError, msg):
                self.do("handoff.write", session_id=SID, body=bad)
        with self.assertRaisesRegex(ValueError, "full session UUID"):
            self.do("handoff.write", session_id="abc123", body={"summary": "s"})
        self.assertEqual(self.count("handoffs"), 2)

    def test_project_defaults_to_the_managed_one(self):
        p = self.do("project.add", name="AFClaude")
        self.do("project.edit", project="AFClaude", manager_session=SID)
        body = {"summary": "s", "working_notes": ["tests: none"]}
        self.assertEqual(self.do("handoff.write", session_id=SID, body=body)["project_id"], p["id"])
        self.assertIsNone(self.do("handoff.write", session_id=SID2, body={"summary": "s"})["project_id"])
        with self.assertRaises(store.NotFound):
            self.do("handoff.write", session_id=SID2, body={"summary": "s"}, project="nope")

    def test_a_managers_working_notes_need_a_tests_note(self):
        """The review of 02.11. (D-305): the exact test command was missing in 8 windows."""
        self.do("project.add", name="AFClaude")
        self.do("project.edit", project="AFClaude", manager_session=SID)
        for notes in ([], ["deploy: tools/deploy.py"]):
            with self.assertRaisesRegex(ValueError, "needs a note starting `tests:`"):
                self.do("handoff.write", session_id=SID, body={"summary": "s", "working_notes": notes})
        self.assertEqual(self.count("handoffs"), 0)
        h = self.do("handoff.write", session_id=SID, body={"summary": "s", "working_notes": ["Tests: none"]})
        self.assertEqual(h["body"]["working_notes"], ["Tests: none"])

    def test_a_tests_note_holds_a_command_or_none(self):
        """D-328: after a /clear the session knows only its hand-off: `tests:` needs 12+ characters
        after the prefix, or `none`."""
        self.do("project.add", name="AFClaude")
        self.do("project.edit", project="AFClaude", manager_session=SID)
        for note in ("tests:", "tests: x", "tests: unittest", "tests:   see above  "):
            with self.assertRaisesRegex(ValueError, "needs a note starting `tests:`", msg=note):
                self.do("handoff.write", session_id=SID, body={"summary": "s", "working_notes": [note]})
        self.assertEqual(self.count("handoffs"), 0)
        for note in ("tests: none", "TESTS: None.", "tests: python3 -m unittest x", "tests: " + "x" * 12):
            h = self.do("handoff.write", session_id=SID, body={"summary": "s", "working_notes": [note]})
            self.assertEqual(h["body"]["working_notes"], [note])

    def test_working_notes_carry_over_the_clear(self):
        """D-328: the task-manager goes on under a new session id after a /clear; its notes are the
        project's last hand-off given back, whichever session wrote it. A session without a project
        still has its own chain."""
        self.do("project.add", name="AFClaude")
        self.do("project.edit", project="AFClaude", manager_session=SID)
        first = self.do("handoff.write", session_id=SID, body={"summary": "s", "working_notes": ["tests: none", "deploy: x"]})
        self.do("handoff.consume", actor="keepalive", via="runner", handoff_id=first["id"], start_key="k1")
        self.do("project.edit", project="AFClaude", manager_session=SID2)         # the session after the /clear
        h = self.do("handoff.write", session_id=SID2, body={"summary": "s2", "working_notes": ["new note"]})
        self.assertEqual(h["body"]["working_notes"], ["tests: none", "deploy: x", "new note"])
        self.assertIsNone(store.last_given_back_handoff(self.conn, SID2))        # session-wise: nothing of SID2's own yet
        self.assertEqual(store.last_given_back_handoff(self.conn, SID2, h["project_id"])["id"], first["id"])

    def test_working_notes_carry_over_unless_dropped(self):
        """The previous hand-off's working notes are kept (the lost website-host note, 02.11.), minus the
        numbers in drop_working_notes; the base is the hand-off last given back, not a newer unconsumed one."""
        def write(**kw):
            return self.do("handoff.write", session_id=SID, body=dict({"summary": "s"}, **kw))["body"]
        self.assertEqual(write(working_notes=["a", "b"])["working_notes"], ["a", "b"])   # nothing given back yet
        with self.assertRaisesRegex(ValueError, "names note.s. \\[1\\].*had 0"):
            write(drop_working_notes=[1])
        first = store.latest_handoff(self.conn, SID)
        self.do("handoff.consume", actor="keepalive", via="runner", handoff_id=first["id"], start_key="k1")
        b = write(working_notes=["c", " B ", "a"], drop_working_notes=[1])      # drops "a"; "b" is not repeated
        self.assertEqual(b["working_notes"], ["b", "c", "a"])
        self.assertNotIn("drop_working_notes", b)
        b2 = write(working_notes=["d"])                                           # a refresh: same base as above
        self.assertEqual(b2["working_notes"], ["a", "b", "d"])
        with self.assertRaisesRegex(ValueError, "names note.s. \\[3\\]"):
            write(drop_working_notes=[3])
        with self.assertRaisesRegex(ValueError, "list of note numbers"):
            write(drop_working_notes="1")
        self.do("handoff.consume", actor="keepalive", via="runner", handoff_id=store.latest_handoff(self.conn, SID)["id"],
                start_key="k2")
        self.assertEqual(write()["working_notes"], ["a", "b", "d"])              # carried again on the next one
        with self.assertRaisesRegex(ValueError, "too many items.*drop_working_notes"):
            write(working_notes=[f"n{i}" for i in range(30)])

    def test_latest_unconsumed_and_consume_supersedes_older(self):
        a = self.do("handoff.write", session_id=SID, body={"summary": "a"})
        b = self.do("handoff.write", session_id=SID, body={"summary": "b"})
        other = self.do("handoff.write", session_id=SID2, body={"summary": "other"})
        self.assertEqual(store.latest_handoff(self.conn, SID)["id"], b["id"])
        r = self.do("handoff.consume", actor="keepalive", via="runner", handoff_id=b["id"],
                    start_key="window-start-2026-10-09")
        self.assertEqual(r["consumed_by_start"], "window-start-2026-10-09")
        self.assertIsNone(store.latest_handoff(self.conn, SID))                # a (older) is superseded too
        self.assertEqual(store.get_handoff(self.conn, a["id"])["consumed_by_start"], "window-start-2026-10-09")
        self.assertIsNone(store.get_handoff(self.conn, other["id"])["consumed_at"])   # other sessions untouched
        self.assertEqual(store.latest_handoff(self.conn, SID, unconsumed=False)["id"], b["id"])
        with self.assertRaisesRegex(store.InvalidTransition, "already consumed"):
            self.do("handoff.consume", actor="keepalive", via="runner", handoff_id=b["id"], start_key="k2")
        row = self.audit(target_type="handoff")[-1]
        self.assertEqual((row["actor"], row["via"], row["action"]), ("keepalive", "runner", "handoff.consume"))
        self.assertEqual(set(row["after"]), {"consumed_at", "consumed_by_start"})

    def test_mcp_writes_only_its_own_and_never_consumes(self):
        """D-185: an autonomous session (the task-manager, an agent) may write its own hand-off
        directly; not another session's, and consuming is the runner's."""
        h = self.do("handoff.write", actor="agent:" + SID, via="mcp", autonomous=True, session_id=SID,
                    body={"summary": "mine"})
        self.assertEqual(h["created_by"], "agent:" + SID)
        with self.assertRaisesRegex(actions.Forbidden, "own_session"):
            self.do("handoff.write", actor="agent:" + SID, via="mcp", session_id=SID2, body={"summary": "x"})
        with self.assertRaisesRegex(actions.Forbidden, "not an agent"):
            self.do("handoff.consume", actor="agent:" + SID, via="mcp", handoff_id=h["id"], start_key="k")

    def test_mcp_writes_for_any_id_of_its_cleared_chain(self):
        """D-328 fix round 3: the MCP server's env keeps the pre-/clear id; the save prompt of a second
        /clear names the current one. Every id of the session's chain is its own, nothing wider."""
        new, newer = "00000000-0000-4000-8000-0000000000a1", "00000000-0000-4000-8000-0000000000a2"
        for old, to in ((SID, new), (new, newer)):
            store.state_set(self.conn, "keepalive", json.dumps(["cleared", old]), json.dumps({"to": to, "at": "t"}),
                            "keepalive", "runner")
        for who in (SID, newer):
            for target in (SID, new, newer):
                h = self.do("handoff.write", actor="agent:" + who, via="mcp", session_id=target, body={"summary": "s"})
                self.assertEqual(h["session_id"], target)
            with self.assertRaisesRegex(actions.Forbidden, "own_session"):
                self.do("handoff.write", actor="agent:" + who, via="mcp", session_id=SID2, body={"summary": "x"})

    def test_d305_fields(self):
        """D-305: the owner's messages (verbatim, longer items allowed), in flight, lessons and
        working notes are stored and rendered; a hand-off without them (an older one) renders as before."""
        msg = "Okay, improve the handoff first.\nThen review in a week. " + "x" * 900
        body = dict(self.BODY, owner_messages=[msg], in_flight="branch handoff-plus @ abc1234",
                    lessons=["host python3 is 3.9: run the dashboard tests under .venv"],
                    working_notes=["python3 change_manifest.py main...<branch> --db data/afclaude.db"])
        h = self.do("handoff.write", session_id=SID, body=body)
        self.assertEqual(h["body"]["owner_messages"], [msg])                # verbatim, newline kept in the DB
        self.assertEqual(h["body"]["in_flight"], ["branch handoff-plus @ abc1234"])
        text = store.render_handoff(h)
        self.assertNotIn("\n", text)
        for part in ('The owner\'s messages (verbatim): (1) "Okay, improve the handoff first. Then review',
                     "In flight: (1) branch handoff-plus @ abc1234",
                     "Lessons from this run: (1) host python3 is 3.9",
                     "Working notes: (1) python3 change_manifest.py main...<branch>"):
            self.assertIn(part, text)
        self.assertLess(text.index("The owner's messages"), text.index("Done:"))
        for bad, msg2 in (({"summary": "s", "owner_messages": ["x" * 1501]}, "too long"),
                          ({"summary": "s", "lessons": ["x" * 501]}, "too long"),
                          ({"summary": "s", "working_notes": ["x"] * 31}, "too many"),
                          ({"summary": "s", "owner_messages": ["x" * 1500] * 9}, "hand-off is too long")):
            with self.assertRaisesRegex(ValueError, msg2):
                self.do("handoff.write", session_id=SID, body=bad)
        old = {"id": 3, "created_at": "2026-10-20T10:00:00Z",
               "body": {"summary": "old", "done": ["a"], "in_progress": [], "next_steps": [],
                        "open_question_ids": [], "notes": None}}
        self.assertEqual(store.render_handoff(old),
                         "Hand-off #3 (written 2026-10-20T10:00:00Z). Summary: old Done: (1) a")

    def test_render_is_one_line(self):
        h = self.do("handoff.write", session_id=SID, body=dict(self.BODY, notes="two\nlines"))
        text = store.render_handoff(h)
        self.assertNotIn("\n", text)
        for part in ("Summary: Phase 2 merged", "Done: (1) merged p2", "Next steps: (1) merge compaction (2) live",
                     "Open questions (AFClaude tasks): #7", "Notes: two lines"):
            self.assertIn(part, text)


# ---------------------------------------------------------------- v3 -> v4

class MigrationV4(unittest.TestCase):
    def make_v3(self, path, data=True):
        old = sqlite3.connect(path)
        old.executescript(V3_SCHEMA)
        if data:
            old.executescript(f"""
            INSERT INTO sessions(session_id, cwd, project_dir, stalled, stalled_since, stall_uuid)
                VALUES ('{SID}', '/home/x/proj', '-home-x-proj', 1, '2026-09-30T09:00:00Z', 'n1');
            INSERT INTO limit_hits(session_id, entry_uuid, ts, kind) VALUES ('{SID}', 'n1', '2026-09-30T09:00:00Z', 's');
            INSERT INTO projects(id, name, rank, path, created_at, updated_at)
                VALUES (1, 'proj', 1, '/home/x/proj', '2026-09-30T08:00:00.000Z', '2026-09-30T08:00:00.000Z');
            INSERT INTO tasks(id, title, project_id, stage_seq, priority, status, created_at, updated_at,
                              blocked_question) VALUES
                (1, 'a', 1, 1, 'high', 'pending', '2026-09-30T08:00:00.000Z', '2026-09-30T08:00:00.000Z', NULL),
                (2, 'b', 1, 2, 'low', 'blocked', '2026-09-30T08:01:00.000Z', '2026-09-30T08:01:00.000Z', 'q?');
            INSERT INTO task_events(task_id, ts, event, detail) VALUES (1, '2026-09-30T08:00:00.000Z', 'created', '{{}}'),
                (2, '2026-09-30T08:01:00.000Z', 'created', '{{}}');
            INSERT INTO session_decisions(session_id, decision, decided_at, stall_ref)
                VALUES ('{SID}', 'continue', '2026-09-30T09:01:00.000Z', 'n1');
            INSERT INTO standing_rules(scope, match, decision, created_at)
                VALUES ('project', '/home/x/proj', 'continue', '2026-09-30T08:00:00.000Z');
            """)
        old.commit()
        old.close()

    def counts(self, conn):
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("sessions", "limit_hits", "projects", "tasks", "task_events", "session_decisions",
                          "standing_rules")}

    def test_v3_db_upgrades_in_place_after_a_backup(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "v3.db")
            self.make_v3(path)
            src = sqlite3.connect(path)
            before = self.counts(src)
            src.close()
            with self.assertRaises(store.MigrationNeeded):         # v5 code: a v3 database needs `store.py migrate` first
                actions.perform(store.connect(path), "task.answer", {"task_id": 2, "answer": "y"}, actor="cli", via="cli")
            store.migrate(path)                                    # backup first, then v4's additive part and v5
            conn = store.connect(path)
            try:
                self.assertEqual(store.get_meta(conn, "schema_version"), "5")
                self.assertIsNotNone(store.get_meta(conn, "migrated_v4_at"))
                baks = [f for f in os.listdir(d) if f.startswith("v3.db.v3-") and f.endswith(".bak")]
                self.assertEqual(len(baks), 1)
                b = sqlite3.connect(os.path.join(d, baks[0]))
                self.assertEqual(self.counts(b), before)                         # the copy is the old DB
                self.assertEqual(b.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "3")
                self.assertNotIn("version", {r[1] for r in b.execute("PRAGMA table_info(tasks)")})
                b.close()
                self.assertEqual(self.counts(conn), before)                      # data intact
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue(V4_TABLES <= tables)
                for t in ("projects", "tasks", "standing_rules", "session_decisions"):
                    self.assertEqual({r[0] for r in conn.execute(f"SELECT version FROM {t}")}, {0}, t)
                trig = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
                self.assertTrue({"tasks_version", "projects_version", "audit_log_no_update",
                                 "task_events_no_update"} <= trig)
                self.assertEqual(store.effective_decision(conn, SID), ("continue", "session"))
                self.assertEqual([t["title"] for t in store.execution_order(conn)], ["a"])
                t = actions.perform(conn, "task.answer", {"task_id": 2, "answer": "yes", "version": 0},
                                    actor="cli", via="cli")
                self.assertEqual((t["status"], t["version"]), ("pending", 1))
                self.assertEqual(len(store.audit_log(conn)), 1)
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                conn.close()
            store.migrate(path)                                                  # second migrate: no-op
            conn = store.connect(path)
            try:
                self.assertEqual(len([f for f in os.listdir(d) if f.endswith(".bak")]), 1)
                self.assertEqual(store.get_task(conn, 2)["version"], 1)
                store.init(conn)                                                 # idempotent
                self.assertEqual(len(store.audit_log(conn)), 1)
            finally:
                conn.close()

    def test_empty_v3_db_is_migrated_too(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "v3.db")
            self.make_v3(path, data=False)
            store.migrate(path)
            conn = store.connect(path)
            try:
                self.assertEqual(store.get_meta(conn, "schema_version"), "5")
                self.assertEqual(len([f for f in os.listdir(d) if f.endswith(".bak")]), 1)   # migrate always backs up
            finally:
                conn.close()

    def test_fresh_db_is_v5_without_migration_mark(self):
        with tempfile.TemporaryDirectory() as d:
            conn = store.connect(os.path.join(d, "new.db"), create=True)
            try:
                self.assertEqual(store.get_meta(conn, "schema_version"), "5")
                self.assertIsNone(store.get_meta(conn, "migrated_v4_at"))
                self.assertIsNotNone(store.get_meta(conn, "install_id"))
                self.assertFalse([f for f in os.listdir(d) if f.endswith(".bak")])
            finally:
                conn.close()

    def test_v3_code_on_a_v4_db_keeps_working(self):
        """An older checkout (main's v3 store.py) reopening a v4 DB: no downgrade, and its
        plain UPDATEs still bump the versions (triggers live in the DB)."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "v3.db")
            self.make_v3(path)
            store.migrate(path)
            raw = sqlite3.connect(path)
            raw.executescript(V3_SCHEMA.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ")
                              .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ")
                              .replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ")
                              .replace("CREATE TRIGGER ", "CREATE TRIGGER IF NOT EXISTS ")
                              .replace("INSERT INTO meta", "INSERT OR IGNORE INTO meta"))
            raw.execute("UPDATE tasks SET title='by v3' WHERE id=1")
            raw.commit()
            self.assertEqual(raw.execute("SELECT version FROM tasks WHERE id=1").fetchone()[0], 1)
            self.assertEqual(raw.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "5")
            raw.close()


class DrivenSessionsAndRunLog(Base):
    def test_low_level_rows(self):
        s = store.upsert_driven_session(self.conn, SID, kind="task", tmux="afc-00000000", task_id=1)
        self.assertEqual((s["kind"], s["tmux"], s["ended_at"]), ("task", "afc-00000000", None))
        store.upsert_driven_session(self.conn, SID, ended_at=self.clock.t)
        self.assertEqual(store.driven_sessions(self.conn, include_ended=False), [])
        with self.assertRaisesRegex(ValueError, "needs kind"):
            store.upsert_driven_session(self.conn, SID2, tmux="x")
        with self.assertRaisesRegex(ValueError, "unknown driven_sessions fields"):
            store.upsert_driven_session(self.conn, SID, colour="x")
        store.add_run_log(self.conn, "dispatcher", "HOLD", "budget", session_id=SID)
        store.add_run_log(self.conn, "keepalive", "FIRE")
        self.assertEqual([r["decision"] for r in store.run_log(self.conn, "dispatcher")], ["HOLD"])
        self.assertEqual(len(store.run_log(self.conn)), 2)
        self.conn.commit()
        self.assertIn(SID, actions.autonomous_sessions(self.conn))


if __name__ == "__main__":
    unittest.main()
