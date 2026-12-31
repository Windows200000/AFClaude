"""The sign-in options of D-622: "single sign-on only" with its lock and the server's way back, the grant for all
projects, the provider test, and that a person without a role gets nothing. The provider is test_oidc's."""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import sys
import threading
import time
import unittest
from typing import Any
from unittest import mock

import testenv  # noqa: E402,F401  (temp DB first)
import actions
import identity
import store
import test_dashboard_login as tl
import test_dashboard_oidc as to
from dashboard.auth import oidc_groups as og

SKIP = tl.SKIP
if not SKIP:
    import test_oidc as idp
    from dashboard import login, oidc_login, routes
    from dashboard.auth import oidc

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import afclaude_admin  # noqa: E402

SAME = {"Sec-Fetch-Site": "same-origin"}


class GroupMap(unittest.TestCase):
    def test_all_levels_parse_expand_and_keep_the_highest(self):
        entries = og.parse_group_map([{"group": "g", "grant": "all:viewer"}, {"group": "g", "grant": "project:a:manager"}])
        grants = og.desired_grants(["g"], og.expand(entries, ["a", "b"]))
        self.assertEqual(sorted((x.project, x.level) for x in grants), [("a", "manager"), ("b", "viewer")])
        for bad in ("all:owner", "all:", "all", "all:viewer "):
            with self.assertRaises(og.GroupMapError, msg=bad):
                og.parse_group_map([{"group": "g", "grant": bad}])
        with self.assertRaises(ValueError):
            og.desired_grants(["g"], entries)


@unittest.skipIf(bool(SKIP), SKIP)
class Base(to.Base):
    def sso_browser(self, **claims):
        """A browser signed in through the provider just now (alice). -> (it, its CSRF token)"""
        c = self.browser()
        now = int(self.clock().timestamp())
        r = self.login_oidc(c, **{"auth_time": now, "groups": []} | claims)
        self.assertEqual(r.headers.get("location"), "/", r.text)
        return c, self.me(c)["csrf_token"]

    def alice(self):
        return self.rows("SELECT user_id FROM identities")[0][0]

    def sso_owner(self):
        self.login_oidc(self.browser(), groups=[])
        actions.perform(self.conn, "grant.set", {"user_id": self.alice(), "scope": "owner"}, actor="cli", via="cli")
        return self.sso_browser()

    def save(self, c, csrf, **body):
        return self.post(c, "auth/oidc/settings", body, csrf)

    def locked(self):
        c, csrf = self.sso_owner()
        r = self.save(c, csrf, sign_in_ways="sso")
        self.assertEqual(r.status_code, 200, r.text)
        return c, csrf

    def ways(self):
        return "sso" if actions.sso_only(self.conn) else "all"

    def view(self, c):
        return c.get("/api/v1/auth/oidc/settings", headers=SAME).json()


