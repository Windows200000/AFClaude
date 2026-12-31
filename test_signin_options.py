"""The sign-in options of D-622: "single sign-on only" with its lock and the server's way back, the grant for all
projects, the provider test, and that a person without a role gets nothing. The provider is test_oidc's."""
from __future__ import annotations

import contextlib
import io
import os
import sys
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
    from dashboard import login, routes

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
                self.configure()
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
        with self.assertRaises(actions.LastWayIn):
            actions.perform(self.conn, "auth.reset_user", {"user_id": alice}, actor=f"user:{self.ann}",
                            via="dashboard")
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


class NoRole(Base):
    """Every endpoint above signed_in refuses a person nobody has given a role. A new signed_in one is listed here."""
    OWN_ACCOUNT = {"auth_logout", "account_time_zone", "account_overview", "account_passkeys",
                   "account_passkey_rename", "account_passkey_remove", "account_password", "account_app_begin",
                   "account_app_confirm", "account_recovery_codes_begin", "account_recovery_codes_confirm",
                   "account_session_end", "account_sessions_end_others", "account_device_forget",
                   "account_devices_forget_all", "auth_passkey_register_begin", "auth_passkey_register_finish",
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
