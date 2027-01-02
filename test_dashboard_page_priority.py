"""The priority endpoint (dashboard/pages/priority.py, docs/phase6c_plan.md §3.6, §4.5) with real users, grants and
sessions: who gets which project, the order, empty data, a failed read and the size."""
import sqlite3
import unittest
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import store
    from dashboard import read_views, routes, sessions
    from dashboard.app import create_app
    from dashboard.pages import priority


class Api(Data):
    """Data with a signed-in client per reader of §3.6, and one without any grant or session."""

    def setUp(self):
        super().setUp()
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.users = {}
        self.clients = {name: self.client(name, *grants) for name, grants in {
            "owner": [("owner", None, None)],
            "viewer a, manager b": [("project", self.a, "viewer"), ("project", self.b, "manager")],
            "editor a": [("project", self.a, "editor")],
            "no grant": []}.items()}
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)

    def client(self, name, *grants):
        uid = self.users[name] = store.add_user(self.conn, "person", "u", "test")["id"]
        for scope, project, level in grants:
            store.add_grant(self.conn, uid, scope, project, level, "manual", "test")
        raw = sessions.new_id()
        store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                               factors=["password", "totp"], user_agent=None, authenticated_at=store.now_iso())
        self.conn.commit()
        client = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        client.cookies.set(sessions.COOKIE, raw)
        return client

    def api(self, who, path):
        return self.clients[who].get("/api/v1/" + path)


@unittest.skipIf(bool(SKIP), SKIP)
class Priority(Api):
    def pieces(self, who):
        return self.api(who, "priority").json()["pieces"]

    def test_the_endpoint_and_who_may_ask(self):
        self.assertEqual([(e.name, e.access, e.role) for e in priority.ENDPOINTS], [("priority", "session", "viewer")])
        self.assertEqual((self.api("nobody", "priority").status_code, self.api("no grant", "priority").status_code),
                         (401, 403))

    def test_the_order_as_it_is_taken_with_other_projects_left_out(self):
        self.task("Dashboard 6a: frame", self.a, "done", seq=1)
        self.task("Dashboard 6b: pages", self.a, "in_progress", seq=2)
        secret = self.task("hidden work", self.own, seq=1)
        late = self.task("later", self.a, seq=3, priority="low")
        middle = self.task("between", self.b, seq=1, priority="medium")
        self.task("no project", None)
        self.question(self.a)
        found = self.api("viewer a, manager b", "priority").json()
        self.assertEqual([(p["project"], p["phase_name"], p["task"]) for p in found["pieces"]],
                         [(self.a, "Dashboard 6", "pages"), (self.b, "between", None), (self.a, "later", None)])
        self.assertEqual([p["id"] for p in found["pieces"]][1:], [f"{self.b}/{middle}", f"{self.a}/{late}"])
        self.assertEqual([p["name"] for p in found["projects"]], ["alpha", "beta"])
        self.assertNotIn("AFClaude", str(found))
        self.assertNotIn("hidden", str(found))
        everything = self.pieces("owner")
        self.assertIn(f"{self.own}/{secret}", [p["id"] for p in everything])
        self.assertNotIn("no project", str(everything))

    def test_a_project_with_nothing_open_stands_at_the_bottom(self):
        self.task("open", self.b)
        self.assertEqual([(p["project"], p["phase_id"] is None) for p in self.pieces("owner")],
                         [(self.b, False), (self.own, True), (self.a, True)])
        self.assertEqual([p["id"] for p in self.pieces("editor a")], [f"{self.a}/all"])

    def test_nothing_at_all(self):
        with mock.patch.object(store, "list_projects", return_value=[]):
            self.assertEqual(self.api("owner", "priority").json(), {"projects": [], "pieces": [], "can_create": True})

    def test_a_failed_read_is_unavailable(self):
        with mock.patch.object(read_views, "order", side_effect=sqlite3.OperationalError("disk I/O error")):
            reply = self.api("owner", "priority")
        self.assertEqual((reply.status_code, reply.json()["error"]["code"]), (503, "unavailable"))

    def test_the_size_of_a_long_list(self):
        for i in range(600):
            self.task(f"a stage with a title of ordinary length, number {i}", self.a, seq=i)
        size = len(self.api("owner", "priority").content)
        print("priority, 600 stages:", size, "bytes")
        self.assertLess(size, routes.RESPONSE_MAX)


if __name__ == "__main__":
    unittest.main()
