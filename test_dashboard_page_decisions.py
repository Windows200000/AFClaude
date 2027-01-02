"""GET /api/v1/decisions and /api/v1/decisions/{id} (dashboard/pages/decisions.py, docs/phase6c_plan.md §4.3) with real
users, grants and sessions: who sees which entry, the search, paging, an empty store and a failed read, and the
parsing of a stored entry. Every text here is made up."""
import sqlite3
import unittest
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import store
    from dashboard import routes, sessions
    from dashboard.app import create_app
    from dashboard.pages import decisions


@unittest.skipIf(bool(SKIP), SKIP)
class Decisions(Data):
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

    def entry(self, number, title, project=None, **more):
        did = f"D-{number:03d}"
        e = {"id": did, "title": title, "project_id": project, "state": "active", "author": "owner",
             "date": f"2027-01-{number % 28 + 1:02d} 10:00", "words": f"words of {title}", "type": "owner",
             "status": "active"}
        e.update(more)
        e.setdefault("body", f"### {did} {title}\n- **Type:** owner\n- **Owner's words:** \"{e['words']}\"")
        store.add_decision_entry(self.conn, e, "test")
        self.conn.commit()
        return did

    def get(self, name, path="/api/v1/decisions", **params):
        return self.clients[name].get(path, params=params)

    def one(self, name, did):
        return self.get(name, f"/api/v1/decisions/{did}")

    def ids(self, name, **params):
        r = self.get(name, **params)
        self.assertEqual(r.status_code, 200, r.text)
        return [item["id"] for item in r.json()["items"]]

    def four(self):
        """One per project, one for all, and a proposal of alpha's."""
        self.entry(1, "for everyone")
        self.entry(2, "of alpha", self.a, words="only alpha reads kumquat; see D-003 and D-001")
        self.entry(3, "of beta", self.b, words="about kumquat, and D-002")
        self.entry(4, "proposed in alpha", self.a, state="proposed", author="task-manager", type="task-manager")

    def test_the_endpoints_and_their_role(self):
        self.assertEqual([(e.name, e.method, e.access, e.role) for e in decisions.ENDPOINTS if e.method == "GET"],
                         [("decisions", "GET", "session", "viewer"), ("decision", "GET", "session", "viewer")])
        self.four()
        for path in ("/api/v1/decisions", "/api/v1/decisions/D-001"):
            self.assertEqual((self.get("nobody", path).status_code, self.get("no grant", path).status_code),
                             (401, 403), path)

    def test_an_empty_store(self):
        body = self.get("owner").json()
        self.assertEqual((body["items"], body["total"], body["next_before"]), ([], 0, None))
        self.assertEqual([p["name"] for p in body["projects"]], ["AFClaude", "alpha", "beta"])
        self.assertEqual(self.one("owner", "D-001").status_code, 404)

    def test_each_role_sees_its_own_entries(self):
        self.four()
        self.assertEqual(sorted(self.ids("owner")), ["D-001", "D-002", "D-003", "D-004"])
        self.assertEqual(sorted(self.ids("viewer a, manager b")), ["D-001", "D-002", "D-003"])
        self.assertEqual(sorted(self.ids("editor a")), ["D-001", "D-002"])
        body = self.get("editor a").json()
        self.assertEqual((body["total"], [p["name"] for p in body["projects"]]), (2, ["alpha"]))
        for did, codes in (("D-003", (200, 200, 404)), ("D-004", (200, 404, 404)), ("D-099", (404, 404, 404))):
            self.assertEqual(tuple(self.one(n, did).status_code for n in ("owner", "viewer a, manager b", "editor a")),
                             codes, did)
        self.assertEqual(self.get("editor a", project=self.b).status_code, 404)
        self.assertEqual(self.ids("editor a", project=0), ["D-001"])
        self.assertEqual(self.ids("editor a", project=self.a), ["D-002"])

    def test_hidden_entries_are_in_no_link_and_no_search(self):
        self.four()
        store.set_decision_link(self.conn, "D-003", "D-002", "refines", True, "test")
        self.conn.commit()
        seen = lambda name: [(line["kind"], line["out"], line["id"]) for line in self.one(name, "D-002").json()["lines"]]
        self.assertEqual(seen("viewer a, manager b"), [("refines", False, "D-003"), ("names", True, "D-001")])
        self.assertEqual(seen("editor a"), [("names", True, "D-001")])
        self.assertEqual(sorted(self.ids("viewer a, manager b", q="kumquat")), ["D-002", "D-003"])
        self.assertEqual(self.ids("editor a", q="kumquat"), ["D-002"])
        self.assertEqual(self.get("editor a", q="of beta").json()["total"], 0)

    def test_a_number_that_is_gone_says_so(self):
        self.entry(1, "first", words="instead of D-077")
        line = self.one("owner", "D-001").json()["lines"][0]
        self.assertEqual((line["id"], line["title"], line["text"]), ("D-077", None, None))

    def test_search_finds_every_word_and_says_where(self):
        self.entry(1, "Blue door", words="paint it " + "x " * 60 + "before spring " + "y " * 60)
        self.entry(2, "Red door")
        item = self.get("owner", q="DOOR spring").json()["items"]
        self.assertEqual([i["id"] for i in item], ["D-001"])
        self.assertEqual([h["label"] for h in item[0]["hits"]], ["Words"])
        self.assertTrue(item[0]["hits"][0]["text"].startswith("... ") and "spring" in item[0]["hits"][0]["text"])
        # nothing typed is a pattern or a query language
        for q in ("%", "_", 'door"', "door*", "door AND blue", "NEAR(", "\\"):
            self.assertEqual(self.get("owner", q=q).json()["total"], 0, q)
        self.assertEqual(self.get("owner", q="x" * 201).status_code, 422)
        self.assertEqual(self.get("owner", limit=0).status_code, 422)
        self.assertEqual(self.get("owner", nonsense=1).status_code, 422)

    def test_paging_newest_first(self):
        for n in range(1, 8):
            self.entry(n, f"entry {n}")
        first = self.get("owner", limit=3).json()
        self.assertEqual(([i["id"] for i in first["items"]], first["total"], first["next_before"]),
                         (["D-007", "D-006", "D-005"], 7, "D-005"))
        self.assertEqual(self.ids("owner", limit=10, before="D-005"), ["D-004", "D-003", "D-002", "D-001"])
        self.assertIsNone(self.get("owner", before="D-005").json()["next_before"])
        self.assertEqual(self.get("owner", before="D-999").status_code, 422)

    def test_a_page_ends_before_the_response_cap(self):
        for n in range(1, 300):
            self.entry(n, "t" * 900)
        r = self.get("owner")
        self.assertEqual(r.status_code, 200)
        self.assertLess(len(r.content), routes.RESPONSE_MAX)
        self.assertLess(len(r.json()["items"]), 299)
        self.assertIsNotNone(r.json()["next_before"])

    def test_the_entry_in_full(self):
        words = 'two lines,\n  - "kept" exactly  as said'
        body = ("### D-009 Title\n- **Type:** owner\n- **Date:** 2027-01-02 10:00\n- **Owner's words:** "
                f"\"{words}\"\n- **Source:** chat 01234567-0123-0123-0123-0123456789ab 02.01. 10:00 · "
                "**Scope:** the shed\n- **Addendum (owner, 03.01.):** \"and the roof\"\n"
                "- **Interpretation (task-manager, not binding):** none.")
        self.entry(1, "old one")
        self.entry(9, "Title", self.a, words=words, body=body, date="2027-01-02 10:00",
                   source="chat 01234567-0123-0123-0123-0123456789ab 02.01. 10:00", scope="the shed",
                   interpretation="none.", supersedes="D-001 (the colour), D-050", keywords=["shed"],
                   topics=["garden"])
        store.add_audit(self.conn, "task-manager:x", "cli", "decision.edit", "decision", "D-009",
                        {"summary": "as it read"}, {})
        self.conn.commit()
        got = self.one("owner", "D-009").json()
        self.assertEqual(got["words"], words)
        self.assertEqual(got["also"], [{"label": "Added later (03.01.)", "words": '"and the roof"'}])
        self.assertEqual((got["at"], got["source"], got["reading"], got["status"], got["supersedes"]),
                         ("2027-01-02T09:00:00Z", "A chat, 02.01. 10:00", None, None, None))
        self.assertEqual((got["by"], got["you"], got["before"], got["changed"]["by"], got["scope"]),
                         ("Robin", True, "as it read", "AFClaude", "the shed"))
        self.assertEqual([(line["kind"], line["part"], line["id"], line["title"]) for line in got["lines"]],
                         [("replaces", "the colour", "D-001", "old one"), ("replaces", None, "D-050", None)])
        replaced = {i["id"]: i["replaced"] for i in self.get("owner").json()["items"]}
        self.assertEqual(replaced, {"D-001": "part", "D-009": None})

    def test_replaced_list(self):
        for text, want in ((None, ([], None)), ("none.", ([], None)), ("D-2 (a (b) c), D-015",
                           ([("D-002", "a (b) c"), ("D-015", None)], None)),
                           ("none (extends D-030)", ([], "none (extends D-030)")),
                           ("D-011 and the plan", ([("D-011", None)], "D-011 and the plan"))):
            self.assertEqual(decisions.replaced_list(text), want, text)

    def test_stray_lines_are_kept(self):
        row = {"body": "### M-001 T\n**Type:** manager decision · **Summary:** s\n**Why:** because\n(an aside)",
               "summary": "s"}
        self.assertEqual([(a.label, a.words) for a in decisions.extras(row)],
                         [("Why", "because"), ("Note", "(an aside)")])

    def test_a_failed_read_is_unavailable(self):
        self.four()
        with mock.patch.object(store, "list_decision_entries", side_effect=sqlite3.OperationalError("database is locked")):
            for path in ("/api/v1/decisions", "/api/v1/decisions/D-001"):
                r = self.get("owner", path)
                self.assertEqual(r.status_code, 503, path)
                self.assertNotIn("database is locked", r.text)


if __name__ == "__main__":
    unittest.main()
