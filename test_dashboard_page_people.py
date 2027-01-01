"""The people endpoint (dashboard/pages/people.py, docs/phase6c_plan.md §3.6, §4.11) with real users, grants and
sessions: what each reader gets, group rights, removed people, computers, nothing of a sign-in, paging, a failed
read and the size."""
import json
import sqlite3
import unittest
from unittest import mock

from test_dashboard import SKIP
from test_dashboard_page_priority import Api

if not SKIP:
    import store
    from dashboard import routes
    from dashboard.pages import people

MEMBER_KEYS = {"id", "name", "owner", "owner_group", "grants", "version"}


@unittest.skipIf(bool(SKIP), SKIP)
class People(Api):
    def person(self, name, *grants, kind="person"):
        uid = store.add_user(self.conn, kind, name, "test")["id"]
        for scope, project, level, *source in grants:
            store.add_grant(self.conn, uid, scope, project, level, source[0] if source else "manual", "test")
        self.conn.commit()
        return uid

    def get(self, who, query=""):
        response = self.api(who, "people" + query)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def named(self, who):
        return {m["name"]: m for m in self.get(who)["people"]}

    def test_the_endpoint_and_who_may_ask(self):
        self.assertEqual([(e.name, e.access, e.role) for e in people.ENDPOINTS], [("people", "session", "manager")])
        self.assertEqual([self.api(who, "people").status_code for who in ("nobody", "no grant", "editor a")],
                         [401, 403, 403])
        viewer = self.client("only viewer", ("project", self.b, "viewer"))
        self.assertEqual(viewer.get("/api/v1/people").status_code, 403)

    def test_a_manager_sees_their_projects_people_with_those_rights_only(self):
        # the reader is viewer on A and manager on B; Kim is in A, B and C and an owner besides
        self.person("Kim", ("project", self.a, "manager"), ("project", self.b, "editor"),
                    ("project", self.own, "viewer"), ("owner", None, None, "oidc:secret-admins"))
        self.person("Noa", ("project", self.a, "editor"))
        self.person("Waiting")
        found = self.get("viewer a, manager b")
        self.assertEqual([p["name"] for p in found["projects"]], ["beta"])
        self.assertEqual(found["you"], self.users["viewer a, manager b"])
        members = {m["name"]: m for m in found["people"]}
        self.assertEqual(sorted(members), ["Kim", "u"])
        self.assertEqual(members["u"]["grants"], [{"project": self.b, "role": "manager", "group": None}])
        self.assertEqual({k: members["Kim"][k] for k in ("owner", "owner_group", "grants")},
                         {"owner": False, "owner_group": None,
                          "grants": [{"project": self.b, "role": "editor", "group": None}]})
        text = json.dumps(found)
        for hidden in ("alpha", "AFClaude", "Noa", "Waiting", "secret-admins"):
            self.assertNotIn(hidden, text)

    def test_an_owner_sees_everyone_also_one_without_any_right(self):
        self.person("Kim", ("project", self.a, "viewer"), ("owner", None, None, "oidc:admins"))
        self.person("Sam", ("owner", None, None), ("owner", None, None, "oidc:admins"))
        self.person("Waiting")
        found = self.named("owner")
        self.assertEqual((found["Kim"]["owner"], found["Kim"]["owner_group"]), (True, "admins"))
        self.assertEqual((found["Sam"]["owner"], found["Sam"]["owner_group"]), (True, None))
        self.assertEqual((found["Waiting"]["owner"], found["Waiting"]["grants"]), (False, []))
        self.assertEqual([p["name"] for p in self.get("owner")["projects"]], ["AFClaude", "alpha", "beta"])

    def test_a_groups_right_is_told_apart_from_one_given_here(self):
        self.person("Kim", ("project", self.a, "viewer"), ("project", self.a, "editor", "oidc:crew"),
                    ("project", self.b, "manager"), ("project", self.b, "viewer", "oidc:crew"),
                    ("project", self.own, "editor"), ("project", self.own, "editor", "oidc:crew"))
        grants = {g["project"]: (g["role"], g["group"]) for g in self.named("owner")["Kim"]["grants"]}
        self.assertEqual(grants, {self.a: ("editor", "crew"), self.b: ("manager", None),
                                  self.own: ("editor", "crew")})

    def test_removed_people_and_computers_are_not_in_it(self):
        gone = self.person("Gone", ("project", self.b, "editor"))
        store.revoke_user_row(self.conn, gone)
        self.person("A computer", ("project", self.b, "editor"), kind="machine")
        for who in ("owner", "viewer a, manager b"):
            self.assertNotIn("Gone", self.named(who))
            self.assertNotIn("A computer", self.named(who))

    def test_nothing_of_a_sign_in_leaves(self):
        uid = self.person("Kim", ("project", self.b, "editor"))
        machine = self.person("box", kind="machine")
        store.add_machine_token(self.conn, machine, "f" * 64, "box", "host.example.test")
        self.row("INSERT INTO person_logins(user_id, username, display_tz, created_at) VALUES (?, ?, 'UTC', ?)",
                 uid, "kim.login", store.now_iso())
        self.row("INSERT INTO auth_known_addresses(user_id, address_key, at) VALUES (?, ?, ?)",
                 uid, "sign-in-address", store.now_iso())
        for who in ("owner", "viewer a, manager b"):
            found = self.get(who)
            self.assertEqual({key for m in found["people"] for key in m}, MEMBER_KEYS)
            self.assertEqual(set(found), {"you", "people", "projects", "next_before"})
            text = json.dumps(found)
            for hidden in ("f" * 64, "host.example.test", "kim.login", "sign-in-address"):
                self.assertNotIn(hidden, text)

    def test_pages(self):
        for n in range(5):
            self.person(f"p{n}", ("project", self.b, "viewer"))
        seen, before = [], ""
        while True:
            found = self.get("viewer a, manager b", f"?limit=2{before}")
            seen += [m["name"] for m in found["people"]]
            if found["next_before"] is None:
                break
            before = f"&before={found['next_before']}"
        self.assertEqual(seen, ["p4", "p3", "p2", "p1", "p0", "u"])

    def test_nobody_but_the_owner(self):
        with mock.patch.object(store, "list_projects", return_value=[]):
            found = self.get("owner")
        self.assertEqual(found["projects"], [])
        self.assertEqual(found["next_before"], None)

    def test_a_failed_read_is_unavailable(self):
        with mock.patch.object(people, "build", side_effect=sqlite3.OperationalError("disk I/O error")):
            response = self.api("owner", "people")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (503, "unavailable"))

    def test_a_full_page_stays_under_the_cap(self):
        projects = [self.a, self.b, self.own]
        projects += [store.add_project(self.conn, f"project number {n:02d}")["id"] for n in range(17)]
        for n in range(100):
            self.person("n" * 60 + str(n), *[("project", p, "editor", "oidc:a-rather-long-group-name") for p in projects])
        response = self.api("owner", "people")
        self.assertLess(len(response.content), routes.RESPONSE_MAX)
        print(f"people: {len(response.content)} bytes for 100 people in 20 projects")


if __name__ == "__main__":
    unittest.main()
