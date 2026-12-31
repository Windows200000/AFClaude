"""Tests of the sign-in through an OIDC provider (dashboard/oidc_login.py, phase 6b P5): the flow and its single
use, the group map, refusals, the settings and their secret. The provider is test_oidc's, in process; the app and
its harness are test_dashboard_login's."""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlencode

import testenv  # noqa: E402,F401  (temp DB first)
import actions
import masterkey
import store
import test_dashboard_login as tl
import test_dashboard_passkey as dp

SKIP = tl.SKIP
if not SKIP:
    import httpx2

    import permissions
    import test_oidc as idp
    from dashboard import credentials, oidc_login
    from dashboard.app import create_app

SECRET_FIELD = "client_secret"


@unittest.skipIf(bool(SKIP), SKIP)
class Base(tl.Case):
    """ann is an owner and has set the provider up, with admins as owners."""
    def setUp(self):
        self.provider = idp.FakeProvider()
        super().setUp()
        actions.perform(self.conn, "grant.set", {"user_id": self.ann, "scope": "owner"}, actor="cli", via="cli")
        self.project = store.add_project(self.conn, "demo")["id"]
        self.configure()

    def new_app(self):
        return create_app(tl.PUBLIC, self.dist, tl.sessions.SessionStore(self.db), db_path=self.db,
                          oidc_transport=self.provider.transport())

    def configure(self, enabled=True, group_map=None, issuer=None, secret=None, actor=None, via="dashboard"):
        values = {"auth_oidc_enabled": enabled, "auth_oidc_issuer": issuer or idp.ISSUER,
                  "auth_oidc_client_id": idp.CLIENT_ID,
                  "auth_oidc_group_map": [{"group": "afclaude-admins", "grant": "owner"}]
                  if group_map is None else group_map}
        sealed = masterkey.seal(masterkey.OIDC_SECRET_PURPOSE, (secret or idp.SECRET).encode())
        return actions.perform(self.conn, "auth.oidc_configure", {"values": values, "client_secret": sealed},
                               actor=actor or f"user:{self.ann}", via=via)

    def begin(self, c, return_to="/"):
        r = self.post(c, "auth/oidc/begin", {"return_to": return_to})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["url"]

    def answer(self, url, **claims):
        now = int(self.clock().timestamp())
        return self.provider.authorize(url, **{"exp": now + 300, "iat": now, "auth_time": now - 5} | claims)

    def callback(self, c, params):
        return c.get(f"{oidc_login.CALLBACK_PATH}?{urlencode(params)}", follow_redirects=False,
                     headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})

    def login_oidc(self, c, return_to="/", **claims):
        return self.callback(c, self.answer(self.begin(c, return_to), **claims))

    def refused(self, r, code):
        self.assertEqual((r.status_code, r.headers.get("location")), (303, f"/login?error={code}"), r.text)
        self.assertNotIn(tl.SESSION, r.headers.get("set-cookie", ""))

    def rows(self, sql, *args):
        return self.conn.execute(sql, args).fetchall()

    def audit(self, action):
        return [json.loads(r["after"] or "null") for r in
                self.rows("SELECT after FROM audit_log WHERE action=? ORDER BY id", action)]

    def grants(self, username):
        return sorted((r["scope"], r["project_id"], r["level"], r["source"]) for r in self.rows(
            "SELECT g.* FROM grants g JOIN person_logins p ON p.user_id=g.user_id WHERE p.username=?", username))


