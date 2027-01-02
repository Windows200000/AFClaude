"""The projects endpoints (dashboard/pages/projects.py, docs/phase6c_plan.md §3.6, §4.4) with real users, grants and
sessions: who gets which project, the state rule, empty data, unread snapshot sections, a failed read, paging."""
import json
import sqlite3
import unittest
from datetime import timedelta
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import actions
    import export_quickview
    import inbox
    import store
    from dashboard import read_views, sessions
    from dashboard.app import create_app
    from dashboard.pages import projects


GOALS = """# Goals
1. [x] Collect the recipes
2. [~] Share them: with the family
3. [!] Print a booklet
Side work
- [ ] Tidy the pantry
"""


@unittest.skipIf(bool(SKIP), SKIP)
class Endpoints(Data):
    def setUp(self):
        super().setUp()
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.clients = {name: self.client(*grants) for name, grants in {
            "owner": [("owner", None, None)],
            "viewer a, manager b": [("project", self.a, "viewer"), ("project", self.b, "manager")],
            "editor a": [("project", self.a, "editor")],
            "no grant": []}.items()}
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)

    def client(self, *grants):
        uid = store.add_user(self.conn, "person", "u", "test")["id"]
        for scope, project, level in grants:
            store.add_grant(self.conn, uid, scope, project, level, "manual", "test")
        raw = sessions.new_id()
        store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                               factors=["password", "totp"], user_agent=None, authenticated_at=store.now_iso())
        self.conn.commit()
        client = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        client.cookies.set(sessions.COOKIE, raw)
        return client

    def get(self, who, path=""):
        return self.clients[who].get("/api/v1/projects" + path)

    def card(self, who, project):
        return next(p for p in self.get(who).json()["projects"] if p["id"] == project)

    def running(self, *project_ids):
        self.heartbeat()
        self.snapshot("next_run", {"kind": "now"})
        self.snapshot("runtime", {"sessions": [{"session_id": f"s{p}", "project_id": p, "state": "working"}
                                               for p in project_ids]})

    def doc(self, project, name, text):
        found = store.ensure_doc(self.conn, project, name, "test")
        store.add_doc_entry(self.conn, found["id"], "append", text, "test", "cli")
        self.conn.commit()

    def decision(self, did, project, state="active"):
        self.row("INSERT INTO decisions(id, ord, date, title, words, body, body_sha256, imported_at, updated_at, updated_by, state, project_id, origin) "
                 "VALUES (?, 0, '2027-01-01', 't', 'w', 'b', 'h', '2027-01-01T00:00:00.000Z', '2027-01-01T00:00:00.000Z', 'test', ?, ?, 'db')", did, state, project)

    def test_the_endpoints_and_their_roles(self):
        self.assertEqual([(e.name, e.access, e.role, e.project) for e in projects.ENDPOINTS],
                         [("project_add", "session", "manager", None),
                          ("project_edit", "session", "manager", "project"),
                          ("suggestion_review", "session", "editor", projects._suggestion_project),
                          ("projects", "session", "viewer", None), ("project", "session", "viewer", "project"),
                          ("project_lately", "session", "viewer", "project"),
                          ("project_threads", "session", "viewer", "project")])
        self.assertEqual((self.get("nobody").status_code, self.get("no grant").status_code), (401, 403))

    def test_a_project_without_a_grant_is_in_no_list_and_answers_404(self):
        names = {who: [p["name"] for p in self.get(who).json()["projects"]]
                 for who in ("owner", "viewer a, manager b", "editor a")}
        self.assertEqual(names, {"owner": ["AFClaude", "alpha", "beta"], "viewer a, manager b": ["alpha", "beta"],
                                 "editor a": ["alpha"]})
        for tail in ("", "/lately", "/threads"):
            for who, project, status in (("editor a", self.b, 404), ("editor a", self.own, 404), ("owner", 999, 404),
                                         ("editor a", self.a, 200)):
                self.assertEqual(self.get(who, f"/{project}{tail}").status_code, status, (who, project, tail))

    def test_each_role_writes_where_it_may(self):
        cards = {p["name"]: p for p in self.get("viewer a, manager b").json()["projects"]}
        self.assertEqual((cards["alpha"]["can_write"], cards["beta"]["can_write"]), (False, True))
        self.assertEqual((cards["alpha"]["built_in"], self.card("owner", self.own)["built_in"]), (False, True))

    def test_colour_and_default_colour(self):
        self.row("UPDATE projects SET color='#102030' WHERE id=?", self.a)
        card = self.card("owner", self.a)
        self.assertEqual(card["color"], "#102030")
        self.assertEqual(card["default_color"], read_views.PALETTE[self.a % len(read_views.PALETTE)])
        self.assertEqual(self.card("owner", self.b)["color"], read_views.PALETTE[self.b % len(read_views.PALETTE)])

    def test_the_state_rule(self):
        rule = projects.activity
        self.assertEqual(rule(paused=False, running=True, asking=True, waiting=True), "working")
        self.assertEqual(rule(paused=True, running=True, asking=False, waiting=True), "turn")
        self.assertEqual(rule(paused=False, running=False, asking=True, waiting=True), "you")
        self.assertEqual(rule(paused=False, running=False, asking=False, waiting=True), "turn")
        self.assertEqual(rule(paused=False, running=False, asking=False, waiting=False), "idle")

    def test_the_state_of_each_project(self):
        self.task("Sow", self.a)
        self.task("Dig", self.b)
        self.question(self.b)
        self.running(self.a)
        self.assertEqual([(c["name"], c["activity"], c["for_you"]) for c in self.get("owner").json()["projects"]],
                         [("AFClaude", "idle", 0), ("alpha", "working", 0), ("beta", "you", 1)])
        # a viewer answers nothing
        self.assertEqual(self.card("viewer a, manager b", self.b)["for_you"], 1)
        self.assertEqual(self.card("owner", self.a)["paused"], False)
        store.put_project_pause(self.conn, self.a, True, "x", "test")
        self.conn.commit()
        self.assertEqual((self.card("owner", self.a)["paused"], self.card("owner", self.a)["activity"]),
                         (True, "turn"))

    def test_for_you_counts_only_where_one_may_answer(self):
        self.question(self.a)
        self.assertEqual((self.card("viewer a, manager b", self.a)["for_you"], self.card("editor a", self.a)["for_you"]),
                         (0, 1))

    def test_phases_eta_and_an_unread_section(self):
        self.task("Dashboard 1a: Sow", self.a, status="done", seq=1)
        second = self.task("Dashboard 1b: Water", self.a, seq=2)
        self.running()
        self.snapshot("eta", {"stages": [{"id": second, "done_at": None, "eta_days": 2.0}]})
        body = self.get("owner").json()
        self.assertEqual(body["unread"], [])
        phase = next(p for p in body["projects"] if p["id"] == self.a)["phases"][0]
        self.assertEqual((phase["eta_ms"], [s["state"] for s in phase["subtasks"]]), (172_800_000, ["done", "pending"]))
        # eta is built every 5 minutes: 10 minutes old still counts, 16 don't
        for age, unread in ((10, []), (16, ["eta"])):
            self.snapshot("eta", {"stages": []}, age=timedelta(minutes=age))
            self.assertEqual(self.get("owner").json()["unread"], unread, age)
        self.snapshot("eta", error="boom")
        self.snapshot("runtime", error="boom")
        r = self.get("owner")
        self.assertEqual(r.json()["unread"], ["running", "eta"])
        self.assertEqual({p["activity"] for p in r.json()["projects"] if p["id"] == self.a}, {"turn"})
        self.assertNotIn("boom", r.text)

    def test_what_runs_is_unread_without_a_runner(self):
        self.snapshot("eta", {"stages": []})
        self.assertEqual(self.get("owner").json()["unread"], ["running"])

    def test_decisions_counted_as_the_decisions_page_lists_them(self):
        self.decision("D-900", self.a)
        self.decision("D-901", self.a, "proposed")
        self.decision("D-902", self.b)
        self.assertEqual((self.card("owner", self.a)["decisions"], self.card("editor a", self.a)["decisions"]), (2, 1))

    def test_empty_data(self):
        self.running()
        self.snapshot("eta", {"stages": []})
        body = self.get("editor a").json()
        self.assertEqual(body["unread"], [])
        self.assertEqual((body["projects"][0]["phases"], body["projects"][0]["activity"]), ([], "idle"))
        for tail, empty in (("", {"goals": [], "reports": [], "suggestions": [], "files_unread": "", "files_more": 0, "clearing": None}),
                            ("/lately", {"items": [], "next_before": None}),
                            ("/threads", {"threads": [], "next_before": None, "unread": []})):
            self.assertEqual(self.get("editor a", f"/{self.a}{tail}").json(), empty)

    def test_goals_documents_and_suggestions(self):
        self.doc(self.a, "goals", GOALS)
        self.doc(self.a, "progress", "p")
        self.doc(self.a, "review:garden", "r")
        self.doc(self.b, "alerts", "other")
        store.add_proposal(self.conn, self.a, None, "agent", "task.add", {}, None, "Add a compost bin")
        store.add_proposal(self.conn, self.a, None, "agent", "decision.add", {}, None, "Record a choice")
        self.conn.commit()
        body = self.get("editor a", f"/{self.a}").json()
        self.assertEqual([(g["text"], g["state"]) for g in body["goals"]],
                         [("Collect the recipes", "done"), ("Share them: with the family", "doing"),
                          ("Print a booklet", "open"), ("Tidy the pantry", "open")])
        self.assertEqual(sorted(r["title"] for r in body["reports"]), ["Goals", "Progress", "Review garden"])
        # one about a decision goes by who may write there (D-735)
        self.assertEqual(sorted(s["text"] for s in body["suggestions"]), ["Add a compost bin", "Record a choice"])
        viewer = self.get("viewer a, manager b", f"/{self.a}").json()
        self.assertEqual([s["text"] for s in viewer["suggestions"]], ["Add a compost bin"])
        self.assertEqual(len(self.get("owner", f"/{self.a}").json()["suggestions"]), 2)

    def test_the_chats_values_are_the_owners_and_only_with_a_chat(self):
        def clearing(who="owner", project=self.a):
            return self.get(who, f"/{project}").json()["clearing"]
        self.assertIsNone(clearing())                                   # no task-manager chat
        self.row("UPDATE projects SET manager_session='s' WHERE id IN (?, ?)", self.a, self.b)
        self.assertEqual(clearing()["state"], "unread")                 # no reading yet
        mine = {"project_id": self.a, "context": 60_000, "threshold": 180_000, "amber_tokens": 155_000,
                "fresh_cost": 1.6, "fresh_clears": 4, "fresh_usual": 1.6, "fresh_amber": 2.0, "fresh_red": 2.4}
        self.snapshot("contexts", {"projects": [mine, {"project_id": self.b, "error": "OSError: secret path"}]})
        self.assertEqual(clearing(), {"state": "ok", "context": 60_000, "threshold": 180_000, "amber": 155_000,
                                      "fresh_session": 1.6, "fresh_amber": 2.0, "fresh_red": 2.4, "fresh_clears": 4})
        broken = self.get("owner", f"/{self.b}")
        self.assertEqual((broken.json()["clearing"]["state"], broken.json()["clearing"]["context"]), ("error", None))
        self.assertNotIn("secret", broken.text)
        for who, project in (("viewer a, manager b", self.a), ("viewer a, manager b", self.b), ("editor a", self.a)):
            self.assertIsNone(clearing(who, project), who)
        self.assertEqual(self.get("no grant", f"/{self.a}").status_code, 403)
        self.snapshot("contexts", {"projects": [mine]}, age=timedelta(hours=1))
        self.assertEqual(clearing()["state"], "unread")                 # old: never shown as the chat now

    def test_lately_pages_newest_first(self):
        for i in range(5):
            self.task(f"job {i}", self.a, status="done", done_at=f"2027-01-0{1 + i // 2}T00:00:00.000Z")
        self.task("not done", self.a)
        seen, before = [], ""
        while True:
            body = self.get("owner", f"/{self.a}/lately?limit=2{before}").json()
            seen += [item["text"] for item in body["items"]]
            if body["next_before"] is None:
                break
            before = f"&before={body['next_before']}"
        self.assertEqual(seen, ["job 4", "job 3", "job 2", "job 1", "job 0"])

    def test_conversations_page_and_are_read_by_a_viewer(self):
        notice = self.notice(self.a)
        first = self.message(answered=self.later(), notice_id=notice)       # under its notice, not a card here
        for _ in range(2):
            root = self.message(answered=self.later(), needs=1)             # AFClaude's own: no notice, no question
            self.row("UPDATE inbox_messages SET question_id=? WHERE id=?", self.question(self.a), root)
        body = self.get("viewer a, manager b", f"/{self.a}/threads?limit=1").json()
        self.assertEqual([t["needs_you"] for t in body["threads"]], [True])
        self.assertEqual([(m["mine"], m["text"]) for m in body["threads"][0]["messages"]],
                         [(False, "Which?"), (True, "m"), (False, "a")])        # D-304: the question first
        more = self.get("viewer a, manager b", f"/{self.a}/threads?limit=1&before={body['next_before']}").json()
        self.assertEqual((len(more["threads"]), more["next_before"]), (1, None))
        self.assertNotIn(first, [t["id"] for t in body["threads"] + more["threads"]])

    def test_a_page_of_conversations_stays_under_the_cap(self):
        for _ in range(3):
            root = self.message(answered=self.later(), text="x" * 400)
            self.row("UPDATE inbox_messages SET question_id=? WHERE id=?", self.question(self.a), root)
        with mock.patch.object(projects, "THREADS_BYTES", 900):
            body = self.get("owner", f"/{self.a}/threads").json()
        self.assertEqual((len(body["threads"]), body["next_before"] is not None), (1, True))

    def test_a_failed_read_is_503(self):
        with mock.patch.object(store, "list_projects", side_effect=sqlite3.OperationalError("disk I/O error")):
            r = self.get("owner")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (503, "unavailable"))
        self.assertNotIn("disk", r.text)


