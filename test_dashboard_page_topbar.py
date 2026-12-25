"""GET /api/v1/topbar (dashboard/pages/topbar.py, docs/phase6c_plan.md §3.6) with real users, grants and sessions:
who gets which values, empty data and a failed and a missing snapshot section."""
import unittest

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import store
    from dashboard import sessions
    from dashboard.app import create_app
    from dashboard.pages import topbar


@unittest.skipIf(bool(SKIP), SKIP)
class TopBar(Data):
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

    def get(self, name):
        return self.clients[name].get("/api/v1/topbar")

    def test_the_endpoint_and_its_role(self):
        self.assertEqual([(e.name, e.method, e.access, e.role) for e in topbar.ENDPOINTS],
                         [("topbar", "GET", "session", "viewer")])
        self.assertEqual((self.get("nobody").status_code, self.get("no grant").status_code), (401, 403))

    def test_each_role_gets_its_own_values(self):
        self.heartbeat()
        self.snapshot("next_run", {"kind": "now"})
        self.question(self.a)
        self.question(self.b)
        self.question(None)
        store.put_backup_problem(self.conn, source="daily", kind="backup", cause="other", subject="s", detail="d",
                                 at="2026-01-01T00:00:00.000Z")
        self.conn.commit()
        for name, waiting, pause, backup in (("owner", 3, True, "2026-01-01T00:00:00.000Z"),
                                             ("viewer a, manager b", 1, False, None), ("editor a", 1, False, None)):
            body = self.get(name).json()
            self.assertEqual((body["for_you"], body["can_pause"], body["backup_failing_since"]),
                             (waiting, pause, backup), name)
            self.assertEqual((body["runner"], body["why"], body["paused"]), ("working", None, False), name)

    def test_empty_data(self):
        body = self.get("owner").json()
        self.assertEqual(body, {"paused": False, "runner": "problem", "why": "runner_silent", "for_you": 0,
                                "can_pause": True, "login_expired_since": None, "backup_failing_since": None,
                                "state_at": None})

    def test_a_missing_and_a_failed_snapshot_section(self):
        self.heartbeat()
        self.assertEqual(self.get("editor a").json()["why"], "state_unread")
        self.snapshot("next_run", error="ValueError: boom")
        r = self.get("editor a")
        self.assertEqual((r.status_code, r.json()["why"]), (200, "state_unread"))
        self.assertNotIn("boom", r.text)


if __name__ == "__main__":
    unittest.main()