class SignIn(Base):
    def test_first_sign_in_makes_the_user_with_the_groups_roles(self):
        c = self.browser()
        r = self.login_oidc(c, "/queue")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/queue"), r.text)
        self.assertIn(tl.SESSION, r.headers["set-cookie"])
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertIsNotNone(self.me(c)["user"])
        self.assertEqual(self.grants("alice"), [("owner", None, None, "oidc:afclaude-admins")])
        sid = self.rows("SELECT oidc_sid, factors FROM auth_sessions")[0]
        self.assertEqual(sid["oidc_sid"], "sid-1")
        self.assertIn("oidc", sid["factors"])
        self.assertEqual(len(self.rows("SELECT * FROM identities WHERE sub='user-1'")), 1)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM oidc_flows WHERE used_at IS NULL")[0][0], 0)
        for action in ("auth.oidc_configure", "auth.oidc_claim_flow", "auth.oidc_identity"):
            self.assertEqual(len(self.audit(action)), 1, action)
        self.assertEqual(self.audit("auth.oidc_begin"), [])     # anyone can begin; the audit log is never pruned
        self.assertTrue(any("owner" in (s + b).lower() for s, b in self.alerts), self.alerts)
        # the second time: the same user, no second alert about a new owner
        self.alerts.clear()
        r = self.login_oidc(self.browser())
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(len(self.rows("SELECT * FROM person_logins WHERE username LIKE 'alice%'")), 1)
        self.assertEqual(self.alerts, [])

    def test_an_email_or_name_never_links_to_an_existing_account(self):
        r = self.login_oidc(self.browser(), preferred_username="ann", email="ann@example.test", sub="other")
        self.assertEqual(r.headers["location"], "/", r.text)
        uid = self.rows("SELECT user_id FROM identities")[0][0]
        self.assertNotEqual(uid, self.ann)
        self.assertEqual(len(self.rows("SELECT * FROM person_logins WHERE username='ann-2'")), 1)

    def test_a_login_without_a_matching_group_has_no_access(self):
        c = self.browser()
        r = self.login_oidc(c, groups=["team-x"])
        self.assertEqual(r.headers["location"], "/", r.text)
        self.assertIsNotNone(self.me(c)["user"])
        self.assertEqual(self.grants("alice"), [])
        self.assertEqual(c.get("/api/v1/auth/oidc/settings",
                               headers={"Sec-Fetch-Site": "same-origin"}).status_code, 403)

    def test_the_grants_follow_the_groups_at_every_sign_in(self):
        self.configure(group_map=[{"group": "afclaude-admins", "grant": "owner"},
                                  {"group": "team-x", "grant": "project:demo:editor"}])
        self.login_oidc(self.browser())
        self.assertEqual([g[0] for g in self.grants("alice")], ["owner", "project"])
        self.login_oidc(self.browser(), groups=["team-x"])
        self.assertEqual(self.grants("alice"), [("project", self.project, "editor", "oidc:team-x")])

    def test_groups_from_userinfo_when_the_id_token_has_none(self):
        self.provider.userinfo_claims = {"groups": ["afclaude-admins"]}
        r = self.login_oidc(self.browser(), groups=None)
        self.assertEqual(r.headers["location"], "/", r.text)
        self.assertEqual(self.grants("alice"), [("owner", None, None, "oidc:afclaude-admins")])

    def test_no_groups_anywhere_is_refused_and_leaves_nothing(self):
        self.refused(self.login_oidc(self.browser(), groups=None), "oidc_groups")
        self.assertEqual(self.rows("SELECT * FROM identities"), [])
        self.assertEqual(self.rows("SELECT * FROM auth_sessions"), [])

    def test_no_owner_yet_means_no_sign_in_through_the_provider(self):
        url = self.begin(c := self.browser())
        self.conn.execute("DELETE FROM grants")
        self.conn.commit()
        self.refused(self.callback(c, self.answer(url)), "oidc_setup")
        self.assertEqual(self.rows("SELECT * FROM grants"), [])
        self.assertEqual(self.rows("SELECT * FROM identities"), [])
        self.assertEqual(self.post(self.browser(), "auth/oidc/begin", {}).status_code, 409)

    def test_a_revoked_user_stays_out(self):
        self.login_oidc(self.browser(), groups=["team-x"])
        uid = self.rows("SELECT user_id FROM identities")[0][0]
        actions.perform(self.conn, "user.revoke", {"user_id": uid}, actor="cli", via="cli")
        self.refused(self.login_oidc(self.browser()), "oidc_revoked")
        self.assertEqual(self.grants("alice"), [])

    def test_reset_auth_removes_the_identity_links(self):
        self.login_oidc(self.browser(), groups=["team-x"])
        uid = self.rows("SELECT user_id FROM identities")[0][0]
        actions.perform(self.conn, "auth.clear_factors", {"user_id": uid}, actor="cli", via="cli")
        self.assertEqual(self.rows("SELECT * FROM identities"), [])


    def test_only_an_authentication_during_the_flow_opens_the_step_up_window(self):
        now = int(self.clock().timestamp())
        for auth_time, opened in ((now - 5, False), (None, False), (now, True)):
            with self.subTest(auth_time=auth_time):
                c = self.browser()
                self.assertEqual(self.login_oidc(c, auth_time=auth_time).headers["location"], "/")
                at = self.rows("SELECT authenticated_at FROM auth_sessions ORDER BY id DESC LIMIT 1")[0][0]
                self.assertEqual(at is not None, opened)
                r = self.post(c, "auth/oidc/settings", {"label": "x"}, self.me(c)["csrf_token"])
                self.assertEqual(r.status_code, 200 if opened else 403, r.text)
                if not opened:
                    self.assertEqual(r.json()["error"]["code"], "step_up_required")


    def test_a_revoked_users_reset_does_not_let_them_back_in(self):
        self.login_oidc(self.browser(), groups=["team-x"])
        uid = self.rows("SELECT user_id FROM identities")[0][0]
        actions.perform(self.conn, "user.revoke", {"user_id": uid}, actor="cli", via="cli")
        actions.perform(self.conn, "auth.clear_factors", {"user_id": uid}, actor="cli", via="cli")
        self.refused(self.login_oidc(self.browser()), "oidc_revoked")
        self.assertEqual(len(self.rows("SELECT * FROM identities")), 1)

    def test_a_groups_role_ends_with_its_map_entry_its_provider_or_the_switch(self):
        admins = {"group": "afclaude-admins", "grant": "owner"}
        team = {"group": "team-x", "grant": "project:demo:editor"}
        both = {"groups": ["afclaude-admins", "team-x"]}
        editor = ("project", self.project, "editor", "oidc:team-x")
        for change, left in (({"group_map": [team]}, [editor]),
                             ({"group_map": [admins, team | {"grant": "project:demo:viewer"}]},
                              # a lower level takes effect in the same row
                              [("owner", None, None, "oidc:afclaude-admins"),
                               ("project", self.project, "viewer", "oidc:team-x")]),
                             ({"group_map": [admins, team], "issuer": "https://other.example.test"}, []),
                             ({"group_map": [admins, team], "enabled": False}, [])):
            with self.subTest(change=change):
                self.configure(group_map=[admins, team])
                c = self.browser()
                self.assertEqual(self.login_oidc(c, **both).headers["location"], "/")
                self.assertEqual(len(self.grants("alice")), 2)
                self.configure(**change)
                self.assertEqual(self.grants("alice"), left)
                last = self.audit("auth.oidc_configure")[-1]
                self.assertEqual(len(last.get("grants_removed", [])), 2 - len(left))
                self.assertEqual(len(last.get("grants_lowered", [])), int("viewer" in str(left)))
        self.assertEqual(self.grants("ann"), [("owner", None, None, "manual")])