@unittest.skipIf(bool(SKIP), SKIP)
class SameAsTheRunner(Data):
    def test_goals_are_read_as_the_quickview_reads_them(self):
        long = "4. [ ] " + "word " * 60
        theirs = [(g["marker"], g["text"]) for g in export_quickview.parse_goals(GOALS + "\n" + long)]
        self.assertEqual(read_views.parse_goals(GOALS + "\n" + long), theirs)

    def test_the_reset_hours_default(self):
        self.assertEqual(actions.get_setting(self.conn, "ui_chat_reset_hours"), read_views.CHAT_RESET_HOURS)

    def test_message_states_as_the_box_shows_them(self):
        root = self.message(status="noted", answered=None)
        for status, verdict in (("pending", None), ("pending", "now"), ("error", None), ("included", "note")):
            self.message(parent_id=root, status=status, verdict=verdict)
        rows = store.inbox_thread_rows(self.conn, root)
        got = read_views.messages(self.conn, read_views.Thread(root, None, rows, False, True),
                                  read_views.Extras({}, False, None))
        self.assertEqual([(m.noted, m.sorting, m.failed) for m in got],
                         [(True, False, False), (False, True, False), (False, False, False), (False, False, True),
                          (True, False, False)])
        self.assertEqual([m.failed for m in got],
                         [inbox.message_view(r)["status"] == "error" for r in rows])

    def test_offered_answers_stand_on_the_newest_reply(self):
        root = self.message(answered="2027-01-01T00:00:01.000Z", needs=1, answer_parts=json.dumps(
            [{"text": "one", "at": "2027-01-01T00:00:00.000Z", "options": ["Yes, sow it"]},
             {"text": "two", "at": "2027-01-01T00:00:01.000Z", "options": ["Yes, water it"]}]))
        rows = store.inbox_thread_rows(self.conn, root)
        got = read_views.messages(self.conn, read_views.Thread(root, None, rows, True, True),
                                  read_views.Extras({}, False, None))
        self.assertEqual([m.suggestions for m in got if not m.mine], [(), tuple(inbox.offered_options(rows))])


if __name__ == "__main__":
    unittest.main()
