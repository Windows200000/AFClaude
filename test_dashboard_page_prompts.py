"""The prompts endpoint (dashboard/pages/prompts.py, docs/phase6c_plan.md §3.6, §4.12) with real users, grants,
sessions, overrides and project values: what each reader gets, paging, a failed read and the size."""
import hashlib
import json
import sqlite3
import unittest
from unittest import mock

from test_dashboard import SKIP
from test_dashboard_page_priority import Api

if not SKIP:
    import prompts as registry
    import store
    from dashboard import routes
    from dashboard.pages import prompts


@unittest.skipIf(bool(SKIP), SKIP)
class Prompts(Api):
    def override(self, name, body, base=None):
        base = base or hashlib.sha256(registry.default(name).encode()).hexdigest()
        store.put_prompt_override(self.conn, name + ".md", body, base, "test")
        self.conn.commit()

    def value(self, project, name, value):
        store.put_prompt_var(self.conn, project, name, value, "test")
        self.conn.commit()

    def get(self, who, query=""):
        response = self.api(who, "prompts" + query)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_the_endpoint_and_who_may_ask(self):
        self.assertEqual([(e.name, e.access, e.role) for e in prompts.ENDPOINTS], [("prompts", "session", "editor")])
        self.assertEqual([self.api(who, "prompts").status_code for who in ("nobody", "no grant")], [401, 403])
        viewer = self.client("only viewer", ("project", self.b, "viewer"))
        self.assertEqual(viewer.get("/api/v1/prompts").status_code, 403)

    def test_an_owner_gets_every_text_with_the_own_change_and_every_project(self):
        self.override("continue", "Mine {progress} {reason}", base="old")
        found = self.get("owner")
        self.assertFalse(found["read_only"])
        by_key = {p["key"]: p for p in found["prompts"]}
        self.assertEqual(sorted(by_key), sorted(registry.PROMPTS))
        self.assertEqual(by_key["continue"]["text"], registry.default("continue"))
        change = by_key["continue"]["override"]
        self.assertEqual((change["body"], change["default_changed"], change["fits"]),
                         ("Mine {progress} {reason}", True, True))
        self.assertIsNone(by_key["manager"]["override"])
        self.assertIn("memo_dir", by_key["usage_review"]["system"])
        self.assertEqual([p["name"] for p in sorted(found["projects"], key=lambda p: p["rank"])], ["AFClaude", "alpha", "beta"])
        names = {v["name"] for v in found["variables"]}
        for item in found["prompts"]:
            self.assertLessEqual(set(item["system"] + item["project"]), names, item["key"])

    def test_a_manager_gets_only_their_projects_values_and_no_change_of_the_owner(self):
        # the reader is viewer on A and manager on B
        self.value(self.a, "progress_location", "alpha-notes")
        self.value(self.b, "progress_location", "beta-notes")
        self.override("manager", "Owner words {progress_location}")
        self.override("continue", "Other owner words {progress} {reason}")
        found = self.get("viewer a, manager b")
        self.assertTrue(found["read_only"])
        self.assertEqual({p["key"] for p in found["prompts"]},
                         {k for k, v in registry.PROMPTS.items() if v.project})
        self.assertEqual({p["key"]: (p["override"], p["replaced"]) for p in found["prompts"]},
                         {"manager": (None, True), "manager_project": (None, False)})
        self.assertEqual([p["name"] for p in found["projects"]], ["beta"])
        self.assertIn({"name": "progress_location", "value": "beta-notes"}, found["projects"][0]["values"])
        text = json.dumps(found)
        for hidden in ("alpha", "Owner words", "Other owner words"):
            self.assertNotIn(hidden, text)

    def test_an_editor_reads_like_a_manager(self):
        found = self.get("editor a")
        self.assertTrue(found["read_only"])
        self.assertEqual([p["name"] for p in found["projects"]], ["alpha"])

    def test_paging_keeps_the_rank_and_sends_the_texts_once(self):
        first = self.get("owner", "?limit=2")
        rest = self.get("owner", f"?limit=2&before={first['next_before']}")
        self.assertTrue(first["prompts"] and not rest["prompts"] and not rest["variables"])
        self.assertIsNone(rest["next_before"])
        seen = sorted((p["rank"], p["name"]) for p in first["projects"] + rest["projects"])
        self.assertEqual([name for _, name in seen], ["AFClaude", "alpha", "beta"])

    def test_the_size_stays_under_the_cap_with_long_values(self):
        for project in (self.a, self.b, self.own):
            self.value(project, "docs_rule", "d" * 3000)
            for name in ("public_repo_rule", "worktree_rule", "project_notes", "deploy_rule"):
                self.value(project, name, "x" * 2000)
        for name in registry.PROMPTS:
            self.override(name, registry.default(name))
        seen, before = [], ""
        while True:
            response = self.api("owner", "prompts?limit=100" + before)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertLess(len(response.content), routes.RESPONSE_MAX)
            found = response.json()
            seen += found["projects"]
            if found["next_before"] is None:
                break
            before = f"&before={found['next_before']}"
        self.assertEqual(len(seen), 3)

    def test_a_failed_read_is_unavailable(self):
        with mock.patch.object(store, "list_prompt_overrides", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.assertEqual(self.api("owner", "prompts").status_code, 503)


if __name__ == "__main__":
    unittest.main()