class Refusals(Base):
    def test_a_state_works_once_and_only_in_its_browser(self):
        c = self.browser()
        params = self.answer(self.begin(c))
        other = self.browser()
        self.me(other)
        self.refused(self.callback(other, params), "oidc_expired")
        self.assertEqual(self.callback(c, params).headers["location"], "/")
        self.refused(self.callback(c, params), "oidc_expired")
        self.refused(self.callback(c, {"code": "x"}), "oidc_expired")
        self.refused(self.callback(c, {"code": "x", "state": "nobody"}), "oidc_expired")

    def test_an_old_flow_has_expired(self):
        c = self.browser()
        params = self.answer(self.begin(c))
        self.clock.advance(minutes=11)
        self.refused(self.callback(c, params), "oidc_expired")

    def test_a_browser_without_a_pre_session_is_neither_counted_nor_recorded(self):
        self.refused(self.callback(self.browser(), {"code": "x", "state": "y"}), "oidc_expired")
        self.assertEqual(self.audit("auth.oidc_refused"), [])
        self.assertEqual(self.rows("SELECT * FROM auth_failures"), [])

    def test_two_callbacks_on_one_flow_have_one_winner(self):
        c = self.browser()
        params = self.answer(self.begin(c))
        results, go = [], threading.Barrier(2)

        def run():
            other = self.browser()
            other.cookies = c.cookies
            go.wait()
            results.append(self.callback(other, params).headers["location"])
        threads = [threading.Thread(target=run) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(results), ["/", "/login?error=oidc_expired"])
        self.assertEqual(len(self.rows("SELECT * FROM auth_sessions")), 1)

    def test_a_token_that_fails_a_check_is_refused_and_recorded(self):
        for claims in ({"nonce": "other"}, {"aud": "someone-else"}, {"exp": 1}, {"iss": "https://x.example.test"}):
            with self.subTest(claims=claims):
                c = self.browser()
                params = self.answer(self.begin(c), **{k: v for k, v in claims.items() if k != "nonce"})
                if "nonce" in claims:
                    self.provider.codes[params["code"]]["nonce"] = claims["nonce"]
                self.refused(self.callback(c, params), "oidc_rejected")
        self.assertEqual(self.rows("SELECT * FROM identities"), [])
        self.assertEqual(len(self.audit("auth.oidc_refused")), 4)
        self.assertTrue(self.rows("SELECT * FROM auth_failures"))

    def test_the_providers_error_text_is_never_echoed(self):
        c = self.browser()
        params = self.answer(self.begin(c))
        r = self.callback(c, {"state": params["state"], "iss": idp.ISSUER, "error": "<script>alert(1)</script>",
                              "error_description": "<b>boom</b>"})
        self.refused(r, "oidc_rejected")
        self.assertNotIn("script", r.text + r.headers["location"])
        self.assertNotIn("boom", json.dumps(self.audit("auth.oidc_refused")))

    def test_repeated_or_oversized_parameters(self):
        c = self.browser()
        self.begin(c)
        for query in ("state=a&state=b&code=c", "state=a&code=" + "x" * 5000):
            r = c.get(f"{oidc_login.CALLBACK_PATH}?{query}", follow_redirects=False)
            self.refused(r, "oidc_rejected")

    def test_head_is_not_a_callback(self):
        c = self.browser()
        params = self.answer(self.begin(c))
        self.assertEqual(c.head(f"{oidc_login.CALLBACK_PATH}?{urlencode(params)}").status_code, 405)
        self.assertEqual(self.callback(c, params).headers["location"], "/")

    def test_many_refusals_slow_the_address_down_and_alert_once(self):
        seen = []
        for _ in range(25):
            c = self.browser()
            params = self.answer(self.begin(c))
            seen.append(self.callback(c, params | {"code": "x"}).headers["location"])
        self.assertIn("/login?error=oidc_rate_limited", seen)
        self.assertEqual(len([s for s, _ in self.alerts if "provider" in s]), 1, self.alerts)

    def test_a_request_without_an_open_flow_costs_the_address_nothing(self):
        """A foreign page can send a browser here, cookie and all: that must not lock the address out."""
        c = self.browser()
        self.me(c)
        before = self.rows("SELECT COUNT(*) FROM audit_log")[0][0]
        for query in ({"code": "x", "state": "nobody"}, {"code": "x"}, {}):
            for _ in range(8):
                self.refused(self.callback(c, query), "oidc_expired")
        self.assertEqual(self.rows("SELECT * FROM auth_failures"), [])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_log")[0][0], before)

    def test_settings_saved_while_the_provider_is_asked_refuse_the_answer(self):
        real = idp.oidc.exchange_code

        def meanwhile(*args, **kwargs):
            conn = store.connect(self.db)
            try:
                actions.perform(conn, "auth.oidc_configure", {"values": {"auth_oidc_group_map": []},
                                                              "client_secret": None},
                                actor=f"user:{self.ann}", via="dashboard")
            finally:
                conn.close()
            return real(*args, **kwargs)
        with mock.patch.object(oidc_login.oidc, "exchange_code", meanwhile):
            self.refused(self.login_oidc(self.browser()), "oidc_expired")
        self.assertEqual(self.rows("SELECT * FROM identities"), [])
        self.assertEqual(self.grants("alice"), [])

    def test_the_map_follows_a_renamed_project(self):
        """A project's manager may rename it; that must not break the sign-in or the settings for everyone."""
        self.configure(group_map=[{"group": "team-x", "grant": "project:demo:editor"},
                                  {"group": "afclaude-admins", "grant": "owner"}])
        actions.perform(self.conn, "project.edit", {"project": "demo", "name": "new: name"}, actor="cli", via="cli")
        self.assertEqual(actions.get_setting(self.conn, "auth_oidc_group_map"),
                         [{"group": "team-x", "grant": "project:new: name:editor"},
                          {"group": "afclaude-admins", "grant": "owner"}])
        self.assertEqual(self.login_oidc(self.browser(), groups=["team-x"]).headers["location"], "/")
        self.assertEqual(self.grants("alice"), [("project", self.project, "editor", "oidc:team-x")])

    def test_a_project_the_map_names_is_not_deleted(self):
        self.configure(group_map=[{"group": "team-x", "grant": "project:demo:editor"}])
        gone = {"project": "demo", "reason": "made by mistake"}
        with self.assertRaisesRegex(ValueError, "group map"):
            actions.perform(self.conn, "project.delete", gone, actor="cli", via="cli")
        self.configure(group_map=[])
        actions.perform(self.conn, "project.delete", gone, actor="cli", via="cli")

    def test_return_to_is_one_of_the_dashboards_pages(self):
        for bad in ("https://evil.example.test/", "//evil.example.test", "/api/v1/me", "/queue?x=1", ""):
            r = self.post(self.browser(), "auth/oidc/begin", {"return_to": bad})
            self.assertEqual(r.status_code, 422, f"{bad!r} {r.text}")

    def test_begin_needs_the_csrf_token_and_is_rate_limited(self):
        c = self.browser()
        self.assertEqual(c.post("/api/v1/auth/oidc/begin", json={}, headers={"Origin": tl.PUBLIC}).status_code, 403)
        codes = [self.post(c, "auth/oidc/begin", {}).status_code for _ in range(oidc_login.BEGIN_PER_MINUTE + 1)]
        self.assertEqual(codes[-2:], [200, 429])
        # an earlier flow of the same browser is dropped, not piled up
        self.assertEqual(self.rows("SELECT COUNT(*) FROM oidc_flows")[0][0], 1)

    def test_switched_off(self):
        c = self.browser()
        params = self.answer(self.begin(c))
        actions.perform(self.conn, "auth.oidc_configure", {"values": {"auth_oidc_enabled": False},
                                                           "client_secret": None},
                        actor=f"user:{self.ann}", via="dashboard")
        self.refused(self.callback(c, params), "oidc_disabled")
        self.assertEqual(self.post(c, "auth/oidc/begin", {}).status_code, 409)
        r = c.get("/api/v1/auth/oidc", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.json()["enabled"], False)


class Unreachable(Base):
    def test_a_provider_that_is_down_is_a_clear_refusal(self):
        self.provider.down = True
        r = self.post(self.browser(), "auth/oidc/begin", {})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (503, "unavailable"), r.text)

    def test_down_at_the_callback(self):
        c = self.browser()
        params = self.answer(self.begin(c))
        self.provider.down = True
        self.refused(self.callback(c, params), "oidc_provider")

    def test_an_outage_does_not_lock_the_address_out_and_alerts_once(self):
        for _ in range(3):
            self.provider.down = False
            c = self.browser()
            params = self.answer(self.begin(c))
            self.provider.down = True
            self.refused(self.callback(c, params), "oidc_provider")
        self.assertEqual(self.rows("SELECT * FROM auth_failures"), [])
        self.assertEqual(len(self.audit("auth.oidc_refused")), 3)
        self.assertEqual(len([s for s, _ in self.alerts if "answer" in s]), 1, self.alerts)

    def test_a_timeout_is_a_refusal(self):
        def hang(request):
            raise httpx2.ReadTimeout("no answer", request=request)
        app = create_app(tl.PUBLIC, self.dist, tl.sessions.SessionStore(self.db), db_path=self.db,
                         oidc_transport=httpx2.MockTransport(hang))
        r = self.post(self.browser(app=app), "auth/oidc/begin", {})
        self.assertEqual(r.status_code, 503, r.text)

    def test_past_the_slots_the_provider_is_busy_without_a_call(self):
        service = oidc_login.OidcService(self.provider.transport())
        for _ in range(oidc_login.PROVIDER_SLOTS):
            service.slots.acquire()
        import asyncio
        with self.assertRaises(idp.oidc.OidcError), mock.patch.object(oidc_login, "SLOT_WAIT_S", 0.1):
            asyncio.run(service.call(lambda: self.fail("called")))

        async def freed():
            asyncio.get_running_loop().call_later(0.1, service.slots.release)
            return await service.call(lambda: "done")
        self.assertEqual(asyncio.run(freed()), "done")


