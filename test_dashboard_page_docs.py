"""The documents endpoint (dashboard/pages/docs.py, docs/phase6c_plan.md §4.4, §5 S7b) and the renderer's data
form (dashboard/markdown.py tree(), pages()): who opens what, links between documents, long documents in pages."""
import json
import unittest
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import store
    from dashboard import markdown, routes, sessions
    from dashboard.app import create_app
    from dashboard.pages import docs


def text_of(nodes):
    return "".join(n if isinstance(n, str) else text_of(n["children"]) for n in nodes)


def links_of(nodes):
    found = []
    for n in nodes:
        if not isinstance(n, str):
            found += ([n["href"]] if n["tag"] == "a" else []) + links_of(n["children"])
    return found


@unittest.skipIf(bool(SKIP), SKIP)
class Renderer(unittest.TestCase):
    def tree(self, text, link=lambda href: None):
        return [n if isinstance(n, str) else n.model_dump(mode="json") for n in markdown.tree(text, link)]

    def test_raw_html_stays_text_and_unsafe_links_are_their_words(self):
        got = self.tree("<script>x</script> <img src=x onerror=y>\n\n[a](javascript:alert(1)) ![i](https://x.test/i.png) "
                        "[w](https://example.org) <https://example.org/b> [s](/etc/passwd 'T') [h](#part)")
        self.assertIn("<script>x</script>", text_of(got))
        self.assertEqual(links_of(got), ["https://x.test/i.png", "https://example.org", "https://example.org/b"])          # images are off: a link
        self.assertNotIn("passwd", json.dumps(got))

    def test_the_elements_keep_their_shape(self):
        got = self.tree("# T\n\n3. a **b**\n4. c\n\n| h |\n|---|\n| 1 |\n\n```\nx\n\ny\n```\n")
        self.assertEqual([n["tag"] for n in got], ["h1", "ol", "table", "pre"])
        self.assertEqual((got[1]["start"], [c["tag"] for c in got[1]["children"]]), (3, ["li", "li"]))
        self.assertEqual(text_of([got[3]]), "x\n\ny\n")

    def test_pages_hold_everything_and_stay_within_the_budget(self):
        text = "".join(f"{i}. item {i} {'y' * 40}\n" for i in range(1, 301)) + "\n```\n" + "z" * 20000 + "\n```\n"
        whole = markdown.tree(text, lambda href: None)
        pages = markdown.pages(whole, 4000)
        self.assertGreater(len(pages), 5)
        dumped = [[n if isinstance(n, str) else n.model_dump(mode="json") for n in page] for page in pages]
        self.assertTrue(all(len(json.dumps(page)) <= 4400 for page in dumped))
        self.assertEqual(text_of([n for page in dumped for n in page]),
                         text_of([n.model_dump(mode="json") for n in whole]))
        lists = [n for page in dumped for n in page if n["tag"] == "ol"]
        self.assertEqual(sum(len(n["children"]) for n in lists), 300)
        self.assertEqual(lists[1]["start"], 1 + len(lists[0]["children"]))
        self.assertEqual(markdown.pages([], 100), [[]])


