"""The postbox and putting a notice away (dashboard/pages/postbox.py; D-634 to D-637): who gets which entry, and
the two writes. Names and texts are made up."""
from __future__ import annotations

import json
import unittest

from test_dashboard import PUBLIC, SKIP
import test_dashboard_page_projects as projects_page
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import actions
    import store
    from dashboard import read_views, routes, sessions
    from dashboard.app import create_app
    from dashboard.pages import home, postbox

FUTURE, PAST = "2099-01-01T00:00:00.000Z", "2000-01-01T00:00:00.000Z"


@unittest.skipIf(bool(SKIP), SKIP)
class Postbox(Data):
    client = projects_page.Endpoints.client

    def setUp(self):
        super().setUp()
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.users, self.clients = {}, {}
        for name, grants in {"owner": [("owner", None, None)],
                             "viewer a, manager b": [("project", self.a, "viewer"), ("project", self.b, "manager")],
                             "editor a": [("project", self.a, "editor")]}.items():
            self.clients[name] = self.client(*grants)
            self.users[name] = self.conn.execute("SELECT MAX(id) FROM users").fetchone()[0]
        self.other = store.add_user(self.conn, "person", "Sam", "test")["id"]
        self.conn.commit()

    def decision(self, did, project, title="Use clay pots"):
        self.row("INSERT INTO decisions(id, ord, date, title, words, body, body_sha256, imported_at, updated_at, "
                 "updated_by, state, type, project_id, origin) VALUES (?, 0, '2027-01-01', ?, 'w', 'b', 'h', ?, ?, "
                 "'test', 'active', 'owner', ?, 'db')", did, title, PAST, PAST, project)

    def audit(self, action, target, ident, actor, before=None, after=None, ts=None):
        return self.row("INSERT INTO audit_log(ts, actor, via, action, target_type, target_id, before, after) "
                        "VALUES (?, ?, 'dashboard', ?, ?, ?, ?, ?)", ts or store.now_iso(), actor, action, target,
                        str(ident), before and json.dumps(before), after and json.dumps(after))

    def added(self, did, by=None, **more):
        return self.audit("decision.add", "decision", did, by or f"user:{self.other}", after={"id": did}, **more)

    def items(self, who="viewer a, manager b"):
        return self.clients[who].get("/api/v1/postbox").json()["items"]

    def post(self, who, path, body, token=True):
        client = self.clients[who]
        headers = {"Origin": PUBLIC, "Content-Type": "application/json"}
        if token:
            headers["X-CSRF-Token"] = sessions.csrf_token(client.cookies.get(sessions.COOKIE))
        return client.post("/api/v1/" + path, content=json.dumps(body), headers=headers)

    def test_the_endpoints_and_their_roles(self):
        self.assertEqual([(e.name, e.method, e.role) for e in postbox.ENDPOINTS],
                         [("postbox", "GET", "viewer"), ("postbox_put_away", "POST", "viewer"),
                          ("notice_put_away", "POST", "viewer")])
        self.assertTrue(set(postbox.ENDPOINTS) <= set(routes.ENDPOINTS))
        anonymous = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        self.assertEqual(anonymous.get("/api/v1/postbox").status_code, 401)

    def test_other_users_decisions_only_in_projects_the_reader_sees(self):
        for did, project in (("D-001", self.a), ("D-002", self.b), ("D-003", None)):
            self.decision(did, project)
            self.added(did)
        self.assertEqual([e["project"] for e in self.items()], [None, self.b, self.a])
        self.assertEqual([e["project"] for e in self.items("editor a")], [None, self.a])
        self.assertEqual(self.items()[0]["who"], "Sam")
        # access lost: no entry and no count, no trace
        self.row("DELETE FROM grants WHERE user_id=? AND project_id=?", self.users["viewer a, manager b"], self.b)
        self.assertEqual([e["project"] for e in self.items()], [None, self.a])

    def test_own_claudes_and_unknown_hands_are_no_entries(self):
        self.decision("D-001", self.a)
        for actor in (f"user:{self.users['viewer a, manager b']}", "task-manager:s", "owner", "cli", "machine:1"):
            self.added("D-001", actor)
        self.audit("decision.add", "decision", "D-001", "task-manager:s", after={"evidence": "chat:s:u"})
        self.assertEqual(self.items(), [])

    def test_what_claude_recorded_for_a_user_is_theirs(self):
        self.decision("D-001", self.a)
        message = self.message(created_by=f"user:{self.other}")
        self.audit("decision.add", "decision", "D-001", "task-manager:s", after={"evidence": f"inbox:{message}"})
        self.assertEqual([(e["who"], e["what"]) for e in self.items()], [("Sam", "decided")])
        mine = self.message(created_by=f"user:{self.users['editor a']}")
        self.audit("decision.add", "decision", "D-001", "task-manager:s", after={"evidence": f"inbox:{mine}"})
        self.assertEqual(len(self.items("editor a")), 1)

    def test_a_change_shows_what_changed_and_is_a_new_entry(self):
        self.decision("D-001", self.a, title="Use glazed pots")
        first = self.added("D-001")
        self.assertEqual(self.post("editor a", "postbox/put-away", {"id": first}).status_code, 200)
        self.assertEqual(self.items("editor a"), [])
        self.assertEqual(len(self.items()), 1)          # for that one user alone
        self.audit("decision.edit", "decision", "D-001", f"user:{self.other}", {"title": "Use clay pots"},
                   {"title": "Use glazed pots"})
        [entry] = self.items("editor a")
        self.assertEqual((entry["what"], entry["title"], entry["change"]),
                         ("changed", "Use glazed pots", {"before": "Use clay pots", "after": "Use glazed pots"}))

    def test_nothing_from_before_the_first_sign_in(self):
        self.decision("D-001", self.a)
        self.added("D-001", ts=PAST)
        self.assertEqual(self.items(), [])
        # the audit log's sign-in counts, also when the session rows are younger or gone
        uid = self.users["viewer a, manager b"]
        self.audit("auth.session_login", "auth_session", 1, f"user:{uid}", after={"user_id": uid},
                   ts="1999-01-01T00:00:00.000Z")
        self.assertEqual(len(self.items()), 1)
        self.assertIsNone(read_views.first_login(self.conn, self.other))

    def test_a_question_answered_by_another_user(self):
        self.row("UPDATE projects SET manager_session='00000000-0000-0000-0000-000000000001' WHERE id=?", self.a)
        question = self.question(self.a)
        actions.perform(self.conn, "question.answer", {"task_id": question, "answer": "Terracotta"},
                        actor=f"user:{self.users['owner']}", via="dashboard")
        self.assertEqual([(e["what"], e["title"], e["answer"]) for e in self.items()],
                         [("answered", "Which?", "Terracotta")])
        self.assertEqual(self.items("owner"), [])

    def test_deciding_a_proposal_is_one_entry_and_owners_only(self):
        question = self.question(self.a, decision_id="D-001")
        self.decision("D-001", self.a)
        who = f"user:{self.other}"
        self.audit("decision.confirm", "decision", "D-001", who, after={"state": "active"})
        self.audit("question.decide", "task", question, who, after={"answer": "approve"})
        self.assertEqual([(e["what"], e["answer"]) for e in self.items("owner")], [("answered", "Approved")])
        self.assertEqual(self.items(), [])              # a viewer and manager never saw the question

    def test_the_writes_need_the_token_and_an_entry_the_reader_sees(self):
        self.decision("D-001", self.b)
        entry = self.added("D-001")
        self.assertEqual(self.post("viewer a, manager b", "postbox/put-away", {"id": entry}, token=False).status_code,
                         403)
        self.assertEqual(self.post("editor a", "postbox/put-away", {"id": entry}).status_code, 404)
        for _ in range(2):                              # a second press changes nothing
            self.assertEqual(self.post("viewer a, manager b", "postbox/put-away", {"id": entry}).status_code, 200)
        rows = self.conn.execute("SELECT actor FROM audit_log WHERE action='postbox.put_away'").fetchall()
        self.assertEqual([r[0] for r in rows], [f"user:{self.users['viewer a, manager b']}"])

    def notices(self, who):
        return [n["id"] for n in self.clients[who].get("/api/v1/home/notices").json()["items"]]

    def test_a_notice_is_put_away_per_user_viewers_too(self):
        notice = self.notice(self.a)
        elsewhere = self.notice(self.b)
        body = {"id": notice, "seen_at": None}
        self.assertEqual(self.post("editor a", "home/notices/put-away", {"id": elsewhere, "seen_at": None})
                         .status_code, 404)
        self.assertEqual(self.post("viewer a, manager b", "home/notices/put-away", body).status_code, 200)
        self.assertEqual(self.notices("viewer a, manager b"), [elsewhere])
        self.assertEqual(self.notices("editor a"), [notice])
        past = self.clients["viewer a, manager b"].get("/api/v1/past").json()["items"]
        self.assertIn(f"n{notice}", [p["id"] for p in past])
        self.assertIsNone(self.row_of("SELECT dismissed_at FROM notices WHERE id=?", notice))
        # the task-manager's removal stays for everyone (D-568)
        self.row("UPDATE notices SET dismissed_at=? WHERE id=?", store.now_iso(), notice)
        self.assertEqual(self.notices("editor a"), [])

    def row_of(self, sql, *values):
        return self.conn.execute(sql, values).fetchone()[0]

    def test_a_newer_reply_of_claude_or_another_user_brings_it_back(self):
        notice = self.notice(self.a)
        who = "editor a"
        mine = f"user:{self.users[who]}"
        self.post(who, "home/notices/put-away", {"id": notice, "seen_at": None})
        root = self.message(notice_id=notice, created_by=mine)
        self.row("UPDATE inbox_messages SET created_at=? WHERE id=?", FUTURE, root)
        self.assertEqual(self.notices(who), [])         # the reader's own message
        self.row("UPDATE inbox_messages SET answer='Done', answered_at=?, status='answered' WHERE id=?", FUTURE,
                 root)
        self.assertEqual(self.notices(who), [notice])   # the task-manager's reply
        self.row("UPDATE inbox_messages SET answer=NULL, answered_at=NULL, status='pending', created_by=? WHERE id=?",
                 f"user:{self.other}", root)
        self.assertEqual(self.notices(who), [notice])   # another user's
        [shown] = self.clients[who].get("/api/v1/home/notices").json()["items"]
        self.assertEqual(shown["replies"][0]["by"], "Sam")

    def test_the_actions_are_only_for_oneself(self):
        notice = self.notice(self.a)
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "notice.put_away", {"notice_id": notice}, actor="cli", via="cli")
        stranger = f"user:{self.other}"                 # no grant at all
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "notice.put_away", {"notice_id": notice}, actor=stranger, via="dashboard")
        for actor in ("task-manager:s", "agent:s", "machine:1"):
            for name, params in (("notice.put_away", {"notice_id": notice}), ("postbox.put_away", {"entry_id": 1})):
                with self.assertRaises(actions.Forbidden):
                    actions.perform(self.conn, name, params, actor=actor, via="mcp")
        self.assertEqual(home.split_notices(self.conn, self.readers()["nobody"], self.other), ([], []))


if __name__ == "__main__":
    unittest.main()