class Lock(Base):
    def test_an_owner_signed_in_through_the_provider_switches_it_on(self):
        before = self.browser()
        self.signed_in(before)                      # ann's password session, from before the switch
        c, csrf = self.sso_owner()
        view = self.view(c)
        self.assertEqual((view["sign_in_ways"], view["sso_only_blocked"], view["accounts_without_sso"]),
                         ("all", None, 1))
        self.alerts.clear()
        r = self.save(c, csrf, sign_in_ways="sso")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["sign_in_ways"], "sso")
        self.assertIsNone(self.me(before)["user"])          # ended
        self.assertIsNotNone(self.me(c)["user"])
        self.assertIn("ann", " ".join(b for _, b in self.alerts))
        last = self.audit("auth.oidc_configure")[-1]
        self.assertEqual((last["auth_sign_in_ways"], len(last["ended_sessions"])), ("sso", 1))
        self.assertEqual(actions.ways_in(self.conn, self.ann), [])
        self.assertTrue(self.browser().get("/api/v1/auth/oidc", headers=SAME).json()["only"])

    def test_a_password_session_cannot(self):
        self.sso_owner()
        c = self.browser()
        self.signed_in(c)
        csrf = self.me(c)["csrf_token"]
        self.assertIn("sign in through", self.view(c)["sso_only_blocked"])
        r = self.save(c, csrf, sign_in_ways="sso")
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.ways(), "all")

    def test_an_owner_only_by_a_group_is_not_enough(self):
        c, csrf = self.sso_browser(groups=["afclaude-admins"])
        r = self.save(c, csrf, sign_in_ways="sso")
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("People page", r.text)
        self.assertEqual(self.ways(), "all")

    def test_not_together_with_a_change_of_the_provider(self):
        c, csrf = self.sso_owner()
        for change in ({"client_secret": "another"}, {"client_id": "x"}, {"issuer": "https://other.example.test"},
                       {"scopes": "openid"}, {"groups_claim": "roles"}, {"enabled": False}):
            with self.subTest(change=change):
                r = self.save(c, csrf, sign_in_ways="sso", **change)
                self.assertEqual(r.status_code, 422, r.text)
                self.assertNotIn("another", r.text)
                self.assertEqual(self.ways(), "all")

    def test_not_with_a_session_older_than_the_providers_settings(self):
        c, csrf = self.sso_owner()
        self.clock.advance(minutes=1)
        self.configure(secret="a new secret")               # another owner saves meanwhile
        r = self.save(c, csrf, sign_in_ways="sso")
        self.assertEqual(r.status_code, 422, r.text)
        self.assertIn("changed since", r.text)
        self.assertEqual(self.ways(), "all")

    def test_it_is_never_set_as_a_plain_setting(self):
        for name, params in (("setting.set", {"key": "auth_sign_in_ways", "value": "sso"}),
                             ("setting.reset", {"key": "auth_sign_in_ways"})):
            with self.assertRaises(ValueError):
                actions.perform(self.conn, name, params, actor=f"user:{self.ann}", via="dashboard")

    def test_another_issuer_client_or_no_provider_allows_every_way_again(self):
        self.locked()
        for change in ({"auth_oidc_issuer": "https://other.example.test"}, {"auth_oidc_enabled": False}):
            with self.subTest(change=change):
                self.configure()
                store.put_setting(self.conn, "auth_sign_in_ways", "sso", "cli")
                self.conn.commit()
                actions.perform(self.conn, "auth.oidc_configure", {"values": {"auth_oidc_label": "again"}},
                                actor=f"user:{self.ann}", via="dashboard")
                self.assertEqual(self.ways(), "sso")        # the same provider saved again keeps it
                self.configure(issuer=change.get("auth_oidc_issuer"), enabled=change.get("auth_oidc_enabled", True))
                self.assertEqual(self.ways(), "all")
                self.assertEqual(self.audit("auth.oidc_configure")[-1]["auth_sign_in_ways"], "all")

    def test_keeping_sso_with_another_client_is_refused(self):
        self.locked()
        with self.assertRaises(actions.SsoNotProven):
            actions.perform(self.conn, "auth.oidc_configure",
                            {"values": {"auth_sign_in_ways": "sso", "auth_oidc_client_id": "y"}},
                            actor=f"user:{self.ann}", via="dashboard")

    def test_the_last_owner_of_ones_own_keeps_the_way_in(self):
        c, csrf = self.locked()
        alice = self.alice()
        actions.perform(self.conn, "grant.remove", {"user_id": self.ann, "scope": "owner"}, actor="cli", via="cli")
        actions.perform(self.conn, "grant.set", {"user_id": self.ann, "scope": "owner"}, actor="cli", via="cli")
        # ann stays an owner of her own, but has no link to the provider: alice is the one who can get in
        for name, params in (("grant.remove", {"user_id": alice, "scope": "owner"}), ("user.revoke", {"user_id": alice})):
            with self.subTest(name=name), self.assertRaises(actions.LastWayIn):
                actions.perform(self.conn, name, params, actor="cli", via="cli")
        # a reset keeps the link, so it takes nobody's way in
        actions.perform(self.conn, "auth.reset_user", {"user_id": alice}, actor=f"user:{self.ann}", via="dashboard")
        self.assertEqual(len(self.rows("SELECT * FROM identities")), 1)


