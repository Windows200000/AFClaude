"""The history page's endpoint (dashboard/pages/history.py, D-620): an item only for whoever may read what it
changed. The kinds are walked against EXPECTED, a second statement of the rule written here on purpose: a new target
type fails until both say who reads it."""
import json
import re
import unittest
from pathlib import Path

from test_dashboard import SKIP
from test_dashboard_sessions import DbCase, KEY, PUBLIC, _dist

import actions
import store

if not SKIP:
    from starlette.testclient import TestClient

    from dashboard import sessions
    from dashboard.access import Access
    from dashboard.app import create_app
    from dashboard.pages import history

HERE = Path(__file__).resolve().parent
ROLES = ("owner", "manager", "editor", "viewer", "other project")
MEMBERS = {"owner", "manager", "editor", "viewer"}              # on project alpha
OWNER = {"owner"}
# target_type -> who may see a change of project alpha's thing ("self": the account's own person, the viewer here)
EXPECTED = {
    **{t: MEMBERS for t in ("task", "project", "doc", "notice", "proposal", "refusal", "inbox", "handoff",
                            "prompt_var", "agent_run", "request", "decision")},
    "grant": {"owner", "manager", "viewer"},                   # the viewer: it is the viewer's own grant
    **{t: {"owner", "viewer"} for t in ("user", "passkey", "auth_session", "put_away")},
    **{t: OWNER for t in (
        "setting", "rule", "session", "install", "models", "backup", "prompt", "prompt_defaults", "sprint",
        "driven_session", "start_insert", "auth_challenge", "auth_failure", "setup_code", "machine_registration",
        "machine_token", "mds_list", "typed_message", "user_model", "cost_model", "usage_correction", "app_log",
        "picture", "runner_runs", "scheduled_job", "runner_state")},
}


def every_kind() -> list[tuple[str, str]]:
    """(action, target_type) of every audit row there can be: the actions, and the rows written beside them."""
    found = {(name, spec.target_type) for name, spec in actions.ACTIONS.items()}
    source = (HERE / "actions.py").read_text(encoding="utf-8")
    found |= set(re.findall(r'add_audit\(conn,[^\n]*?"([a-z_]+\.[a-z_]+)",\s*\n?\s*"([a-z_]+)"', source))
    return sorted(found)


