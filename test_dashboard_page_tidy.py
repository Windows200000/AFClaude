"""The tidy-up part of the Decisions page (dashboard/pages/tidy.py: GET /api/v1/tidy and the yes, no and undo of
one suggestion) with real users, grants and sessions: who reads and who decides, what the code approved by itself,
out of date suggestions, two presses, retries and a broken database. Every text here is made up."""
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import actions
    import store
    from dashboard import sessions
    from dashboard.app import create_app

OLD = "The export button is blue"
NEW = "The export button is red"


@unittest.skipIf(bool(SKIP), SKIP)
class Tidy(Data):
    def setUp(self):
        super().setUp()
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.clients = {name: self.client(*grants) for name, grants in {
            "owner": [("owner", None, None)],
            "viewer a, manager b": [("project", self.a, "viewer"), ("project", self.b, "manager")],
            "editor a": [("project", self.a, "editor")],
            "no grant": []}.items()}
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        self.keys = 0
        self.entries = 0

    def client(self, *grants):
        uid = store.add_user(self.conn, "person", "Robin", "test")["id"]
        for scope, project, level in grants:
            store.add_grant(self.conn, uid, scope, project, level, "manual", "test")
        raw = sessions.new_id()
        store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                               factors=["password", "totp"], user_agent=None, authenticated_at=store.now_iso())
        self.conn.commit()
        client = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        client.cookies.set(sessions.COOKIE, raw)
        return client

    def do(self, name, *, actor="cli", via="cli", **params):
        out = actions.perform(self.conn, name, params, actor=actor, via=via)
        self.conn.commit()
        return out

    def add(self, title, words=OLD, project="none", *, source=None, date="2026-01-01"):
        """An owner's entry straight into the store (recording one is test_decision_compaction's business)."""
        self.entries += 1
        did = f"D-{self.entries:03d}"
        store.add_decision_entry(self.conn, {
            "id": did, "title": title, "project_id": {"none": None, "alpha": self.a, "beta": self.b}[project],
            "state": "active", "author": "owner", "date": f"{date} 10:00", "words": words, "source": source,
            "type": "owner", "status": "active", "topics": ["buttons"], "keywords": [title.split()[0].lower()],
            "body": f"### {did} {title}\n- **Source:** {source}\n- **Owner's words:** \"{words}\""}, "test")
        self.conn.commit()
        return did

    def suggest(self, project="none", title="Export", more=False):
        """A `remove` over two entries of `project`: the older one goes. -> (number, older, newer)."""
        old = self.add(f"{title} button colour", f"{title}: {OLD}", project)
        new = self.add(f"{title} button red", f"{title}: {NEW}", project, date="2026-02-01")
        n, = self.do("decision.compact_add", proposals_list=[
            {"kind": "remove", "ids": [old], "by": new, "reason": "The newer one says what holds."}])["added"]
        return n, old, new

    def get(self, name, **params):
        return self.clients[name].get("/api/v1/tidy", params=params)

    def seen(self, name):
        r = self.get(name)
        self.assertEqual(r.status_code, 200, r.text)
        return [(i["id"], i["status"]) for i in r.json()["items"]]

    def press(self, who, n, press="approve", project=0, key=None):
        client = self.clients[who]
        self.keys += 1
        headers = {"Origin": PUBLIC, "Content-Type": "application/json",
                   "Idempotency-Key": key or f"00000000-0000-4000-8000-{self.keys:012d}"}
        if client.cookies.get(sessions.COOKIE):
            headers["X-CSRF-Token"] = sessions.csrf_token(client.cookies.get(sessions.COOKIE))
        return client.post(f"/api/v1/projects/{project}/tidy/{n}", json={"press": press}, headers=headers)

    def status(self, n):
        return next(p["status"] for p in store.decision_proposals(self.conn) if p["id"] == n)

    def test_who_reads_what(self):
        everyone, _, _ = self.suggest(title="Print")
        alpha, _, _ = self.suggest("alpha", "Export")
        beta, _, _ = self.suggest("beta", "Import")
        self.assertEqual([i for i, _ in self.seen("owner")], [everyone, alpha, beta])
        self.assertEqual([i for i, _ in self.seen("viewer a, manager b")], [everyone, alpha, beta])
        self.assertEqual([i for i, _ in self.seen("editor a")], [everyone, alpha])
        body = self.get("editor a").json()
        self.assertEqual([(s["project"], s["total"], s["done"]) for s in body["sections"]],
                         [(None, 1, 0), (self.a, 1, 0)])
        self.assertNotIn("Import", self.get("editor a").text)
        item = body["items"][1]
        self.assertEqual((item["project"], item["kind"], item["by_code"], item["decided_at"]),
                         (self.a, "remove", False, None))
        self.assertEqual((self.get("nobody").status_code, self.get("no grant").status_code), (401, 403))

    def test_the_project_role_decides(self):
        alpha, old, _ = self.suggest("alpha")
        self.assertEqual(self.press("viewer a, manager b", alpha, project=self.a).status_code, 403)
        self.assertEqual(self.press("nobody", alpha, project=self.a).status_code, 401)
        self.assertEqual(self.press("no grant", alpha, project=self.a).status_code, 403)
        self.assertEqual(self.press("editor a", alpha, project=self.b).status_code, 404)     # not its address
        self.assertEqual(self.status(alpha), "open")
        r = self.press("editor a", alpha, project=self.a)
        self.assertEqual((r.status_code, r.json()), (200, {"id": alpha}))
        self.assertIsNone(store.get_decision_entry(self.conn, old))
        beta, _, _ = self.suggest("beta", "Import")
        self.assertEqual(self.press("editor a", beta, project=self.b).status_code, 404)      # another's: not told
        self.assertEqual(self.press("viewer a, manager b", beta, "reject", project=self.b).status_code, 200)
        self.assertEqual(self.status(beta), "rejected")
        gamma, _, _ = self.suggest("beta", "Share")
        self.assertEqual(self.press("owner", gamma, project=self.b).status_code, 200)

    def test_for_all_projects_only_an_owner(self):
        n, old, _ = self.suggest()
        for who in ("editor a", "viewer a, manager b"):
            for press in ("approve", "reject", "undo"):
                self.assertEqual(self.press(who, n, press).status_code, 403, (who, press))
        self.assertEqual(self.status(n), "open")
        self.assertEqual(self.press("owner", n).status_code, 200)
        self.assertIsNone(store.get_decision_entry(self.conn, old))
        self.assertEqual(self.press("owner", n, "undo").status_code, 200)
        self.assertEqual((self.status(n), store.get_decision_entry(self.conn, old) is None), ("open", False))

    def test_out_of_date_and_two_people(self):
        n, old, _ = self.suggest("alpha")
        store.update_decision_entry(self.conn, old, {"words": "The export button is green"}, "test")
        self.conn.commit()
        item, = self.get("owner").json()["items"]
        self.assertEqual((item["status"], item["stale_why"]), ("stale", f"{old} has changed since this was proposed"))
        r = self.press("editor a", n, project=self.a)
        self.assertEqual(r.status_code, 409)
        self.assertIn(f"{old} has changed since", r.json()["error"]["message"])
        self.assertEqual(self.press("editor a", n, "reject", project=self.a).status_code, 200)
        r = self.press("owner", n, project=self.a)                  # the second person, a moment later
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "conflict"))
        self.assertEqual(self.press("owner", n, "reject", project=self.a).status_code, 409)
        self.assertEqual(self.press("owner", n, "undo", project=self.a).status_code, 409)
        self.assertEqual(self.press("owner", 999, project=self.a).status_code, 404)

    def test_a_retry_applies_once(self):
        n, _, _ = self.suggest("alpha")
        for _ in range(2):
            self.assertEqual(self.press("editor a", n, project=self.a, key="00000000-0000-4000-9000-000000000001").status_code, 200)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = "
                                           "'decision.compact_approve'").fetchone()[0], 1)

    def recategorise(self, did, word):
        """A suggestion that drops no words: the code approves it as it is added (D-728). -> its number."""
        n, = self.do("decision.compact_add", proposals_list=[
            {"kind": "categories", "ids": [did], "reason": "Better found.", "after": {"keywords": [word]}}])["added"]
        self.assertEqual(self.status(n), "approved")
        # Data's clock stands still; "approved in the last week" is counted from the real one
        self.conn.execute("UPDATE decision_proposals SET decided_at = ? WHERE id = ?",
                          (datetime.now(timezone.utc).isoformat(), n))
        self.conn.commit()
        return n

    def test_undo_after_a_later_change(self):
        did = self.add("Merge target", "Keep the merged one", "alpha")
        first = self.recategorise(did, "found")
        store.set_decision_keywords(self.conn, did, ["later"], [], "test")
        self.conn.commit()
        r = self.press("editor a", first, "undo", project=self.a)
        self.assertEqual(r.status_code, 409)
        self.assertIn("changed after the approval", r.json()["error"]["message"])
        second = self.recategorise(did, "again")
        store.set_decision_project(self.conn, did, self.b, "test")
        self.conn.commit()
        r = self.press("owner", second, "undo", project=self.a)
        self.assertEqual(r.status_code, 409)
        self.assertIn("was moved", r.json()["error"]["message"])
        self.assertEqual(self.status(second), "approved")

    def test_what_the_code_approved_is_not_the_persons_yes(self):
        did = self.add("Share button", "The share button is yellow", "alpha")
        n = self.recategorise(did, "yellow")
        item, = self.get("editor a").json()["items"]
        self.assertEqual((item["status"], item["by_code"], item["id"]), ("approved", True, n))
        section, = self.get("editor a").json()["sections"]
        self.assertEqual((section["done"], section["total"]), (0, 0))
        self.assertEqual(self.press("viewer a, manager b", n, "undo", project=self.a).status_code, 403)
        self.assertEqual(self.press("editor a", n, "undo", project=self.a).status_code, 200)
        self.assertEqual(self.status(n), "rejected")        # taken back: the code never does it again

    def test_text_goes_out_as_text_and_without_the_chat(self):
        chat = "chat 00000000-0000-0000-0000-000000000000"
        old = self.add("Markup button", "<img src=x onerror=alert(1)>", "alpha", source=chat)
        new = self.add("Markup button new", "Plain now", "alpha", date="2026-02-01")
        self.do("decision.compact_add", proposals_list=[
            {"kind": "remove", "ids": [old], "by": new, "reason": "Replaced."}])
        text = self.get("editor a").text
        self.assertIn("<img src=x onerror=alert(1)>", text)
        self.assertNotIn("00000000-0000", text)

    def test_pages(self):
        with mock.patch("dashboard.pages.tidy.PAGE_BYTES", 10):
            a, _, _ = self.suggest("alpha")
            b, _, _ = self.suggest("alpha", "Print")
            first = self.get("owner").json()
            second = self.get("owner", after=first["next_after"]).json()
        self.assertEqual([i["id"] for i in first["items"] + second["items"]], [a, b])
        self.assertIsNone(second["next_after"])

    def test_a_broken_database(self):
        n, _, _ = self.suggest("alpha")
        with mock.patch("store.decision_proposals", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.assertEqual(self.get("owner").status_code, 503)
            self.assertEqual(self.press("owner", n, project=self.a).status_code, 503)


if __name__ == "__main__":
    unittest.main()