class Closed(Base):
    def refused_sso(self, r):
        self.assertEqual((r.status_code, r.json()["error"]["details"]), (403, {"reason": "sso_only"}), r.text)

    def test_password_and_passkey_sign_in(self):
        self.locked()
        for name in ("ann", "nobody"):
            self.refused_sso(self.sign_in(self.browser(), name))
        c = self.browser()
        csrf = self.me(c)["csrf_token"]
        self.refused_sso(self.post(c, "auth/passkeys/login/begin", {}, csrf))

    def test_a_second_step_begun_before(self):
        half = self.browser()
        r = self.sign_in(half)
        self.assertFalse(r.json()["signed_in"], r.text)
        self.locked()
        csrf = r.json()["csrf_token"]
        self.refused_sso(self.post(half, "auth/factor", {"kind": "totp", "code": "000000", "remember_device": False},
                                   csrf))
        self.refused_sso(self.post(half, "auth/passkeys/factor/begin", {}, csrf))

    def test_the_session_itself_is_refused_in_its_own_transaction(self):
        self.locked()
        with self.assertRaises(actions.SsoOnly):
            actions.perform(self.conn, "auth.session_login",
                            {"user_id": self.ann, "id_sha256": "a" * 64, "csrf_sha256": "b" * 64,
                             "factors": ["password", "totp"]}, actor=f"user:{self.ann}", via="dashboard")

    def test_the_provider_and_the_servers_reset_link_stay_open(self):
        self.locked()
        self.assertEqual(self.login_oidc(self.browser(), groups=[]).headers["location"], "/")
        open_ways = {w for w in ("password", "passkey", "second_factor", "first_owner_link", "reset_link", "oidc")
                     if login.way_allowed(self.conn, w)}
        self.assertEqual(open_ways, {"reset_link", "oidc"})

    def test_a_value_that_is_neither_counts_as_sso_only(self):
        store.put_setting(self.conn, "auth_sign_in_ways", "nonsense", "cli")
        self.conn.commit()
        self.assertTrue(actions.sso_only(self.conn))


class ServerCommand(Base):
    def run_off(self, terminal=True, env=None):
        with mock.patch.object(identity, "at_terminal", return_value=terminal), \
                mock.patch.dict(os.environ, env or {}, clear=False), mock.patch("notify.notify") as sent, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            if env is None:
                for k in [k for k in os.environ if k.startswith("CLAUDE") or k == identity.AGENT_VAR]:
                    del os.environ[k]
            return afclaude_admin.main(["--db", self.db, "sso-only", "off"]), sent

    def test_switches_it_off_audits_and_alerts(self):
        self.locked()
        code, sent = self.run_off()
        self.assertEqual((code, self.ways(), sent.call_count), (0, "all", 1))
        self.assertEqual(len(self.audit("auth.sso_only_off")), 1)

    def test_never_from_a_claude_chat_a_script_or_the_dashboard(self):
        self.locked()
        for kwargs in ({"env": {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "x"}},
                       {"env": {identity.AGENT_VAR: "x"}}, {"terminal": False}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.run_off(**kwargs)[0], 1)
                self.assertEqual(self.ways(), "sso")
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "auth.sso_only_off", {}, actor=f"user:{self.ann}", via="dashboard")