class BackChannelLogout(Base):
    """POST /auth/oidc/backchannel-logout (P6, §3.7): the provider says who signed out there."""

    def token(self, sign=None, **over):
        self.jtis = getattr(self, "jtis", 0) + 1
        now = int(self.clock().timestamp())
        c = {"iss": idp.ISSUER, "aud": idp.CLIENT_ID, "iat": now, "exp": now + 120, "jti": f"j-{self.jtis}",
             "events": {idp.oidc.LOGOUT_EVENT: {}}}
        c.update(over)
        return self.provider.sign({k: v for k, v in c.items() if v is not None}, **(sign or {}))

    def logout(self, token=None, c=None, **claims):
        """As the provider calls: no cookie, no CSRF token, no Origin."""
        c = c or self.browser("198.51.100.7")
        r = c.post(oidc_login.LOGOUT_PATH, data={"logout_token": token or self.token(**claims)})
        self.assertEqual(r.content, b"")
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", r.headers)
        return r

    def three_sign_ins(self):
        """alice twice (two provider sessions), bob once, and ann with her password."""
        browsers = []
        for claims in ({"sid": "sid-1"}, {"sid": "sid-2"},
                       {"sub": "user-2", "sid": "sid-3", "preferred_username": "bob"}):
            c = self.browser()
            self.assertEqual(self.login_oidc(c, **claims).headers["location"], "/")
            browsers.append(c)
        c = self.browser()
        self.signed_in(c)
        return [*browsers, c]

    def signed(self, browsers):
        return [self.me(c)["user"] is not None for c in browsers]

    def test_a_sid_ends_that_session_and_no_other(self):
        browsers = self.three_sign_ins()
        self.assertEqual(self.logout(sid="sid-1", sub="user-1").status_code, 200)
        self.assertEqual(self.signed(browsers), [False, True, True, True])
        rows = self.rows("SELECT oidc_sid, end_reason FROM auth_sessions WHERE ended_at IS NOT NULL")
        self.assertEqual([tuple(r) for r in rows], [("sid-1", "revoked")])
        self.assertEqual([a["by"] for a in self.audit("auth.oidc_backchannel_logout")], ["sid"])
        dump = "".join(str(tuple(r)) for r in self.rows(
            "SELECT * FROM audit_log WHERE action='auth.oidc_backchannel_logout'"))
        self.assertNotIn("sid-1", dump)
        self.assertNotIn("j-1", dump)

    def test_a_subject_ends_every_session_of_that_person_only(self):
        browsers = self.three_sign_ins()
        self.assertEqual(self.logout(sub="user-1").status_code, 200)
        self.assertEqual(self.signed(browsers), [False, False, True, True])
        self.assertEqual([a["by"] for a in self.audit("auth.oidc_backchannel_logout")], ["sub"])

    def test_a_subject_leaves_that_persons_own_password_session_and_device(self):
        c = self.browser()
        self.login_oidc(c)
        alice = self.rows("SELECT user_id FROM identities")[0][0]
        actions.perform(self.conn, "auth.session_login",
                        {"user_id": alice, "id_sha256": "a" * 64, "csrf_sha256": "b" * 64,
                         "factors": ["password", "totp"]}, actor=f"user:{alice}", via="dashboard")
        self.conn.execute("INSERT INTO remembered_devices(user_id, token_sha256, created_at, expires_at) "
                          "VALUES (?, ?, ?, ?)", (alice, "c" * 64, "2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z"))
        self.conn.commit()
        self.assertEqual(self.logout(sub="user-1").status_code, 200)
        self.assertIsNone(self.me(c)["user"])
        left = self.rows("SELECT id_sha256 FROM auth_sessions WHERE ended_at IS NULL AND user_id=?", alice)
        self.assertEqual([r[0] for r in left], ["a" * 64])
        self.assertIsNone(self.rows("SELECT revoked_at FROM remembered_devices")[0][0])

    def test_a_logout_that_overtakes_the_sign_in_wins(self):
        """The logout is handled after the ID token was issued and before its session is there."""
        real = idp.oidc.validate_id_token
        for claims, over in (({"sid": "sid-1", "sub": "user-1"}, {}), ({"sub": "user-1"}, {}),
                             ({"sid": "sid-1"}, {"iat": int(self.clock().timestamp()) + 1})):
            def overtaken(*args, **kwargs):
                out = real(*args, **kwargs)
                late.append(self.logout(**claims, **over).status_code)
                return out
            late: list = []
            c = self.browser()
            with self.subTest(claims=claims), mock.patch.object(idp.oidc, "validate_id_token", overtaken):
                self.refused(self.login_oidc(c), "oidc_expired")
                self.assertEqual(late, [200])
                self.assertIsNone(self.me(c)["user"])
        self.assertEqual({a["reason"] for a in self.audit("auth.oidc_refused")}, {"signed_out_meanwhile"})
        self.assertEqual(self.rows("SELECT * FROM auth_failures"), [])
        self.assertEqual(self.login_oidc(self.browser(), sub="user-2", sid="sid-2").headers["location"], "/")
        self.clock.advance(minutes=1)                       # and signing in again afterwards works
        self.assertEqual(self.login_oidc(self.browser()).headers["location"], "/")

    def test_the_same_names_at_another_provider_are_someone_else(self):
        c = self.browser()
        self.login_oidc(c)
        self.conn.execute("UPDATE identities SET issuer='https://other.example'")
        self.conn.commit()
        for claims in ({"sid": "sid-1"}, {"sub": "user-1"}):
            self.assertEqual(self.logout(**claims).status_code, 200)
        self.assertIsNotNone(self.me(c)["user"])

    def test_a_logout_that_failed_half_way_can_be_sent_again(self):
        """The jti is taken only together with the sessions' end."""
        c, token = self.browser(), self.token(sid="sid-1")
        self.login_oidc(c)
        with mock.patch.object(actions.store, "end_auth_session", side_effect=RuntimeError("x")), \
                self.assertLogs("afclaude.web", "ERROR"):
            self.assertEqual(self.logout(token).status_code, 400)
        self.assertIsNotNone(self.me(c)["user"])
        self.assertEqual(self.logout(token).status_code, 200)
        self.assertIsNone(self.me(c)["user"])

    def test_a_browser_cannot_use_it_and_no_other_write_takes_a_form(self):
        c = self.browser()
        with mock.patch.object(oidc_login, "backchannel_logout", side_effect=AssertionError("called")):
            self.assertEqual(c.get(oidc_login.LOGOUT_PATH, params={"logout_token": self.token(sid="sid-1")}).text,
                             c.get("/login").text)              # only the app's page, as for any path
            for method in ("PUT", "DELETE"):
                self.assertEqual(c.request(method, oidc_login.LOGOUT_PATH).status_code, 405, method)
        self.assertEqual(c.post(oidc_login.CALLBACK_PATH, data={"state": "x"}).status_code, 405)
        r = c.post("/api/v1/auth/oidc/begin", data={"return_to": "/"})
        self.assertIn(r.status_code, (400, 403, 415))

    def test_nobody_known_is_done_and_changes_nothing(self):
        browsers = self.three_sign_ins()
        for claims in ({"sid": "sid-9"}, {"sub": "nobody"}):
            self.assertEqual(self.logout(**claims).status_code, 200, claims)
        self.assertEqual(self.signed(browsers), [True] * 4)
        self.assertEqual(self.audit("auth.oidc_backchannel_logout"), [])

    def test_a_token_works_once_even_after_a_restart(self):
        c = self.browser()
        self.login_oidc(c)
        token = self.token(sub="user-1")
        self.assertEqual(self.logout(token).status_code, 200)
        self.clock.advance(minutes=0.1)
        again = self.browser()
        self.login_oidc(again)
        with self.assertLogs("dashboard", "WARNING") as logs:
            self.assertEqual(self.logout(token).status_code, 400)
        self.assertNotIn(token, "\n".join(logs.output))
        self.app = self.new_app()
        self.assertEqual(self.logout(token).status_code, 400)
        again = self.browser()
        self.login_oidc(again)
        self.assertEqual(self.logout(token).status_code, 400)
        self.assertIsNotNone(self.me(again)["user"])
        self.assertEqual(len(self.audit("auth.oidc_backchannel_logout")), 1)
        # after its day the jti is forgotten (the token itself is long too old by then)
        self.clock.advance(minutes=25 * 60)
        self.assertEqual(self.logout(token).status_code, 400)
        self.assertEqual(self.logout(sub="user-1").status_code, 200)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM oidc_logout_jtis")[0][0], 1)

    def test_a_bad_token_is_a_bare_400_that_writes_nothing(self):
        c = self.browser()
        self.login_oidc(c)
        before = self.rows("SELECT COUNT(*) FROM audit_log")[0][0]
        stranger = idp.ECKey.import_key(idp.kit.ec_key(), parameters={"kid": self.provider.current})
        old = int(self.clock().timestamp()) - 400
        with self.assertLogs("dashboard", "WARNING"):
            for token in (self.token(sub="user-1", nonce="n"), self.token(sub="user-1", events={}),
                          self.token(sub="user-1", iat=old), self.token(sub="user-1", aud="else"),
                          self.token(sub="user-1", iss="https://else.example.test"),
                          self.token(sub="user-1", sign={"key": stranger}), "junk"):
                self.assertEqual(self.logout(token).status_code, 400)
        self.assertIsNotNone(self.me(c)["user"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_log")[0][0], before)
        self.assertEqual(self.rows("SELECT * FROM auth_failures"), [])
        self.assertEqual(self.rows("SELECT * FROM oidc_logout_jtis"), [])
        # the provider's own signature on claims we refuse: the owner hears of it, once
        self.assertEqual(len([s for s, _ in self.alerts if "sign-out" in s]), 1, self.alerts)

    def test_other_tokens_of_the_provider_alert_nobody(self):
        self.alerts.clear()
        with self.assertLogs("dashboard", "WARNING") as logs:
            for claims in ({"aud": "another-app"}, {"events": None, "nonce": "n"}, {"events": None},
                           {"iss": "https://else.example.test"}):
                self.assertEqual(self.logout(sub="user-1", **claims).status_code, 400)
        self.assertEqual(len([x for x in logs.output if "logout_foreign" in x]), 4)
        self.assertEqual(self.alerts, [])

    def test_made_up_tokens_alert_nobody_and_fetch_the_keys_once(self):
        stranger = idp.ECKey.import_key(idp.kit.ec_key(), parameters={"kid": "zz"})
        self.alerts.clear()
        with self.assertLogs("dashboard", "WARNING"):
            for _ in range(8):
                token = self.token(sub="user-1", sign={"key": stranger, "kid": "zz"})
                self.assertEqual(self.logout(token).status_code, 400)
        self.assertLessEqual(self.provider.hits["jwks"], 2)
        self.assertEqual(self.alerts, [])

    def test_a_provider_that_is_down_is_asked_once_per_pause(self):
        calls = []

        def hang(request):
            calls.append(request.url.path)
            return httpx2.Response(503)
        self.app = create_app(tl.PUBLIC, self.dist, tl.sessions.SessionStore(self.db), db_path=self.db,
                              oidc_transport=httpx2.MockTransport(hang))
        with self.assertLogs("dashboard", "WARNING"):
            for _ in range(5):
                self.assertEqual(self.logout(sub="user-1").status_code, 400)
            self.assertEqual(len(calls), 1)
            self.clock.advance(minutes=1)
            self.assertEqual(self.logout(sub="user-1").status_code, 400)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len([s for s, _ in self.alerts if "provider" in s]), 1, self.alerts)

    def test_busy_slots_refuse_without_a_pause_or_an_alert(self):
        service = []
        real = oidc_login.OidcService.__init__

        def keep(made, *args, **kwargs):
            real(made, *args, **kwargs)
            service.append(made)
        with mock.patch.object(oidc_login.OidcService, "__init__", keep):
            self.app = self.new_app()
        self.alerts.clear()
        for _ in range(oidc_login.LOGOUT_SLOTS):
            self.assertTrue(service[0].logout_slots.acquire(blocking=False))
        with mock.patch.object(oidc_login, "SLOT_WAIT_S", 0.0), self.assertLogs("dashboard", "WARNING"):
            self.assertEqual(self.logout(sub="user-1").status_code, 400)
        service[0].logout_slots.release()
        self.assertEqual(self.logout(sub="user-1").status_code, 200)        # no pause follows
        self.assertEqual(self.alerts, [])

    def test_switched_off(self):
        c = self.browser()
        self.login_oidc(c)
        for values in ({"auth_oidc_backchannel_logout": False},
                       {"auth_oidc_backchannel_logout": True, "auth_oidc_enabled": False}):
            actions.perform(self.conn, "auth.oidc_configure", {"values": values}, actor=f"user:{self.ann}",
                            via="dashboard")
            self.app = self.new_app()
            hits = dict(self.provider.hits)
            with self.assertLogs("dashboard", "WARNING"):
                self.assertEqual(self.logout(sub="user-1").status_code, 400)
            self.assertEqual(self.provider.hits, hits)
        self.assertEqual(len(self.rows("SELECT * FROM auth_sessions WHERE ended_at IS NULL")), 1)

    def test_only_a_small_form_with_one_token(self):
        c = self.browser()
        token = self.token(sub="user-1")
        form = {"content-type": "application/x-www-form-urlencoded"}
        with self.assertLogs("dashboard", "WARNING"):
            for kw in ({"json": {"logout_token": token}}, {"data": {}}, {"data": {"logout_token": [token, token]}},
                       {"content": f"logout_token={token}".encode()},
                       {"content": b"logout_token=%s&x=%s" % (token.encode(), b"y" * 20_000), "headers": form},
                       {"content": b"logout_token=\xff", "headers": form},
                       {"content": "&".join(f"a{i}=1" for i in range(50)).encode(), "headers": form}):
                self.assertEqual(c.post(oidc_login.LOGOUT_PATH, **kw).status_code, 400, list(kw))
        self.assertEqual(self.rows("SELECT * FROM oidc_logout_jtis"), [])

    def test_the_rate_limit_is_per_address_and_locks_no_sign_in(self):
        c = self.browser()
        with self.assertLogs("dashboard", "WARNING"):
            for _ in range(oidc_login.LOGOUT_PER_MINUTE):
                self.assertEqual(c.post(oidc_login.LOGOUT_PATH, data={"logout_token": "x"}).status_code, 400)
            r = c.post(oidc_login.LOGOUT_PATH, data={"logout_token": "x"})
        self.assertEqual(r.status_code, 429, r.text)
        self.assertGreater(int(r.headers["retry-after"]), 0)
        self.assertEqual(self.logout(sub="nobody").status_code, 200)        # another address
        self.assertEqual(self.login_oidc(c).headers["location"], "/")       # the same one signs in
        self.clock.advance(minutes=2)
        self.assertEqual(self.logout(c=c, sub="nobody").status_code, 200)

    def test_our_own_error_is_a_400_and_an_alert(self):
        with mock.patch.object(idp.oidc, "validate_logout_token", side_effect=RuntimeError("boom")):
            with self.assertLogs("afclaude.web", "ERROR"):
                r = self.logout(sub="user-1")
        self.assertEqual(r.status_code, 400)
        self.assertIsNone(r.headers.get("location"))
        self.assertEqual(len([s for s, _ in self.alerts if "sign-out" in s]), 1, self.alerts)

    def test_the_settings_say_whether_the_provider_offers_it(self):
        c = self.browser()
        self.signed_in(c)

        def view():
            r = c.get("/api/v1/auth/oidc/settings", headers={"Sec-Fetch-Site": "same-origin"})
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()
        self.assertEqual((view()["backchannel_logout_supported"], view()["backchannel_logout_uri"]),
                         (True, tl.PUBLIC + oidc_login.LOGOUT_PATH))
        del self.provider.meta["backchannel_logout_supported"]
        self.clock.advance(minutes=1)
        self.app = self.new_app()
        c = self.browser()
        self.signed_in(c)
        self.assertIs(view()["backchannel_logout_supported"], False)
        self.provider.down = True
        self.app = self.new_app()
        c = self.browser()
        self.signed_in(c)
        with self.assertLogs("dashboard", "WARNING"):
            self.assertIsNone(view()["backchannel_logout_supported"])
        with self.assertNoLogs("dashboard", "WARNING"):     # not asked again at once
            self.assertIsNone(view()["backchannel_logout_supported"])

    def test_a_provider_that_hangs_does_not_hold_up_the_settings(self):
        service, asked, answer = oidc_login.OidcService(), [], threading.Event()
        self.addCleanup(answer.set)

        def hangs(issuer):
            asked.append(issuer)
            self.assertTrue(answer.wait(30))
            return mock.Mock(backchannel_logout_supported=True), None

        async def look():
            began = time.monotonic()
            self.assertEqual([await service.offers_logout("https://idp.example") for _ in range(3)], [None] * 3)
            self.assertLess(time.monotonic() - began, 5)
            answer.set()
            await asyncio.gather(*service._asking)
            return await service.offers_logout("https://idp.example")
        with mock.patch.object(oidc_login, "SETTINGS_WAIT_S", 0.2), mock.patch.object(service, "provider", hangs), \
                self.assertLogs("dashboard", "WARNING"):
            self.assertIs(asyncio.run(look()), True)
        self.assertEqual(len(asked), 2)


class PasskeyChange(Base, dp.Case):
    """A passkey change renews the own session (P3): the provider's logout (P6) still finds the new one."""
    token, logout = BackChannelLogout.token, BackChannelLogout.logout

    def test_the_renewed_session_keeps_the_providers_session_id(self):
        c = self.browser()
        r = self.login_oidc(c, auth_time=int(self.clock().timestamp()))
        self.assertEqual(r.headers["location"], "/", r.text)
        old = c.cookies[tl.SESSION]
        r = self.add(c, self.me(c)["csrf_token"], self.key())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(c.cookies[tl.SESSION], old)
        [row] = self.rows("SELECT oidc_sid FROM auth_sessions WHERE ended_at IS NULL")
        self.assertEqual(row["oidc_sid"], "sid-1")
        self.assertEqual(self.logout(sid="sid-1").status_code, 200)
        self.assertIsNone(self.me(c)["user"])


class StepUp(Base):
    """Phase 6b P7 (§3.8): "confirm it's you" at the provider, and what a provider-begun session stays."""
    token, logout = BackChannelLogout.token, BackChannelLogout.logout

    def signed_in_at_provider(self, **claims):
        c = self.browser()
        r = self.login_oidc(c, auth_time=int(self.clock().timestamp()), **claims)
        self.assertEqual(r.headers["location"], "/", r.text)
        return c

    def high_impact(self, c):
        return self.post(c, "account/app/begin", {}, self.me(c)["csrf_token"])

    def step_up_url(self, c):
        r = self.post(c, "auth/stepup/oidc/begin", {}, self.me(c)["csrf_token"])
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["url"]

    def step_up(self, c, **claims):
        url = self.step_up_url(c)
        self.clock.advance(seconds=20)                  # at the provider
        return self.callback(c, self.answer(url, **{"auth_time": int(self.clock().timestamp())} | claims))

    def stale(self, c):
        self.clock.advance(minutes=11)
        self.error(self.high_impact(c), 403, "step_up_required")

    def open_sessions(self):
        return self.rows("SELECT * FROM auth_sessions WHERE ended_at IS NULL ORDER BY id")

    def not_done(self, r, code):
        self.assertEqual((r.status_code, r.headers.get("location")), (303, f"/auth/done?error={code}"), r.text)
        self.assertNotIn(tl.SESSION, r.headers.get("set-cookie", ""))

    def test_a_person_with_the_provider_only_confirms_there(self):
        c = self.signed_in_at_provider()
        self.stale(c)
        self.assertEqual(self.high_impact(c).json()["error"]["details"], {"methods": ["oidc"], "factors": []})
        [before] = self.open_sessions()
        url = self.step_up_url(c)
        self.assertIn("prompt=login", url)
        self.assertIn("max_age=0", url)
        old = c.cookies[tl.SESSION]
        r = self.step_up(c, sid="sid-new")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/auth/done"), r.text)
        self.assertNotEqual(c.cookies[tl.SESSION], old)
        page = c.get("/auth/done", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
        self.assertEqual(page.status_code, 200, page.text)
        self.assertEqual(self.high_impact(c).status_code, 200)
        [after] = self.open_sessions()
        self.assertEqual((after["oidc_sid"], after["factors"], after["created_at"]),
                         ("sid-new", before["factors"], before["created_at"]))
        self.assertGreater(after["authenticated_at"], before["authenticated_at"])
        self.assertNotIn("sid-new", str([tuple(r) for r in self.rows("SELECT * FROM audit_log")]))
        self.assertEqual(self.logout(sid="sid-1").status_code, 200)     # the provider's old session: replaced
        self.assertIsNotNone(self.me(c)["user"])
        self.assertEqual(self.logout(sid="sid-new").status_code, 200)
        self.assertIsNone(self.me(c)["user"])

    def test_a_provider_that_ignores_max_age_is_refused(self):
        c = self.signed_in_at_provider()
        self.stale(c)
        signed_in_then = int(self.clock().timestamp()) - 11 * 60
        for auth_time in (signed_in_then, None):
            with self.subTest(auth_time=auth_time):
                self.not_done(self.step_up(c, auth_time=auth_time), "oidc_not_fresh")
                self.error(self.high_impact(c), 403, "step_up_required")
        self.assertEqual(self.audit("auth.oidc_refused")[-1]["code"], "oidc_not_fresh")
        self.assertEqual(self.rows("SELECT * FROM auth_failures"), [])      # it locks nobody's password sign-in

    def test_an_auth_time_in_the_future_is_no_proof(self):
        ms = int(self.clock().timestamp()) * 1000
        c = self.browser()
        self.assertEqual(self.login_oidc(c, auth_time=ms).headers["location"], "/")
        self.error(self.high_impact(c), 403, "step_up_required")
        self.not_done(self.step_up(c, auth_time=ms), "oidc_rejected")
        self.error(self.high_impact(c), 403, "step_up_required")

    def test_an_unexpected_failure_still_reaches_the_dialog(self):
        c = self.signed_in_at_provider()
        self.stale(c)
        with mock.patch.object(oidc_login, "_complete", side_effect=RuntimeError("boom")), \
                self.assertLogs(level="ERROR"):
            self.not_done(self.step_up(c), "oidc_failed")

    def test_a_sign_in_s_answer_confirms_nothing_for_the_old_session(self):
        """A sign-in begun from a signed-in browser is a sign-in: silent at the provider, it opens no window."""
        c = self.signed_in_at_provider()
        self.stale(c)
        self.assertEqual(self.login_oidc(c).headers["location"], "/")
        self.error(self.high_impact(c), 403, "step_up_required")

    def test_who_lost_the_group_loses_the_role_with_the_step_up(self):
        self.configure(group_map=[{"group": "admins", "grant": "owner"}])
        c = self.signed_in_at_provider(groups=["admins"])
        self.assertEqual(self.me(c)["user"]["role"], "owner")
        self.stale(c)
        self.assertEqual(self.step_up(c, groups=["others"]).headers["location"], "/auth/done")
        self.assertNotEqual(self.me(c)["user"]["role"], "owner")

    def test_another_account_at_the_provider_confirms_nothing(self):
        c = self.signed_in_at_provider()
        self.signed_in_at_provider(sub="user-2", sid="sid-2", preferred_username="bob")
        self.stale(c)
        people = self.rows("SELECT COUNT(*) FROM users")[0][0]
        for sub in ("user-2", "user-nobody-has"):
            with self.subTest(sub=sub):
                self.not_done(self.step_up(c, sub=sub), "oidc_other_account")
                self.error(self.high_impact(c), 403, "step_up_required")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], people)

    def test_another_sessions_answer_is_refused(self):
        c = self.signed_in_at_provider()
        other = self.signed_in_at_provider(sid="sid-2")
        self.stale(c)
        answer = self.answer(self.step_up_url(c), auth_time=int(self.clock().timestamp()))
        self.not_done(self.callback(other, answer), "oidc_expired")
        self.error(self.high_impact(other), 403, "step_up_required")
        self.assertEqual(self.callback(c, answer).headers["location"], "/auth/done")
        self.not_done(self.callback(c, answer), "oidc_expired")     # once

    def test_a_password_session_confirmed_at_the_provider_stays_the_persons_own(self):
        c = self.browser()
        self.signed_in(c)
        with store.transaction(self.conn):
            store.add_identity(self.conn, self.ann, idp.ISSUER, "user-1", None, None)
        self.stale(c)
        self.assertEqual(self.high_impact(c).json()["error"]["details"]["methods"], ["factor", "oidc"])
        r = self.step_up(c)
        self.assertEqual(r.headers["location"], "/auth/done", r.text)
        self.assertEqual(self.high_impact(c).status_code, 200)
        [row] = self.open_sessions()
        self.assertNotIn("oidc", row["factors"])
        self.assertIsNone(row["oidc_sid"])
        self.assertEqual(self.logout(sub="user-1").status_code, 200)
        self.assertIsNotNone(self.me(c)["user"])

    def test_confirmed_with_a_password_it_stays_the_providers(self):
        """Without a `sid` only the factors say where a session came from (D-447)."""
        c = self.signed_in_at_provider(sid=None)
        uid = self.rows("SELECT user_id FROM identities")[0][0]
        credentials.replace_totp(self.conn, uid, self.seed, self.code(-3600), now=time.time() - 3600)
        codes = credentials.new_recovery_codes(self.conn, uid)
        credentials.set_password(self.conn, uid, tl.PW)          # which ends that session
        c = self.signed_in_at_provider(sid=None)
        self.stale(c)
        r = self.post(c, "auth/stepup/factor", {"password": tl.PW, "kind": "recovery_code", "code": codes.pop()},
                      self.me(c)["csrf_token"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.logout(sub="user-1").status_code, 200)
        self.assertIsNone(self.me(c)["user"])

    def test_who_cannot_confirm_there(self):
        c = self.browser()
        self.signed_in(c)
        token = self.me(c)["csrf_token"]
        self.error(self.post(c, "auth/stepup/oidc/begin", {}, token), 409, "conflict")     # no linked account
        c = self.signed_in_at_provider()
        self.configure(enabled=False)
        self.error(self.post(c, "auth/stepup/oidc/begin", {}, self.me(c)["csrf_token"]), 409, "conflict")
        self.error(self.post(self.browser(), "auth/stepup/oidc/begin", {}), 401, "unauthenticated")


class Settings(Base):
    def save(self, c, body, token=None):
        return self.post(c, "auth/oidc/settings", body, token)

    def owner(self):
        c = self.browser()
        r = self.signed_in(c)
        return c, r.json()["csrf_token"]

    def get(self, c):
        r = c.get("/api/v1/auth/oidc/settings", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_read_and_change(self):
        c, token = self.owner()
        view = self.get(c)
        self.assertEqual((view["client_secret_set"], view["redirect_uri"]),
                         (True, tl.PUBLIC + oidc_login.CALLBACK_PATH))
        self.assertNotIn(SECRET_FIELD, view)
        self.assertTrue(all(view["docs"].values()))
        r = self.save(c, {"label": "Company login", "scopes": "openid groups"}, token)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["label"], r.json()["client_id"]), ("Company login", idp.CLIENT_ID))
        self.assertEqual(self.save(c, {"label": None}, token).json()["label"], "Single sign-on")

    def test_the_secret_is_in_no_answer_log_or_audit_row(self):
        c, token = self.owner()
        new = "another-s3cret-value"
        with self.assertLogs("dashboard", "DEBUG") as logs:
            tl.logging.getLogger("dashboard").debug("start")
            r = self.save(c, {"client_secret": new}, token)
            self.assertEqual(r.status_code, 200, r.text)
            bad = self.save(c, {"client_secret": new, "scopes": 1}, token)
            self.assertEqual(bad.status_code, 422, bad.text)
        dump = r.text + bad.text + "\n".join(logs.output) + "\n".join(
            str(tuple(row)) for table in ("audit_log", "settings", "oidc_client_secret")
            for row in self.rows(f"SELECT * FROM {table}"))
        self.assertNotIn(new, dump)
        self.assertNotIn(idp.SECRET, dump)
        sealed = store.get_oidc_client_secret(self.conn)
        self.assertEqual(masterkey.open(masterkey.OIDC_SECRET_PURPOSE, sealed), new.encode())
        self.assertFalse(self.save(c, {"enabled": False, "client_secret": None}, token).json()["client_secret_set"])

    def test_a_provider_that_fails_discovery_is_not_saved(self):
        c, token = self.owner()
        self.provider.meta["issuer"] = "https://else.example.test"
        r = self.save(c, {"enabled": True}, token)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (422, "validation"), r.text)
        self.provider.down = True
        r = self.save(c, {"issuer": "https://new.example.test", "client_secret": "x"}, token)
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self.get(c)["issuer"], idp.ISSUER)

    def test_a_role_can_be_taken_from_a_group_while_the_provider_is_down(self):
        c, token = self.owner()
        self.provider.down = True
        r = self.save(c, {"group_map": []}, token)
        self.assertEqual((r.status_code, r.json().get("group_map")), (200, []), r.text)

    def test_switching_it_off_never_shuts_every_owner_out(self):
        bob = self.person("bob")
        with store.transaction(self.conn):
            store.delete_credentials(self.conn, bob)
            for uid, sub in ((self.ann, "sub-ann"), (bob, "sub-bob")):
                store.add_identity(self.conn, uid, idp.ISSUER, sub, None, None)
        c, token = self.owner()
        [seed] = self.rows("SELECT * FROM credentials WHERE user_id=? AND kind='totp'", self.ann)
        with store.transaction(self.conn):                     # ann: a password without its second step, and the link
            self.conn.execute("DELETE FROM credentials WHERE id=?", (seed["id"],))
        self.assertEqual(actions.ways_in(self.conn, self.ann), ["oidc"])
        r = self.save(c, {"enabled": False}, token)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "last_way_in"), r.text)
        self.assertTrue(self.get(c)["enabled"])
        self.assertEqual(self.save(c, {"label": "x"}, token).status_code, 200)       # anything else still works
        with store.transaction(self.conn):
            store.put_credential(self.conn, self.ann, "totp", "x")
        self.alerts.clear()
        r = self.save(c, {"enabled": False}, token)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("1 account(s) signed in only through the provider and have no way in now: bob.",
                      str(self.alerts))

    def test_refused_values(self):
        c, token = self.owner()
        for body in ({"issuer": "http://idp.example.test"}, {"issuer": "https://other.example.test"},
                     {"scopes": "profile"}, {"group_map": [{"group": "g", "grant": "nope:editor"}]},
                     {"group_map": [{"group": "g", "grant": "admin"}]}, {"client_id": ""}):
            with self.subTest(body=body):
                if body.get("issuer", "").startswith("https"):
                    self.provider.meta.update(issuer=body["issuer"], **{
                        k: body["issuer"] + p for k, p in (("authorization_endpoint", "/a"),
                                                            ("token_endpoint", "/t"), ("jwks_uri", "/j"))})
                r = self.save(c, body, token)
                self.assertEqual(r.status_code, 422, f"{body} {r.text}")
        self.assertEqual(self.get(c)["issuer"], idp.ISSUER)

    def test_only_a_human_owner_changes_them(self):
        self.assertTrue(permissions.OIDC_CONFIG_HUMAN_ONLY)
        with self.assertRaises(actions.Forbidden):
            self.configure(actor="cli", via="cli")
        uid = self.person("bob")
        with self.assertRaises(actions.Forbidden):
            self.configure(actor=f"user:{uid}")
        with self.assertRaises((actions.Forbidden, ValueError)):
            self.set("auth_oidc_enabled", False)
        c = self.browser()
        self.me(c)
        self.assertEqual(c.get("/api/v1/auth/oidc/settings",
                               headers={"Sec-Fetch-Site": "same-origin"}).status_code, 401)

    def test_saving_needs_a_fresh_sign_in(self):
        c, token = self.owner()
        self.clock.advance(minutes=20)
        r = self.save(c, {"label": "x"}, token)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "step_up_required"), r.text)

    def test_key_rotation_reseals_the_secret(self):
        import key_rotate
        before = store.get_oidc_client_secret(self.conn)
        masterkey.forget()                  # as with the services stopped
        key_rotate.rotate(self.db, "cli")
        after = store.get_oidc_client_secret(self.conn)
        masterkey.ensure(os.path.dirname(self.db), self.conn)
        self.assertNotEqual(before, after)
        self.assertEqual(masterkey.open(masterkey.OIDC_SECRET_PURPOSE, after), idp.SECRET.encode())
        self.assertEqual(self.login_oidc(self.browser()).headers["location"], "/")


if __name__ == "__main__":
    unittest.main()