@unittest.skipIf(bool(SKIP), SKIP)
class History(DbCase):
    def setUp(self):
        super().setUp()
        self.a = store.add_project(self.conn, "alpha")["id"]
        self.b = store.add_project(self.conn, "beta")["id"]
        grants = {"owner": ("owner", None, None), "manager": ("project", self.a, "manager"),
                  "editor": ("project", self.a, "editor"), "viewer": ("project", self.a, "viewer"),
                  "other project": ("project", self.b, "manager"), "no grant": None}
        self.users, self.raws = {}, {}
        for n, (name, grant) in enumerate(grants.items()):
            uid = self.users[name] = store.add_user(self.conn, "person", f"the {name}", "test")["id"]
            if grant:
                store.add_grant(self.conn, uid, *grant, "manual", "test")
            raw = self.raws[name] = sessions.new_id()
            store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                                   factors=["password", "totp"], user_agent=None, authenticated_at=store.now_iso())
        self.conn.commit()

    def add(self, action, ttype, target, after=None, before=None, actor="cli"):
        rid = store.add_audit(self.conn, actor, "cli", action, ttype, target, before, after)
        self.conn.commit()
        return rid

    def seen(self, who, **params):
        vis_user = self.users[who]
        client = TestClient(create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY),
                                       db_path=self.db), base_url=PUBLIC)
        client.cookies.set(sessions.COOKIE, self.raws[who])
        r = client.get("/api/v1/history", params=params)
        self.assertEqual(r.status_code, 200, f"{vis_user}: {r.text}")
        return r.json()

    def test_every_kind_has_a_rule(self):
        kinds = every_kind()
        self.assertEqual(sorted({t for _, t in kinds} - set(EXPECTED)), [])
        self.assertEqual(sorted({t for _, t in kinds} - set(history.READERS)), [])
        self.assertEqual(set(history.READERS), set(EXPECTED))

    def test_every_kind_for_every_role(self):
        viewer = self.users["viewer"]
        ids = {}
        for action, ttype in every_kind():
            own = ttype == "user"
            target = str(self.a) if ttype == "project" else str(viewer) if own else f"{self.a}:x" \
                if ttype == "prompt_var" else "alpha/progress" if ttype == "doc" else "999999"
            after = {"project_id": self.a}
            if ttype in ("grant", "passkey", "auth_session", "put_away"):
                after["user_id"] = viewer
            ids[self.add(action, ttype, target, after)] = (action, ttype)
        for who in ROLES:
            got = {i["id"] for i in self.seen(who, limit=200)["items"]}
            next_before = self.seen(who, limit=200)["next_before"]
            while next_before is not None:
                page = self.seen(who, limit=200, before=next_before)
                got |= {i["id"] for i in page["items"]}
                next_before = page["next_before"]
            wrong = [(a, t) for rid, (a, t) in ids.items() if (rid in got) != (who in EXPECTED[t])]
            self.assertEqual(wrong, [], who)

    def test_no_role_is_refused(self):
        client = TestClient(create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY),
                                       db_path=self.db), base_url=PUBLIC)
        client.cookies.set(sessions.COOKIE, self.raws["no grant"])
        self.assertEqual(client.get("/api/v1/history").status_code, 403)

    def test_real_things_are_looked_up(self):
        task = store.add_task(self.conn, "plant", project="alpha")["id"]
        other = store.add_task(self.conn, "other", project="beta")["id"]
        mine = self.add("task.priority", "task", task, {"priority": "high"})
        theirs = self.add("task.priority", "task", other, {"priority": "high"})
        moved = self.add("task.edit", "task", task, {"project_id": self.a}, {"project_id": self.b})
        gone = self.add("task.cancel", "task", 4040, {"status": "cancelled"})
        refused = self.add("task.cancel", "task", task, {"refused": "no"})
        unknown = self.add("some.thing", "not_a_kind", task, {"project_id": self.a})
        everywhere = self.add("decision.add", "decision", "D-1", {"project_id": None})
        got = {i["id"] for i in self.seen("viewer")["items"]}
        self.assertEqual(got & {mine, theirs, moved, gone, refused, unknown, everywhere}, {mine, everywhere})
        self.assertLessEqual({mine, theirs, moved, gone, refused, unknown, everywhere},
                             {i["id"] for i in self.seen("owner")["items"]})

    def test_only_from_when_the_access_began(self):
        def change(project):
            self.clock.advance(seconds=1)
            return self.add("task.finish", "task", 999999, {"project_id": project})

        def grant_item(project):
            self.clock.advance(seconds=1)
            return self.add("grant.set", "grant", 999999, {"project_id": project, "user_id": 1})

        def decision():
            self.clock.advance(seconds=1)
            return self.add("decision.add", "decision", "D-999", {"project_id": None})

        uid = self.users["no grant"]
        early = [change(self.a), change(self.b), decision(), grant_item(self.a)]
        self.clock.advance(seconds=1)
        actions.perform(self.conn, "grant.set", {"user_id": uid, "scope": "project", "project": "alpha",
                                                 "level": "viewer"}, actor="cli", via="cli")
        on_a, on_b, anyones, before_manager = change(self.a), change(self.b), decision(), grant_item(self.a)
        self.clock.advance(seconds=1)
        store.add_grant(self.conn, uid, "project", self.b, "viewer", "manual", "test")
        both_later = self.add("task.edit", "task", 999999, {"project_id": self.a}, {"project_id": self.b})
        b_later = change(self.b)
        self.clock.advance(seconds=1)
        actions.perform(self.conn, "grant.set", {"user_id": uid, "scope": "project", "project": "alpha",
                                                 "level": "manager"}, actor="cli", via="cli")
        as_manager = grant_item(self.a)
        # a second, later grant on alpha moves no start: the earliest one still held counts
        self.clock.advance(seconds=1)
        store.add_grant(self.conn, uid, "project", self.a, "viewer", "oidc:late", "test")
        self.conn.commit()
        ours = {*early, on_a, on_b, anyones, before_manager, both_later, b_later, as_manager}
        got = {i["id"] for i in self.seen("no grant", limit=200)["items"]}
        self.assertEqual(got & ours, {on_a, anyones, both_later, b_later, as_manager})
        self.assertLessEqual(ours, {i["id"] for i in self.seen("owner", limit=200)["items"]})

    def test_own_items_are_not_cut_by_time(self):
        uid = self.users["viewer"]
        self.clock.advance(days=-1)
        own = self.add("auth.set_totp", "user", uid)
        granted = self.add("grant.set", "grant", 999999, {"project_id": self.a, "user_id": uid})
        self.clock.advance(days=1)
        self.assertLessEqual({own, granted}, {i["id"] for i in self.seen("viewer", limit=200)["items"]})

    def test_a_sign_in_keeps_an_unchanged_group_grant(self):
        uid = self.users["no grant"]
        params = {"user_id": uid, "groups": ["g"], "provider": "p",
                  "group_map": [{"group": "g", "grant": "project:alpha:viewer"}]}
        actions.perform(self.conn, "grant.sync_groups", params, actor="cli", via="cli")
        first = store.list_grants(self.conn, uid)
        self.clock.advance(days=1)
        actions.perform(self.conn, "grant.sync_groups", params, actor="cli", via="cli")
        self.assertEqual(store.list_grants(self.conn, uid), first)

    def test_search_paging_and_counts_tell_nothing_of_hidden_items(self):
        mine = [self.add("task.finish", "task", 1, {"project_id": self.a}) for _ in range(3)]
        for _ in range(5):
            self.add("setting.set", "setting", "secret_name", {"value": 1})
            self.add("task.finish", "task", 2, {"project_id": self.b})
        first = self.seen("viewer", limit=2)
        self.assertEqual([i["id"] for i in first["items"]], mine[:0:-1])
        self.assertEqual(first["next_before"], mine[1])
        last = self.seen("viewer", limit=2, before=first["next_before"])
        self.assertEqual(([i["id"] for i in last["items"]], last["next_before"]), ([mine[0]], None))
        for q in ("setting", "beta", "secret_name"):
            self.assertEqual(self.seen("viewer", q=q), {"items": [], "next_before": None}, q)
        self.assertEqual(len(self.seen("viewer", q="FINISH alpha")["items"]), 3)

    def test_no_values_are_sent(self):
        self.add("auth.set_totp", "user", self.users["owner"], {"sealed": "topsecret"})
        self.add("setting.set", "setting", "x", {"value": "topsecret"})
        self.assertNotIn("topsecret", json.dumps(self.seen("owner")))


if __name__ == "__main__":
    unittest.main()