class AllProjects(Base):
    MAP = [{"group": "team", "grant": "all:viewer"}]

    def ids(self):
        return {r["project_id"]: (r["id"], r["level"]) for r in
                self.rows("SELECT * FROM grants WHERE source='oidc:team'")}

    def test_given_at_sign_in_and_for_a_new_project_and_changed_in_place(self):
        self.configure(group_map=self.MAP)
        self.login_oidc(self.browser(), groups=["team"])
        self.assertEqual([level for _, level in self.ids().values()], ["viewer"])
        new = actions.perform(self.conn, "project.add", {"name": "second"}, actor="cli", via="cli")["id"]
        first = self.ids()
        self.assertEqual({k: v[1] for k, v in first.items()}, {self.project: "viewer", new: "viewer"})
        self.configure(group_map=[{"group": "team", "grant": "all:manager"}])
        self.assertEqual(self.ids(), first)                 # a raise waits for the sign-in
        self.login_oidc(self.browser(), groups=["team"])
        self.assertEqual(self.ids(), {k: (v[0], "manager") for k, v in first.items()})
        self.configure(group_map=self.MAP)                  # lowered at once, in the same rows
        self.assertEqual(self.ids(), first)
        self.configure(group_map=[])
        self.assertEqual(self.ids(), {})


class ProviderTest(Base):
    def test_answers_ok_or_one_reason_and_stores_nothing(self):
        c, csrf = self.sso_browser(groups=["afclaude-admins"])
        audit = self.rows("SELECT COUNT(*) FROM audit_log")[0][0]
        r = self.post(c, "auth/oidc/test", {"issuer": idp.ISSUER}, csrf)
        self.assertEqual(r.json(), {"ok": True, "problem": None}, r.text)
        for issuer in ("", "http://plain.example.test", "https://nobody.example.test"):
            with self.subTest(issuer=issuer):
                r = self.post(c, "auth/oidc/test", {"issuer": issuer}, csrf)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertFalse(r.json()["ok"])
                self.assertNotIn(idp.SECRET, r.text)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_log")[0][0], audit)

    def test_owners_with_a_fresh_sign_in_only(self):
        c = self.browser()
        self.login_oidc(c, groups=["afclaude-admins"], auth_time=None)
        r = self.post(c, "auth/oidc/test", {"issuer": idp.ISSUER}, self.me(c)["csrf_token"])
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "step_up_required"), r.text)


class Reopening(Base):
    """While only single sign-on signs in, a save that changes what decides a sign-in opens every way again."""
    def open_again(self, c, csrf, **change):
        self.alerts.clear()
        r = self.save(c, csrf, **change)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["sign_in_ways"], self.ways()), ("all", "all"))
        self.assertIn("Single sign-on only is off again", " ".join(b for _, b in self.alerts))
        self.assertEqual(self.audit("auth.oidc_configure")[-1]["auth_sign_in_ways"], "all")
        self.assertEqual(self.sign_in(self.browser()).status_code, 200)

    def test_a_wrong_client_secret(self):
        c, csrf = self.locked()
        self.open_again(c, csrf, client_secret="mistyped")
        r = self.login_oidc(self.browser(), groups=[])      # and the provider does refuse it
        self.assertIn("error=oidc_", r.headers["location"])

    def test_other_scopes(self):
        c, csrf = self.locked()
        self.open_again(c, csrf, scopes="openid")

    def test_another_groups_claim(self):
        c, csrf = self.locked()
        self.open_again(c, csrf, groups_claim="roles")

    def test_the_first_group_role(self):
        self.configure(group_map=[])
        c, csrf = self.locked()
        self.open_again(c, csrf, group_map=[{"group": "afclaude-admins", "grant": "all:viewer"}])

    def test_another_group_role_keeps_it(self):
        c, csrf = self.locked()
        r = self.save(c, csrf, group_map=[{"group": "x", "grant": "all:viewer"}])
        self.assertEqual((r.status_code, self.ways()), (200, "sso"), r.text)

    def test_the_group_map_is_not_saved_with_the_lock(self):
        self.configure(group_map=[])
        c, csrf = self.sso_owner()
        r = self.save(c, csrf, sign_in_ways="sso", group_map=[{"group": "x", "grant": "all:viewer"}])
        self.assertEqual((r.status_code, self.ways()), (422, "all"), r.text)

    def stale_after(self, **change):
        c, csrf = self.sso_owner()
        self.clock.advance(minutes=1)
        self.assertEqual(self.save(c, csrf, **change).status_code, 200)
        r = self.save(c, csrf, sign_in_ways="sso")
        self.assertEqual((r.status_code, self.ways()), (422, "all"), r.text)
        self.assertIn("changed since", r.text)

    def test_no_lock_with_a_session_older_than_the_groups_claim(self):
        self.stale_after(groups_claim="roles")

    def test_no_lock_with_a_session_older_than_the_scopes(self):
        self.stale_after(scopes="openid")

    def test_no_lock_with_a_session_older_than_the_group_map(self):
        self.stale_after(group_map=[{"group": "x", "grant": "all:viewer"}])


