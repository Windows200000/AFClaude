"""The history page's endpoint (dashboard/pages/history.py, D-620): an item only for whoever may read what it
changed. The kinds are walked against EXPECTED, a second statement of the rule written here on purpose: a new target
type fails until both say who reads it."""
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from test_dashboard import SKIP
from test_dashboard_sessions import DbCase, KEY, PUBLIC, _dist

import actions
import store

if not SKIP:
    from starlette.testclient import TestClient

    from dashboard import sessions
    from dashboard.access import Access
    from dashboard.app import create_app
    from dashboard.pages import history, history_words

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
        "picture", "file", "runner_runs", "scheduled_job", "runner_state", "health_check", "colors",
        "preference")},                                     # preference: hidden, shown to nobody
}


def every_kind() -> list[tuple[str, str]]:
    """(action, target_type) of every audit row there can be: the actions, and the rows written beside them."""
    found = {(name, spec.target_type) for name, spec in actions.ACTIONS.items()}
    source = (HERE / "actions.py").read_text(encoding="utf-8")
    found |= set(re.findall(r'add_audit\(conn,[^\n]*?"([a-z_]+\.[a-z_]+)",\s*\n?\s*"([a-z_]+)"', source))
    # a removal without asking names its row through a helper (D-713, D-715)
    found |= {(name, "decision") for name in re.findall(r'_remove_by_itself\(conn, ctx, p, "([a-z_]+\.[a-z_]+)"', source)}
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
            wrong = [(a, t) for rid, (a, t) in ids.items()
                     if (rid in got) != (history_words.shown(a) and who in EXPECTED[t])]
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
            self.assertEqual(self.seen("viewer", q=q), {"items": [], "next_before": None, "stopped": False}, q)
        self.assertEqual(len(self.seen("viewer", q="FINISH alpha")["items"]), 3)

    def test_every_action_is_worded_or_hidden(self):
        names = {action for action, _ in every_kind()}
        self.assertEqual(sorted(names - set(history_words.WORDS) - history_words.HIDDEN), [])
        self.assertEqual(sorted(set(history_words.WORDS) & history_words.HIDDEN), [])
        self.assertEqual(sorted((set(history_words.WORDS) | history_words.HIDDEN) - names), [])
        for extra in (history_words.VALUES, history_words.SECRET):
            self.assertEqual(sorted(set(extra) - set(history_words.WORDS)), [])

    def test_settings_are_named_as_the_config_page_names_them(self):
        source = (HERE / "dashboard/web/src/views/generalTexts.ts").read_text(encoding="utf-8")
        names = dict(re.findall(r'^  ([a-z_]+): \{ name: "([^"]*)"', source, re.M))
        self.assertEqual(dict(history_words.SETTING_NAMES), names)

    def test_sentences_are_plain_words(self):
        for action in sorted(history_words.WORDS):
            for before, after in (({}, {"title": "Beds", "name": "Beds"}), ({}, {}), ({}, {"user_id": 1})):
                say = history_words.word(action, "7", before, after, lambda _: "Sam").say
                self.assertTrue(say and say[0].isupper(), action)
                self.assertNotIn(action, say)
                self.assertNotRegex(say, r"[a-z]_[a-z]|\b\d+\b", action)

    def test_values_only_for_the_actions_that_allow_them(self):
        def said(action, before, after, target="7"):
            w = history_words.word(action, target, before, after, lambda _: "Sam")
            return w.say, w.before, w.after, w.secret

        self.assertEqual(said("task.priority", {"priority": "low", "title": "Beds"}, {"priority": "high",
                              "title": "Beds"}),
                         ("The task “Beds” was given another priority", "Low", "High", False))
        self.assertEqual(said("task.edit", {"title": "A", "priority": "low", "description": "x"},
                              {"title": "B", "priority": "high", "description": "y"})[1:3],
                         ("Title: A; Priority: Low", "Title: B; Priority: High"))
        self.assertEqual(said("grant.set", {}, {"user_id": 1, "level": "editor"}),
                         ("Sam was given access", "No access", "Editor", False))
        self.assertEqual(said("setting.set", {"value": 95}, {"value": 98}, "session_stop_pct")[1:3], ("95", "98"))
        self.assertIn("“", said("setting.set", {"value": 95}, {"value": 98}, "session_stop_pct")[0])
        self.assertEqual(said("setting.set", {"value": None}, {"value": True}, "window_ping")[1:3], ("Standard", "On"))
        for value in ("https://example.com", "/srv/x", "hunter2", {"a": 1}, ["x"]):
            self.assertEqual(said("setting.set", {"value": None}, {"value": value})[1:3], (None, None), value)
        # no entry for the action: the sentence alone, whatever the row holds
        self.assertEqual(said("window.set", {"value": 1}, {"value": 2})[1:3], (None, None))
        self.assertEqual(said("task.add", {}, {"title": "A", "status": "pending"})[1:3], (None, None))
        self.assertEqual(said("auth.set_password", {"version": 1}, {"version": 2})[1:], (None, None, True))
        # a refused write says nothing of what was tried
        self.assertEqual(said("task.edit", {}, {"refused": "no rights for agent:abc", "title": "t"})[1:3], (None, None))

    def test_links_addresses_and_keys_are_cut_out(self):
        for private in ("https://example.com/x?key=1", "kim@example.com", "192.0.2.7", "2001:db8::1",
                        "host.example.com", "0123456789abcdef" * 2, "sk-ant-abcdefgh12345",
                        "123e4567-e89b-12d3-a456-426614174000", "Zm9vYmFyMTIzNDU2Nzg5MGFiY2RlZg"):
            said = history_words.clean(f"Call {private} today")
            self.assertEqual(said, "Call (hidden) today", private)
        for plain in ("Fix store.py, step 2.1", "Beds: 10/20 done at 23:00", "D-620 and the e.g. case"):
            self.assertEqual(history_words.clean(plain), plain)
        self.add("task.edit", "task", 999, {"project_id": self.a, "title": "see https://example.com"},
                 {"project_id": self.a, "title": "see kim@example.com"})
        sent = json.dumps(self.seen("owner"))
        self.assertNotIn("example.com", sent)

    def test_a_viewer_on_one_project_and_manager_of_another(self):
        uid = self.users["no grant"]
        store.add_grant(self.conn, uid, "project", self.a, "viewer", "manual", "test")
        store.add_grant(self.conn, uid, "project", self.b, "manager", "manual", "test")
        gamma = store.add_project(self.conn, "gamma")["id"]
        self.clock.advance(seconds=1)
        role_a = self.add("grant.set", "grant", 999999, {"project_id": self.a, "user_id": self.users["editor"],
                                                         "level": "editor"})
        role_b = self.add("grant.set", "grant", 999999, {"project_id": self.b, "user_id": self.users["editor"],
                                                         "level": "editor"})
        on_a = self.add("task.finish", "task", 999999, {"project_id": self.a, "title": "in alpha"})
        on_b = self.add("task.finish", "task", 999999, {"project_id": self.b, "title": "in beta"})
        hidden = self.add("task.finish", "task", 999999, {"project_id": gamma, "title": "in gamma"})
        moved = self.add("decision.move", "decision", "D-999", {"project_id": gamma, "project": "gamma"},
                         {"project_id": self.a, "project": "alpha"})
        got = {i["id"]: i for i in self.seen("no grant")["items"]}
        self.assertEqual(set(got) & {role_a, role_b, on_a, on_b, hidden, moved}, {role_b, on_a, on_b})
        self.assertEqual(got[on_a]["project"]["name"], "alpha")
        for q in ("gamma", "in gamma"):
            self.assertEqual(self.seen("no grant", q=q)["items"], [], q)

    def test_search_finds_the_sentence_the_values_and_the_names(self):
        rid = self.add("task.priority", "task", 999, {"project_id": self.a, "title": "Beds", "priority": "high"},
                       {"project_id": self.a, "title": "Beds", "priority": "low"})
        for q in ("beds", "another priority", "low high alpha", "terminal" if False else "server"):
            self.assertEqual([i["id"] for i in self.seen("viewer", q=q)["items"]], [rid], q)
        self.assertEqual(self.seen("viewer", q="task.priority")["items"], [])

    def test_a_request_looks_at_so_many_rows_and_says_where_it_stopped(self):
        old = self.add("task.finish", "task", 1, {"project_id": self.a, "title": "needle"})
        for n in range(10):
            self.add("task.finish", "task", 2, {"project_id": self.b})
        with mock.patch.object(history, "LOOK", 5), mock.patch.object(history, "SCAN", 2):
            answer = self.seen("viewer", q="needle")
            self.assertEqual((answer["items"], answer["stopped"]), ([], True))
            seen_ids = []
            while answer["next_before"] is not None:
                answer = self.seen("viewer", q="needle", before=answer["next_before"])
                seen_ids += [i["id"] for i in answer["items"]]
            self.assertEqual((seen_ids, answer["stopped"]), ([old], False))
            # where it stops is a matter of rows, not of what the reader may see
            self.assertEqual(self.seen("viewer")["next_before"], self.seen("owner", q="zzz")["next_before"])

    def test_no_values_are_sent(self):
        self.add("auth.set_totp", "user", self.users["owner"], {"sealed": "topsecret"})
        self.add("setting.set", "setting", "x", {"value": "topsecret"})
        self.assertNotIn("topsecret", json.dumps(self.seen("owner")))


if __name__ == "__main__":
    unittest.main()