@unittest.skipIf(bool(SKIP), SKIP)
class Endpoint(Data):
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

    def doc(self, project, name, text):
        found = store.ensure_doc(self.conn, project, name, "test")
        store.add_doc_entry(self.conn, found["id"], "replace", text, "test", "cli")
        self.conn.commit()
        return f"d{found['id']}"

    def file(self, project, path, body, left_out=None):
        return f"f{self.row('INSERT INTO project_files(project_id, path, left_out, size, mtime_ns, sha256, body) VALUES (?, ?, ?, 1, 1800000000000000000, ?, ?)', project, path, left_out, str(hash(body)), body)}"

    def get(self, who, project, name, query=""):
        return self.clients[who].get(f"/api/v1/projects/{project}/docs/{name}{query}")

    def test_the_endpoint_and_its_role(self):
        self.assertEqual([(e.name, e.access, e.role, e.project) for e in docs.ENDPOINTS],
                         [("project_doc", "session", "viewer", "project")])

    def test_who_opens_what_and_unknown_answers_like_forbidden(self):
        names = {p: (self.doc(p, "goals", f"# goals {p}"), self.file(p, "README.md", f"read {p}"))
                 for p in (self.own, self.a, self.b)}
        for who, allowed in {"owner": {self.own, self.a, self.b}, "viewer a, manager b": {self.a, self.b},
                             "editor a": {self.a}}.items():
            for project, found in names.items():
                for name in found:
                    r = self.get(who, project, name)
                    self.assertEqual(r.status_code, 200 if project in allowed else 404, (who, project, name))
        forbidden = self.get("editor a", self.b, names[self.b][0])
        for project, name in ((self.a, names[self.b][0]), (self.a, names[self.b][1]), (self.a, "d999999"),
                              (self.a, "f999999"), (self.a, "x1"), (self.a, "d" + "9" * 30), (999999, "d1")):
            r = self.get("editor a", project, name)
            self.assertEqual((r.status_code, r.content), (forbidden.status_code, forbidden.content), (project, name))
        self.assertEqual((self.get("nobody", self.a, "d1").status_code, self.get("no grant", self.a, "d1").status_code),
                         (401, 403))

    def test_links_open_mirrored_files_and_docs_else_are_text(self):
        goals = self.doc(self.a, "goals", "g")
        review = self.doc(self.a, "review:r", "[back](../../docs/a.md) [g](../../GOALS.md)")
        other = self.file(self.a, "docs/a.md", "---\nk: v\n---\n[up](../README.md#x) [me](a.md) [gone](b.md) "
                          "[big](big.md) [out](../../x.md) [abs](/srv/secret/x.md) [q](%2E%2E/README.md)")
        readme = self.file(self.a, "README.md", "r")
        self.file(self.a, "docs/big.md", None, "large")
        body = self.get("owner", self.a, other).json()
        self.assertEqual(links_of(body["nodes"]), [f"#doc-{readme}", f"#doc-{other}", f"#doc-{readme}"])
        self.assertNotIn("k: v", text_of(body["nodes"]))
        self.assertNotIn("secret", json.dumps(body))
        self.assertEqual(body["title"], "docs: a")
        self.assertEqual(links_of(self.get("owner", self.a, review).json()["nodes"]), [f"#doc-{other}", f"#doc-{goals}"])

    def test_the_backlog_is_the_owners_alone(self):
        notes = [self.file(self.a, "BACKLOG.md", "plans"), self.file(self.a, "backlog/deep/x.md", "more plans")]
        other = self.file(self.a, "sub/BACKLOG.md", "not at the top")
        # a file and a doc that link there: the owner opens each first, so a shared rendering would show
        pages = [self.file(self.a, "README.md", "[b](BACKLOG.md) [x](backlog/deep/x.md) [s](sub/BACKLOG.md)"),
                 self.doc(self.a, "goals", "[b](BACKLOG.md) [x](backlog/deep/x.md) [s](sub/BACKLOG.md)")]
        clients = {"owner": self.clients["owner"], "manager": self.client(("project", self.a, "manager")),
                   "editor": self.clients["editor a"], "viewer": self.client(("project", self.a, "viewer"))}
        for who in ("owner", "manager", "editor", "viewer", "owner"):
            client, owner = clients[who], who == "owner"
            listed = {r["id"] for r in client.get(f"/api/v1/projects/{self.a}").json()["reports"]}
            self.assertEqual(listed, {other, *pages, *(notes if owner else [])}, who)
            unknown = client.get(f"/api/v1/projects/{self.a}/docs/f999999")
            for name in notes:
                r = client.get(f"/api/v1/projects/{self.a}/docs/{name}")
                self.assertEqual(r.status_code, 200 if owner else 404, who)
                if not owner:
                    self.assertEqual(r.content, unknown.content, who)
            for page in pages:
                nodes = client.get(f"/api/v1/projects/{self.a}/docs/{page}").json()["nodes"]
                want = [*(notes if owner else []), other]
                self.assertEqual(links_of(nodes), [f"#doc-{n}" for n in want], (who, page))
                self.assertEqual("".join(text_of(nodes).split()), "bxs", (who, page))

    def test_a_left_out_file_says_why_and_has_no_text(self):
        name = self.file(self.a, "big.md", None, "large")
        self.assertEqual(self.get("owner", self.a, name).json(),
                         {"title": "big", "at": "2027-01-15T08:00:00.000Z", "left_out": "large", "nodes": [],
                          "next_before": None})

    def test_a_long_document_comes_in_pages_the_end_first(self):
        text = "".join(f"## part {i}\n\n{'word ' * 400}\n\n" for i in range(200))
        name = self.doc(self.a, "progress", text)
        before, got = "", []
        while True:
            r = self.get("owner", self.a, name, before)
            self.assertEqual(r.status_code, 200)
            self.assertLess(len(r.content), routes.RESPONSE_MAX)
            got.insert(0, r.json()["nodes"])
            if r.json()["next_before"] is None:
                break
            before = f"?before={r.json()['next_before']}"
        self.assertGreater(len(got), 2)
        headings = [text_of([n]) for page in got for n in page if not isinstance(n, str) and n["tag"] == "h2"]
        self.assertEqual(headings, [f"part {i}" for i in range(200)])

    def test_a_change_is_shown_and_a_failed_read_is_503(self):
        name = self.doc(self.a, "goals", "old")
        self.assertEqual(text_of(self.get("owner", self.a, name).json()["nodes"]), "old")
        self.doc(self.a, "goals", "new")
        self.assertEqual(text_of(self.get("owner", self.a, name).json()["nodes"]), "new")
        import sqlite3
        with mock.patch.object(store, "project_files", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.assertEqual(self.get("owner", self.a, name).status_code, 503)

    def test_the_project_page_lists_docs_and_files(self):
        self.doc(self.a, "goals", "g")
        self.file(self.a, "docs/a_b.md", "x")
        self.file(self.a, "big.md", None, "large")
        body = self.clients["editor a"].get(f"/api/v1/projects/{self.a}").json()
        self.assertEqual(sorted((r["id"][0], r["title"]) for r in body["reports"]),
                         [("d", "Goals"), ("f", "big (left out)"), ("f", "docs: a b")])
        self.assertEqual((body["files_unread"], body["files_more"]), ("", 0))
        store.set_meta(self.conn, f"{store.FILES_STATE}{self.a}", '{"unread": "folder", "more": 2}')
        self.conn.commit()
        body = self.clients["editor a"].get(f"/api/v1/projects/{self.a}").json()
        self.assertEqual((body["files_unread"], body["files_more"]), ("folder", 2))


if __name__ == "__main__":
    unittest.main()