class Reset(Base):
    def reset(self, name, uid):
        actor = f"user:{self.ann}" if name == "auth.reset_user" else "cli"
        return actions.perform(self.conn, name, {"user_id": uid}, actor=actor,
                               via="dashboard" if name == "auth.reset_user" else "cli")

    def test_under_single_sign_on_the_link_stays(self):
        self.locked()
        self.login_oidc(self.browser(), groups=[], sub="user-2", preferred_username="bea")
        bea = self.rows("SELECT user_id FROM identities WHERE sub='user-2'")[0][0]
        for name in ("auth.reset_user", "auth.clear_factors"):
            for uid, sub in ((bea, "user-2"), (self.alice(), "user-1")):     # alice: the last linked owner
                with self.subTest(name=name, sub=sub):
                    self.reset(name, uid)
                    r = self.login_oidc(self.browser(), groups=[], sub=sub)
                    self.assertEqual(r.headers["location"], "/", r.text)
                    self.assertEqual(self.rows("SELECT user_id FROM identities WHERE sub=?", sub)[0][0], uid)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM identities")[0][0], 2)

    def test_otherwise_the_link_goes(self):
        self.login_oidc(self.browser(), groups=[])
        self.reset("auth.reset_user", self.alice())
        self.assertEqual(self.rows("SELECT * FROM identities"), [])


class RolesFromGroups(Base):
    def grant_rows(self, sub="user-1"):
        return self.rows("SELECT g.* FROM grants g JOIN identities i ON i.user_id=g.user_id WHERE i.sub=?", sub)

    def add_project(self, name="second"):
        return actions.perform(self.conn, "project.add", {"name": name}, actor="cli", via="cli")["id"]

    def test_a_raise_by_a_group_shows_no_older_role_changes_of_others(self):
        self.configure(group_map=[{"group": "team", "grant": "project:demo:viewer"}])
        c = self.browser()
        self.login_oidc(c, groups=["team"])
        self.clock.advance(minutes=1)
        with store.transaction(self.conn):
            bob = store.add_user(self.conn, "person", "bob", "cli")["id"]
        actions.perform(self.conn, "grant.set", {"user_id": bob, "scope": "project", "project": "demo",
                                                 "level": "viewer"}, actor="cli", via="cli")
        older = self.rows("SELECT id FROM audit_log WHERE action='grant.set' ORDER BY id DESC")[0][0]
        self.clock.advance(minutes=1)
        self.configure(group_map=[{"group": "team", "grant": "project:demo:manager"}])
        self.login_oidc(c2 := self.browser(), groups=["team"])
        seen = c2.get("/api/v1/history", headers=SAME)
        self.assertEqual(seen.status_code, 200, seen.text)
        self.assertNotIn(older, [i["id"] for i in seen.json()["items"]])

    def test_the_same_role_from_another_group_stays_the_same_row(self):
        self.configure(group_map=[{"group": "a", "grant": "project:demo:viewer"},
                                  {"group": "b", "grant": "project:demo:viewer"}])
        self.login_oidc(self.browser(), groups=["a"])
        was = self.grant_rows()[0]
        self.clock.advance(minutes=1)
        self.login_oidc(self.browser(), groups=["b"])
        now = self.grant_rows()
        self.assertEqual([(g["id"], g["created_at"], g["source"]) for g in now],
                         [(was["id"], was["created_at"], "oidc:b")])

    def test_a_new_project_gives_no_more_than_is_held(self):
        self.configure(group_map=[{"group": "team", "grant": "project:demo:viewer"}])
        self.login_oidc(self.browser(), groups=["team"])
        self.configure(group_map=[{"group": "team", "grant": "all:manager"}])
        new = self.add_project()
        self.assertEqual({(g["project_id"], g["level"]) for g in self.grant_rows()},
                         {(self.project, "viewer"), (new, "viewer")})

    def test_a_project_made_by_mistake_goes_with_its_all_roles(self):
        self.configure(group_map=[{"group": "team", "grant": "all:viewer"}])
        self.login_oidc(self.browser(), groups=["team"])
        new = self.add_project()
        actions.perform(self.conn, "project.delete", {"project": "second", "reason": "mistake"},
                        actor="cli", via="cli")
        self.assertEqual({g["project_id"] for g in self.grant_rows()}, {self.project})
        removed = self.audit("project.delete")[-1]["group_grants_removed"]
        self.assertEqual([g["source"] for g in removed], ["oidc:team"])
        self.assertIsNone(store.get_project(self.conn, new))
        third = self.add_project("third")
        actions.perform(self.conn, "grant.set", {"user_id": self.ann, "scope": "project", "project": "third",
                                                 "level": "viewer"}, actor="cli", via="cli")
        with self.assertRaises(ValueError):                 # a role given by hand still ties it down
            actions.perform(self.conn, "project.delete", {"project": third, "reason": "x"}, actor="cli", via="cli")
        self.assertEqual(len([g for g in self.grant_rows() if g["project_id"] == third]), 1)

    def test_a_project_made_by_naming_it_in_a_task(self):
        self.configure(group_map=[{"group": "team", "grant": "all:viewer"}])
        self.login_oidc(self.browser(), groups=["team"])
        task = actions.perform(self.conn, "task.add", {"title": "t", "project": "by-add"}, actor="cli", via="cli")
        actions.perform(self.conn, "task.edit", {"task_id": task["id"], "project": "by-edit"}, actor="cli", via="cli")
        actions.perform(self.conn, "task.ask", {"question": "why?", "project": "by-ask"}, actor="cli", via="cli")
        names = {store.get_project(self.conn, g["project_id"])["name"] for g in self.grant_rows()}
        self.assertEqual(names, {"demo", "by-add", "by-edit", "by-ask"})


