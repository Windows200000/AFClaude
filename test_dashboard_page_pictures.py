"""pictures/{id} (dashboard/pages/pictures.py, docs/phase6c_plan.md §3.2, §3.6) with real users, grants and
sessions: who may see which item's picture, and how the bytes leave. "viewer on A, manager on B" among them."""
import shutil
import tempfile
import unittest
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_sessions import KEY, DbCase, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import actions
    import host
    import store
    from dashboard import routes, sessions
    from dashboard.app import create_app
    from dashboard.pages import pictures

PNG = b"\x89PNG\r\n\x1a\nnot-really-a-picture"


@unittest.skipIf(bool(SKIP), SKIP)
class Pictures(DbCase):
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
        self.users = {"owner": self.user(("owner", None, None)),
                      "viewer a, manager b": self.user(("project", self.a, "viewer"), ("project", self.b, "manager")),
                      "editor a": self.user(("project", self.a, "editor")),
                      "viewer own": self.user(("project", self.own, "viewer")),
                      "no grant": self.user()}
        app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.clients = {}
        for name, uid in self.users.items():
            raw = sessions.new_id()
            store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                                   factors=["password", "totp"], user_agent=None, authenticated_at=store.now_iso())
            self.clients[name] = TestClient(app, base_url=PUBLIC, raise_server_exceptions=False)
            self.clients[name].cookies.set(sessions.COOKIE, raw)
        self.clients["nobody"] = TestClient(app, base_url=PUBLIC, raise_server_exceptions=False)
        self.conn.commit()

    def user(self, *grants):
        uid = store.add_user(self.conn, "person", "u", "test")["id"]
        for scope, project, level in grants:
            store.add_grant(self.conn, uid, scope, project, level, "manual", "test")
        return uid

    def row(self, sql, *values):
        cur = self.conn.execute(sql, values)
        self.conn.commit()
        return cur.lastrowid

    def question(self, project, decision=None):
        ts = store.now_iso()
        return self.row("INSERT INTO tasks(title, description, project_id, status, kind, stage_seq, created_at, "
                        "updated_at, priority, decision_id) VALUES ('q', 'q', ?, 'blocked', 'question', 1, ?, ?, "
                        "'high', ?)", project, ts, ts, decision)

    def notice(self, project):
        return self.row("INSERT INTO notices(created_at, created_by, project_id, title, text) "
                        "VALUES (?, 'test', ?, 't', 't')", store.now_iso(), project)

    def message(self, parent=None, notice=None, question=None):
        return self.row("INSERT INTO inbox_messages(created_at, created_by, session_id, text, parent_id, notice_id, question_id) "
                        "VALUES (?, 'cli', 's', 'm', ?, ?, ?)", store.now_iso(), parent, notice, question)

    def picture(self, **owner):
        made = store.add_pictures(self.conn, [{"mime": "image/png", "data": PNG, "sha256": "0" * 64,
                                               "caption": None}], "test", **owner)
        self.conn.commit()
        return made[0]["id"]

    def seen_by(self, picture_id):
        seen = set()
        for name, client in self.clients.items():
            status = client.get(f"/api/v1/pictures/{picture_id}").status_code
            self.assertIn(status, (401,) if name == "nobody" else (403,) if name == "no grant" else (200, 404), name)
            if status == 200:
                seen.add(name)
        return seen

    def test_who_may_see_the_picture_of_which_item(self):
        owner, both, editor, own = "owner", "viewer a, manager b", "editor a", "viewer own"
        notice_b = self.notice(self.b)
        question_a = self.question(self.a)
        thread = self.message()
        cases = [
            ("question of alpha", {"task_id": question_a}, {owner, both, editor}),
            ("question of beta", {"task_id": self.question(self.b)}, {owner, both}),
            ("question of no project", {"task_id": self.question(None)}, {owner}),
            ("proposal to confirm", {"task_id": self.question(self.a, "D-001")}, {owner}),
            ("notice of beta", {"notice_id": notice_b}, {owner, both}),
            ("notice about no project", {"notice_id": self.notice(None)}, {owner}),
            ("message", {"inbox_id": thread, "reply": 0}, {owner, own}),
            ("follow-up in a notice's thread", {"inbox_id": self.message(parent=self.message(notice=notice_b)),
                                                "reply": 0}, {owner, both}),
            ("answer to a question", {"inbox_id": self.message(question=question_a)}, {owner, both, editor}),
        ]
        for name, item, want in cases:
            with self.subTest(name):
                self.assertEqual(self.seen_by(self.picture(**item)), want)

    def test_the_endpoint_and_its_role(self):
        self.assertEqual([(e.name, e.method, e.access, e.role) for e in pictures.ENDPOINTS],
                         [("picture", "GET", "session", "viewer")])

    def test_the_bytes_and_their_headers(self):
        picture = self.picture(notice_id=self.notice(self.a))
        r = self.clients["editor a"].get(f"/api/v1/pictures/{picture}")
        self.assertEqual((r.status_code, r.content), (200, PNG))
        self.assertEqual(r.headers["content-type"], "image/png")
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(r.headers["cache-control"], "private, max-age=3600")
        self.assertEqual(r.headers["vary"], "Cookie")
        # nothing else may be kept, a refusal included
        for r in (self.clients["editor a"].get("/api/v1/pictures/999"), self.clients["editor a"].get("/api/v1/me")):
            self.assertEqual(r.headers["cache-control"], "no-store")

    def test_none_and_gone(self):
        self.assertEqual(self.clients["owner"].get("/api/v1/pictures/999").status_code, 404)
        self.assertEqual(self.clients["owner"].get(f"/api/v1/pictures/{2**70}").status_code, 422)
        self.assertEqual(self.clients["owner"].get("/api/v1/pictures/x").status_code, 422)
        # the item's row is gone: nobody can be checked against it
        self.assertEqual(self.clients["owner"].get(f"/api/v1/pictures/{self.picture(notice_id=999)}").status_code, 404)

    def test_a_stored_type_the_endpoint_does_not_send_is_a_bug(self):
        picture = self.picture(notice_id=self.notice(self.a))
        self.row("UPDATE pictures SET mime='text/html' WHERE id=?", picture)
        with self.assertLogs("afclaude.web", "ERROR"):
            self.assertEqual(self.clients["owner"].get(f"/api/v1/pictures/{picture}").status_code, 500)

    def test_the_schema_names_the_types_and_the_client_has_no_call(self):
        from dashboard import codegen
        doc = codegen.openapi(routes.ENDPOINTS)
        content = doc["paths"]["/api/v1/pictures/{id}"]["get"]["responses"]["200"]["content"]
        self.assertEqual(sorted(content), ["image/jpeg", "image/png", "image/webp"])
        ts = codegen.typescript(doc, routes.ENDPOINTS)
        self.assertIn('picture: { path: "/api/v1/pictures/{id}" },', ts)
        self.assertNotIn("readonly picture:", ts)

    def test_bytes_are_answered_by_a_session_get_only(self):
        with self.assertRaisesRegex(ValueError, "bytes are answered"):
            routes.Endpoint("x", "GET", "/api/v1/x", "public", None, pictures.PictureReply, pictures.picture, "x")


if __name__ == "__main__":
    unittest.main()
