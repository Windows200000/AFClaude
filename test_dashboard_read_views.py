"""dashboard/read_views.py (docs/phase6c_plan.md §3.4 to §3.6): what two or more pages read, filtered by the
reader's grants ("viewer on A, manager on B" among the readers), its problems and snapshot sections, the rules it
repeats from the writer modules (compared with them), and what it and the page modules may import."""
import ast
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from test_dashboard import SKIP
from test_dashboard_sessions import DbCase

HERE = os.path.dirname(os.path.abspath(__file__))

if not SKIP:
    import actions
    import claude_auth
    import export_quickview
    import host
    import inbox
    import runner
    import store
    from dashboard import read_views
    from dashboard.errors import ApiError
    from dashboard.routes import Visibility


class Data(DbCase):
    """Three projects (AFClaude's own, alpha, beta), the readers of §3.6 and short ways to add rows."""

    def setUp(self):
        super().setUp()
        repo = tempfile.mkdtemp(prefix="afc-repo-")
        self.addCleanup(shutil.rmtree, repo, True)
        patch = mock.patch.object(host, "repo_dir", lambda: repo)
        patch.start()
        self.addCleanup(patch.stop)
        self.own = store.add_project(self.conn, "AFClaude", path=repo)["id"]
        self.a = store.add_project(self.conn, "alpha")["id"]
        self.b = store.add_project(self.conn, "beta")["id"]
        self.conn.commit()
        self.now = datetime.now(timezone.utc)

    def readers(self):
        return {"owner": Visibility(True),
                "viewer a, manager b": Visibility(False, frozenset({self.a, self.b}),
                                                  {self.a: "viewer", self.b: "manager"}),
                "editor a": Visibility(False, frozenset({self.a}), {self.a: "editor"}),
                "viewer own": Visibility(False, frozenset({self.own}), {self.own: "viewer"}),
                "nobody": Visibility(False)}

    def row(self, sql, *values):
        cur = self.conn.execute(sql, values)
        self.conn.commit()
        return cur.lastrowid

    def task(self, title, project, status="pending", kind="task", seq=1, priority="high", **more):
        ts = store.now_iso()
        values = {"title": title, "description": "d", "project_id": project, "status": status, "kind": kind,
                  "stage_seq": seq, "created_at": ts, "updated_at": ts, "priority": priority, **more}
        return self.row(f"INSERT INTO tasks({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                        *values.values())

    def question(self, project, **more):
        return self.task("q", project, "blocked", "question", blocked_question="Which?", **more)

    def notice(self, project):
        return self.row("INSERT INTO notices(created_at, created_by, project_id, title, text) "
                        "VALUES (?, 'test', ?, 't', 't')", store.now_iso(), project)

    def message(self, answered=None, needs=0, **more):
        ts = store.now_iso()
        values = {"created_at": ts, "created_by": "cli", "session_id": "s", "text": "m",
                  "status": "answered" if answered else "pending", "answered_at": answered,
                  "answer": "a" if answered else None, "needs_input": needs, **more}
        return self.row(f"INSERT INTO inbox_messages({', '.join(values)}) VALUES "
                        f"({', '.join('?' * len(values))})", *values.values())

    def later(self):
        return store.iso_ms(self.now + timedelta(hours=1))

    def snapshot(self, name, payload=None, error=None, age=timedelta()):
        store.put_snapshot(self.conn, name, store.DEFAULT_ACCOUNT, state="error" if error else "ok",
                           payload=None if error else json.dumps(payload), error=error, builder=1,
                           computed_at=store.iso_ms(self.now - age))
        self.conn.commit()

    def heartbeat(self, age=timedelta()):
        self.row("INSERT OR REPLACE INTO runner_jobs(name, heartbeat_at, updated_at) VALUES ('runner', ?, ?)",
                 store.iso_ms(self.now - age), store.now_iso())


@unittest.skipIf(bool(SKIP), SKIP)
class Projects(Data):
    def test_each_reader_sees_their_projects_and_what_they_may_do(self):
        want = {"owner": [(self.own, True), (self.a, True), (self.b, True)],
                "viewer a, manager b": [(self.a, False), (self.b, True)],
                "editor a": [(self.a, True)], "viewer own": [(self.own, False)], "nobody": []}
        for name, reader in self.readers().items():
            with self.subTest(name):
                self.assertEqual([(p.id, p.can_write) for p in read_views.projects(self.conn, reader)], want[name])

    def test_no_grant_is_the_same_404_as_no_project(self):
        reader = self.readers()["editor a"]
        self.assertEqual(read_views.project_ref(self.conn, reader, self.a).name, "alpha")
        for pid in (self.b, 999):
            with self.assertRaises(ApiError) as caught:
                read_views.project_ref(self.conn, reader, pid)
            self.assertEqual((caught.exception.status, caught.exception.code), (404, "not_found"))
        with self.assertRaises(ApiError):
            read_views.project_phases(self.conn, reader, self.b, read_views.etas(self.conn, self.now))

    def test_a_colour_of_its_own_or_one_by_id(self):
        self.row("UPDATE projects SET color='#123456' WHERE id=?", self.a)
        colours = {p.id: p.color for p in read_views.projects(self.conn, Visibility(True))}
        self.assertEqual(colours[self.a], "#123456")
        self.assertEqual(colours[self.b], read_views.PALETTE[self.b % len(read_views.PALETTE)])


@unittest.skipIf(bool(SKIP), SKIP)
class ForYou(Data):
    def test_questions_proposals_and_waiting_threads_by_role(self):
        self.question(self.a)
        self.question(self.b)
        self.question(None)
        self.question(self.a, decision_id="D-001")                  # a proposal: the owner's
        self.question(self.b, blocked_by="agent")                   # not forwarded yet: nobody's
        self.task("Waits for a word", self.b, "blocked", blocked_question="Go?")
        self.message(answered=self.later(), needs=1)                # AFClaude's own project's thread
        self.message(answered=self.later(), needs=0)                # answered, nothing asked
        on_notice = self.notice(self.b)
        self.message(answered=self.later(), needs=1, notice_id=on_notice)      # under the notice, no card
        want = {"owner": 6, "viewer a, manager b": 2, "editor a": 1, "viewer own": 0, "nobody": 0}
        for name, reader in self.readers().items():
            with self.subTest(name):
                self.assertEqual(read_views.for_you(self.conn, reader), want[name])
        self.assertEqual(len(read_views.open_questions(self.conn, self.readers()["viewer a, manager b"])), 3)
        self.assertEqual(len(read_views.threads(self.conn, self.readers()["viewer own"])), 2)

    def test_a_dismissed_notices_thread_is_a_card_again(self):
        notice = self.notice(self.b)
        self.message(answered=self.later(), needs=1, notice_id=notice)
        self.row("UPDATE notices SET dismissed_at=? WHERE id=?", store.now_iso(), notice)
        found = read_views.threads(self.conn, self.readers()["viewer a, manager b"])
        self.assertEqual([(t.project_id, t.needs_you, t.can_write) for t in found], [(self.b, True, True)])

    def test_a_thread_with_another_projects_answer_is_hidden_from_who_cant_see_it(self):
        root = self.message(answered=self.later(), question_id=self.question(self.a))
        self.message(parent_id=root, question_id=self.question(self.b))
        self.assertEqual(read_views.threads(self.conn, self.readers()["editor a"]), [])
        self.assertEqual(len(read_views.threads(self.conn, self.readers()["viewer a, manager b"])), 1)

    def test_nothing_at_all(self):
        reader = Visibility(True)
        self.assertEqual((read_views.for_you(self.conn, reader), read_views.open_questions(self.conn, reader),
                          read_views.threads(self.conn, reader),
                          read_views.order(self.conn, reader, read_views.etas(self.conn, self.now)),
                          read_views.current_project(self.conn, True), read_views.lineup([], None)),
                         (0, [], [], [], None, (None, [])))

    def test_a_thread_needs_an_answer_as_the_inbox_says(self):
        early, late = "2026-01-01T00:00:00.000Z", "2026-01-02T00:00:00.000Z"
        def m(at, answered=None, needs=0):
            return {"created_at": at, "answered_at": answered, "needs_input": needs}
        for rows in ([m(early)], [m(early, late, 1)], [m(early, late, 0)], [m(early, early, 1), m(late)],
                     [m(early, late, 1), m(early, early, 0)], [m(early, early, 1), m(early, late, 0)]):
            self.assertEqual(read_views.needs_answer(rows), inbox.thread_needs_input(rows), rows)


@unittest.skipIf(bool(SKIP), SKIP)
class Phases(Data):
    def test_grouped_and_single_stages_with_eta(self):
        first = self.task("Dashboard 6a: Sign in", self.a, "done", seq=1)
        second = self.task("Dashboard 6b: Pages", self.a, "in_progress", seq=3)
        lone = self.task("Tidy up", self.a, seq=2)
        self.task("Dropped", self.a, "cancelled", seq=4)
        self.question(self.a)
        self.snapshot("eta", {"stages": [{"id": second, "eta_days": 2.0},
                                         {"id": lone, "eta_days": None}]})
        eta = read_views.etas(self.conn, self.now)
        phases = read_views.project_phases(self.conn, Visibility(True), self.a, eta)
        self.assertEqual([(p.id, p.name, p.state, p.eta_ms) for p in phases],
                         [(f"p{self.a}-6", "Dashboard 6", "doing", 2 * read_views.DAY_MS),
                          (str(lone), "Tidy up", "pending", None)])
        self.assertEqual([(s.id, s.title, s.state) for s in phases[0].subtasks],
                         [(str(first), "Sign in", "done"), (str(second), "Pages", "doing")])
        self.assertEqual(phases[1].subtasks, ())

    def test_a_missing_a_failed_and_an_old_eta_section_give_no_date(self):
        stage = self.task("x", self.a)
        for state, put in (("missing", None), ("failed", {"error": "boom"}),
                           ("stale", {"payload": {"stages": [{"id": stage, "eta_days": 1}]},
                                      "age": timedelta(minutes=16)})):
            if put:
                self.snapshot("eta", **put)
            eta = read_views.etas(self.conn, self.now)
            self.assertEqual((eta.source.state, dict(eta.by_task)), (state, {}))
        self.assertIsNone(read_views.project_phases(self.conn, Visibility(True), self.a, eta)[0].eta_ms)

    def test_a_date_counts_from_now(self):
        self.snapshot("eta", {"stages": [{"id": 1, "done_at": store.iso_ms(self.now + timedelta(hours=1)),
                                          "eta_days": 5}]})
        self.assertAlmostEqual(read_views.etas(self.conn, self.now).by_task[1], 3_600_000, delta=1)

    def test_phase_states_as_the_quickview_says(self):
        words = {"done": "done", "in_progress": "doing", "finishing": "finishing", "blocked": "blocked",
                 "pending": "pending"}
        for first in words:
            for second in words:
                theirs = export_quickview._phase_status([{"status": first}, {"status": second}])
                self.assertEqual(read_views._phase_state([words[first], words[second]]), words[theirs])

    def test_order_lineup_and_current(self):
        low = self.task("low of alpha", self.a, seq=1, priority="low")
        high = self.task("high of beta", self.b, seq=1)
        also = self.task("high of alpha", self.a, seq=2)
        self.task("built", self.b, "finishing", seq=2)
        self.task("done", self.b, "done", seq=3)
        eta = read_views.etas(self.conn, self.now)
        ordered = read_views.order(self.conn, Visibility(True), eta)
        self.assertEqual([p.name for p in ordered], ["high of alpha", "high of beta", "built", "low of alpha"])
        self.assertEqual([p.name for p in read_views.order(self.conn, self.readers()["editor a"], eta)],
                         ["high of alpha", "low of alpha"])
        self.assertEqual(read_views.current_project(self.conn, False), self.a)
        current, after = read_views.lineup(ordered, self.b)
        self.assertEqual((current.task_ids, [p.task_ids for p in after]), ((high,), [(also,), (low,)]))
        for n in range(12):
            self.task(f"more {n}", self.b, seq=10 + n)
        self.assertEqual(len(read_views.lineup(read_views.order(self.conn, Visibility(True), eta), self.a)[1]),
                         read_views.LINEUP_MAX)

    def test_the_running_project_is_the_one_in_the_log(self):
        self.task("next pick", self.a)
        self.row("INSERT INTO driven_sessions(session_id, kind, started_at, project_id) "
                 "VALUES ('s1', 'task-manager', ?, ?)", store.now_iso(), self.b)
        self.row("INSERT INTO run_log(ts, component, session_id, decision) VALUES (?, 'keepalive', 's1', 'fire')",
                 store.now_iso())
        self.assertEqual(read_views.current_project(self.conn, True), self.b)
        self.assertEqual(read_views.current_project(self.conn, False), self.a)


@unittest.skipIf(bool(SKIP), SKIP)
class Problems(Data):
    def state(self):
        return read_views.runner_state(self.conn, read_views.pause(self.conn), self.now)

    def healthy(self, kind="night"):
        self.heartbeat()
        self.snapshot("next_run", {"kind": kind})

    def test_working_only_while_a_run_goes(self):
        for kind, want in (("night", "idle"), ("after_reset", "idle"), ("now", "working"), ("sprint", "working")):
            self.healthy(kind)
            self.assertEqual((self.state().state, self.state().why), (want, None), kind)

    def test_what_cant_be_read_is_a_problem_never_idle(self):
        self.assertEqual((self.state().state, self.state().why), ("problem", "runner_silent"))
        self.heartbeat()
        for put in (None, {"error": "boom"}, {"payload": {"kind": "now"}, "age": timedelta(minutes=4)},
                    {"payload": ["not an object"]}, {"payload": {}}):
            if put:
                with mock.patch.object(read_views.log, "error"):
                    self.snapshot("next_run", **put)
                    self.assertEqual(self.state().why, "state_unread", put)
            else:
                self.assertEqual(self.state().why, "state_unread")
        self.healthy("now")
        self.heartbeat(timedelta(minutes=4))
        self.assertEqual(self.state().why, "runner_silent")

    def test_the_pause_by_hand_and_by_an_error(self):
        self.healthy("now")
        self.assertIsNone(read_views.pause(self.conn))
        actions.perform(self.conn, "automation.set", {"paused": True, "reason": "holiday"}, actor="cli", via="cli")
        paused = read_views.pause(self.conn)
        self.assertEqual((paused.reason, paused.by_error, self.state().state), ("holiday", False, "idle"))
        self.row("UPDATE settings SET updated_by='runner:keepalive' WHERE key='automation_paused'")
        self.assertEqual((read_views.pause(self.conn).by_error, self.state().why), (True, "stopped_on_error"))

    def test_the_login_and_the_backup(self):
        self.healthy()
        since = "2026-01-01T00:00:00+00:00"
        actions.state_save(self.conn, claude_auth.COMPONENT, {claude_auth.KEY: {"expired": True, "since": since}},
                           mode="file", actor="runner:keepalive", via="runner")
        self.assertEqual((read_views.login_expired_since(self.conn), self.state().why), (since, "signed_out"))
        store.put_backup_problem(self.conn, source="daily", kind="backup", cause="other", subject="s", detail="d",
                                 at=since)
        self.conn.commit()
        self.assertEqual(read_views.backup_failing_since(self.conn, Visibility(True)), since)
        self.assertIsNone(read_views.backup_failing_since(self.conn, self.readers()["viewer a, manager b"]))

    def test_the_names_are_the_writers(self):
        self.assertEqual((read_views.LOGIN_COMPONENT, read_views.LOGIN_KEY), (claude_auth.COMPONENT, claude_auth.KEY))
        self.assertEqual(read_views.RUNNER_ROW, actions.RUNNER_ROW)
        self.assertEqual(read_views.HEARTBEAT_STALE, runner.HEALTH_STALE)


# What read_views and the page modules may import of this repository: the database reads, the rules about who may,
# and the dashboard's own frame. A page step that needs more adds it here, after checking it brings no writer,
# runner, keep-alive or model code.
ALLOWED = {"colors", "store", "permissions", "roles", "pictures", "dashboard", "dashboard.api_types", "dashboard.errors",
           "dashboard.login", "dashboard.routes", "dashboard.read_views", "dashboard.markdown", "dashboard.pages",
           "dashboard.snapshot_models", "schedule", "prompts"}
# never loaded by reading (design §4)
FORBIDDEN = {"actions", "keepalive", "runner", "dispatcher", "status_snapshot", "export_quickview", "inbox",
             "inbox_worker", "pacing", "limit_ratio", "stage_eta", "compact_timing", "run_metrics", "fillup",
             "usage_model", "claude_auth", "backup", "runner_state", "driven"}


def imported(path):
    """The modules of this repository that the file imports, anywhere in it."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.update(f"{node.module}.{a.name}" if node.module == "dashboard" else node.module
                         for a in node.names)
    return {n for n in names if os.path.exists(os.path.join(HERE, *n.split(".")) + ".py")
            or os.path.isdir(os.path.join(HERE, *n.split(".")))}


@unittest.skipIf(bool(SKIP), SKIP)
class Boundary(unittest.TestCase):
    def test_read_views_and_the_pages_import_only_what_reads(self):
        pages = glob.glob(os.path.join(HERE, "dashboard", "pages", "*.py"))
        for path in [os.path.join(HERE, "dashboard", "read_views.py"), *pages]:
            # settings.py and server.py read settings, whose one source of values and defaults is actions.py; a page
            # writes through dashboard/writes.py alone: postbox.py the put-away marks (D-635, D-634), server.py one press
            also = {"actions"} if os.path.basename(path) in ("settings.py", "server.py") else set()
            if os.path.basename(path) == "read_views.py":
                also.add("owner_words")     # who wrote a message, by the delivery's own rule (D-192): writes nothing
            if os.path.basename(path) == "tidy.py":     # the cards as decision_compaction has them; one press, by writes
                also |= {"decision_compaction", "decisions", "dashboard.writes"}
            if os.path.basename(path) in ("postbox.py", "server.py", "talk.py"):
                also.add("dashboard.writes")
            if os.path.basename(path) == "projects.py":     # X4: the three presses, by writes; a refusal's type
                also |= {"actions", "dashboard.writes"}
            if os.path.basename(path) == "colors.py":       # the colours and one's own settings, by writes
                also.add("dashboard.writes")
            if os.path.basename(path) == "settings.py":     # the one setting written so far (D-732)
                also.add("dashboard.writes")
            if os.path.basename(path) == "talk.py":
                also.add("dashboard.stepup")        # the fresh sign-in for a yes to a changed decision
            if os.path.basename(path) == "server.py":
                also.add("identity")        # host_name only (below): this server is no "other computer" (D-574)
                also.add("host_view")       # reads the stored state of the part on the server; its one write is below
            if os.path.basename(path) == "storage.py":      # making room: the list from files.py; two presses, by writes
                also |= {"files", "dashboard.writes"}
            if os.path.basename(path) == "files.py":    # the upload and a file's bytes; the row by writes.py
                also |= {"files", "dashboard.writes"}
            if os.path.basename(path) == "decisions.py":
                also |= {"decisions", "owner_words"}      # whose words an entry holds (D-192): neither writes
                # its writes go by writes.py; from actions only chat_change (what Undo can take back) is read, from
                # inbox only rate_ok (X3)
                also |= {"actions", "inbox", "dashboard.writes"}
            more = {n for n in imported(path) if not n.startswith("dashboard.pages.")} - ALLOWED - also
            self.assertEqual(more, set(), os.path.relpath(path, HERE))

    def test_the_settings_and_server_pages_take_only_the_read_from_actions(self):
        for name in ("settings.py", "server.py"):
            with open(os.path.join(HERE, "dashboard", "pages", name)) as f:
                tree = ast.parse(f.read())
            used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                    and isinstance(n.value, ast.Name) and n.value.id == "actions"}
            self.assertEqual(used, {"settings"}, name)
            # each also writes one thing through writes.perform: server.py the owner's "Install now" (D-692, D-718),
            # settings.py who may create a project (D-732)
            self.assertEqual([n.args[1].value for n in ast.walk(tree) if isinstance(n, ast.Call)
                              and isinstance(n.func, ast.Attribute) and n.func.attr == "perform"],
                             ["host.renew"] if name == "server.py" else ["setting.set"], name)
            self.assertEqual([n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "actions"], [])

    def test_the_server_page_takes_only_the_host_name_from_identity(self):
        with open(os.path.join(HERE, "dashboard", "pages", "server.py")) as f:
            tree = ast.parse(f.read())
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name) and n.value.id == "identity"}
        self.assertEqual(used, {"host_name"})
        self.assertEqual([n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "identity"], [])

    def test_loading_read_views_loads_no_writer_or_model_module(self):
        code = "import sys, json; import dashboard.read_views; print(json.dumps(sorted(sys.modules)))"
        out = subprocess.run([sys.executable, "-c", code], cwd=HERE, check=True, capture_output=True, text=True)
        self.assertEqual(FORBIDDEN & set(json.loads(out.stdout)), set())


if __name__ == "__main__":
    unittest.main()