class Provider(Base):
    def test_the_alert_names_the_way_back_under_single_sign_on(self):
        self.locked()
        c = self.browser()
        url = self.begin(c)
        self.alerts.clear()
        answer = self.answer(url)
        self.provider.down = True
        self.callback(c, answer)
        self.assertIn("afclaude admin sso-only off", " ".join(b for _, b in self.alerts))

    def test_a_hanging_test_leaves_the_sign_ins_slots_and_ends_in_time(self):
        service = oidc_login.OidcService(transport=self.provider.transport(), timeout=0.05)
        release = threading.Event()

        async def go():
            def hang():
                release.wait(5)
            began = time.monotonic()
            hung = [asyncio.ensure_future(service.call(hang, service.test_slots, requests=2)) for _ in range(2)]
            for h in hung:
                with self.assertRaises(oidc.OidcError):     # its headers never come: the deadline ends the wait
                    await h
            self.assertLess(time.monotonic() - began, 2)
            self.assertEqual(await service.call(lambda: "sign-in"), "sign-in")
            release.set()
            await asyncio.sleep(0.1)
        asyncio.run(go())

    def test_the_test_call_uses_its_own_slots(self):
        c, csrf = self.sso_browser(groups=["afclaude-admins"])
        with mock.patch.object(oidc_login.OidcService, "call", autospec=True,
                               side_effect=oidc_login.SlotsBusy("timeout", "busy")) as call:
            self.post(c, "auth/oidc/test", {"issuer": idp.ISSUER}, csrf)
        self.assertIs(call.call_args.args[2], call.call_args.args[0].test_slots)

    def test_an_address_with_a_name_and_password_is_refused(self):
        for issuer in ("https://user:password@idp.example.test", "https://user@idp.example.test"):
            with self.subTest(issuer=issuer), self.assertRaises(ValueError):
                actions.SETTINGS["auth_oidc_issuer"].check(issuer, None)


class Linking(Base):
    """A signed-in account adds its own sign-in at the provider."""
    def setUp(self):
        super().setUp()
        self.configure(group_map=[{"group": "team", "grant": "project:demo:editor"}])

    def ann_browser(self):
        c = self.browser()
        return c, self.signed_in(c).json()["csrf_token"]

    def begin_link(self, c, csrf):
        return self.post(c, "account/provider/link", {}, csrf)

    def link(self, c, csrf, **claims):
        r = self.begin_link(c, csrf)
        self.assertEqual(r.status_code, 200, r.text)
        url = r.json()["url"]
        self.assertIn("prompt=login", url)
        return self.callback(c, self.answer(url, **{"sub": "ann-at-provider", "groups": ["team"],
                                                    "auth_time": int(self.clock().timestamp())} | claims))

    def refused_link(self, r, code):
        self.assertEqual((r.status_code, r.headers.get("location")), (303, f"/account?error={code}"), r.text)

    def linked(self):
        return [(r["user_id"], r["sub"]) for r in self.rows("SELECT * FROM identities")]

    def test_linked_audited_told_and_the_other_sessions_end(self):
        other, _ = self.ann_browser()
        c, csrf = self.ann_browser()
        self.alerts.clear()
        r = self.link(c, csrf)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/account"), r.text)
        self.assertEqual(self.linked(), [(self.ann, "ann-at-provider")])
        self.assertEqual(self.audit("auth.oidc_link")[-1]["user_id"], self.ann)
        self.assertIn("linked", " ".join(s for s, _ in self.alerts))
        self.assertIsNone(self.me(other)["user"])
        self.assertIsNotNone(self.me(c)["user"])
        self.assertIn(("project", self.project, "editor", "oidc:team"), self.grants("ann"))
        view = c.get("/api/v1/account", headers=SAME).json()["provider"]
        self.assertEqual((view["linked"], view["only"]), (True, False))
        # the next sign-in through the provider is ann, not a second account
        self.assertEqual(self.login_oidc(self.browser(), sub="ann-at-provider", groups=["team"])
                         .headers["location"], "/")
        self.assertEqual(self.linked(), [(self.ann, "ann-at-provider")])
        self.assertEqual(self.begin_link(c, self.me(c)["csrf_token"]).status_code, 409)

    def test_an_identity_with_an_account_is_never_moved(self):
        self.login_oidc(self.browser(), sub="ann-at-provider", groups=[], preferred_username="ann")
        was = self.linked()
        c, csrf = self.ann_browser()
        self.refused_link(self.link(c, csrf), "oidc_in_use")
        self.assertEqual(self.linked(), was)
        self.assertEqual(self.audit("auth.oidc_refused")[-1]["code"], "oidc_in_use")

    def test_needs_a_fresh_confirmation_and_a_fresh_sign_in_there(self):
        c, csrf = self.ann_browser()
        self.conn.execute("UPDATE auth_sessions SET authenticated_at=NULL")
        self.conn.commit()
        r = self.begin_link(c, csrf)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "step_up_required"), r.text)
        c, csrf = self.ann_browser()
        for claims in ({"auth_time": None}, {"auth_time": int(self.clock().timestamp()) - 3600}):
            with self.subTest(claims=claims):
                self.refused_link(self.link(c, csrf, **claims), "oidc_not_fresh")
        self.assertEqual(self.linked(), [])

    def test_the_answer_of_another_session_or_after_sign_out_links_nothing(self):
        c, csrf = self.ann_browser()
        params = self.answer(self.begin_link(c, csrf).json()["url"], sub="ann-at-provider")
        other, _ = self.ann_browser()
        r = self.callback(other, params)
        self.assertIn("error=oidc_expired", r.headers["location"])
        self.post(c, "auth/logout", {}, csrf)
        r = self.callback(c, params)
        self.assertIn("error=oidc_expired", r.headers["location"])
        self.assertEqual(self.linked(), [])

    def test_no_way_around_single_sign_on_only(self):
        c, csrf = self.ann_browser()
        params = self.answer(self.begin_link(c, csrf).json()["url"], sub="ann-at-provider",
                             auth_time=int(self.clock().timestamp()))
        store.put_setting(self.conn, "auth_sign_in_ways", "sso", "cli")
        self.conn.commit()
        self.assertIn("error=oidc_expired", self.callback(c, params).headers["location"])
        self.assertEqual(self.begin_link(c, csrf).status_code, 409)
        self.assertEqual(self.linked(), [])
        with self.assertRaises(actions.SsoOnly):
            actions.perform(self.conn, "auth.oidc_link",
                            {"user_id": self.ann, "issuer": idp.ISSUER, "subject": "s", "session_sha256": "a" * 64},
                            actor=f"user:{self.ann}", via="dashboard")

    def test_the_linking_session_is_no_proof_for_the_lock(self):
        c, csrf = self.ann_browser()
        self.link(c, csrf)
        csrf = self.me(c)["csrf_token"]
        r = self.save(c, csrf, sign_in_ways="sso")
        self.assertEqual((r.status_code, self.ways()), (422, "all"), r.text)
        self.assertIn("sign in through", r.text)

    def test_unlink_takes_the_group_roles_but_never_the_last_way_in(self):
        c, csrf = self.ann_browser()
        self.link(c, csrf)
        csrf = self.me(c)["csrf_token"]
        r = self.post(c, "account/provider/unlink", {}, csrf)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["provider"]["linked"])
        self.assertEqual(self.linked(), [])
        self.assertEqual(self.grants("ann"), [("owner", None, None, "manual")])
        self.assertEqual(len(self.audit("auth.oidc_unlink")), 1)
        # an account that only the provider signs in keeps it
        b = self.browser()
        self.login_oidc(b, groups=[], sub="user-2", auth_time=int(self.clock().timestamp()))
        r = self.post(b, "account/provider/unlink", {}, self.me(b)["csrf_token"])
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "last_way_in"), r.text)
        self.assertEqual([sub for _, sub in self.linked()], ["user-2"])

    def test_only_ones_own_account(self):
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "auth.oidc_unlink", {"user_id": self.ann + 1, "session_sha256": "a" * 64},
                            actor=f"user:{self.ann}", via="dashboard")


class NoRole(Base):
    """Every endpoint above signed_in refuses a person nobody has given a role. A new signed_in one is listed here."""
    OWN_ACCOUNT = {"auth_logout", "account_time_zone", "account_overview", "account_passkeys",
                   "account_passkey_rename", "account_passkey_remove", "account_password", "account_app_begin",
                   "account_app_confirm", "account_recovery_codes_begin", "account_recovery_codes_confirm",
                   "account_session_end", "account_sessions_end_others", "account_device_forget",
                   "account_devices_forget_all", "account_provider_link", "account_provider_unlink",
                   "auth_passkey_register_begin", "auth_passkey_register_finish",
                   "auth_passkey_confirm", "auth_stepup_factor", "auth_stepup_oidc_begin",
                   "auth_stepup_passkey_begin", "auth_stepup_passkey_finish"}

    def test_every_endpoint(self):
        session = [e for e in routes.ENDPOINTS if e.access == "session"]
        self.assertEqual({e.name for e in session if e.role == "signed_in"}, self.OWN_ACCOUNT)
        c, csrf = self.sso_browser()
        above: list[Any] = [e for e in session if e.role != "signed_in"]
        self.assertGreaterEqual(len(above), 7)
        before = self.rows("SELECT COUNT(*) FROM audit_log")[0][0]
        for e in above:
            with self.subTest(e.name):
                if e.method == "GET":
                    r = c.get(e.path, headers=SAME)
                else:
                    r = self.post(c, e.path.removeprefix("/api/v1/"), {}, csrf)
                self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "forbidden"), f"{e.path} {r.text}")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_log")[0][0], before)


if __name__ == "__main__":
    unittest.main()
