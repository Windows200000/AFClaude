#!/usr/bin/env python3
"""Tests for the account page's endpoints (phase 6a S7b, docs/phase6a_plan.md §5; D-150, D-162, D-179) against the
app with real rows: the overview, one's own rows only, the factor changes (what they end, the rotated session, the
step-up they need) and that no secret or code reaches a log or an audit row.

Needs the venv: .venv/bin/python -m unittest test_dashboard_account
"""
import asyncio
import base64
import logging
import sqlite3
import time
import unittest
from contextlib import contextmanager
from unittest import mock

from test_dashboard_login import DEVICE, HOME, OTHER, PUBLIC, PW, PW2, SESSION, SKIP, Case

import actions
import store
if not SKIP:
    from dashboard import account, credentials, sessions
    from dashboard.auth import totp

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
PHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Version/17.0 Mobile/15E148 Safari/604.1")
# every write of the account page with a body it would accept
WRITES = {"account/password": {"current_password": PW, "new_password": PW2}, "account/app/begin": {},
          "account/app/confirm": {"code": "123456"}, "account/recovery-codes/begin": {},
          "account/recovery-codes/confirm": {"set_id": "made-up"}, "account/sessions/end": {"id": 1},
          "account/sessions/end-others": {}, "account/devices/forget": {"id": 1}, "account/devices/forget-all": {},
          "auth/stepup/factor": {"password": PW, "kind": "totp", "code": "123456"}}
STEP_UP = ("account/password", "account/app/begin", "account/app/confirm", "account/recovery-codes/begin",
           "account/recovery-codes/confirm", "account/sessions/end", "account/sessions/end-others")


@unittest.skipIf(bool(SKIP), SKIP)
class Account(Case):
    def login(self, agent=FIREFOX, name="ann", **more):
        """A signed-in browser. -> (client, its CSRF token)."""
        c = self.browser()
        c.headers["User-Agent"] = agent
        if name != "ann":
            first = self.sign_in(c, name)
            r = self.factor(c, first.json()["csrf_token"], "recovery_code", self.other_codes[name].pop())
            self.assertEqual(r.status_code, 200, r.text)
        else:
            r = self.signed_in(c, **more)
        return c, r.json()["csrf_token"]

    def other(self, name):
        """A second person, with the same authenticator seed (their sign-ins here use recovery codes)."""
        uid = self.person(name)
        credentials.replace_totp(self.conn, uid, self.seed,
                                 self.code(-3600), now=time.time() - 3600)
        self.other_codes = {name: credentials.new_recovery_codes(self.conn, uid)}
        return uid

    def overview(self, c):
        r = c.get("/api/v1/account", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def signed_in_as(self, c):
        return (self.me(c)["user"] or {}).get("id")

    def stored(self):
        """Everything a change of a factor would touch."""
        return [[tuple(r) for r in self.conn.execute(q)] for q in (
            "SELECT kind, version FROM credentials ORDER BY user_id, kind",
            "SELECT id, used_at IS NULL FROM recovery_codes ORDER BY id",
            "SELECT id, ended_at IS NULL FROM auth_sessions ORDER BY id",
            "SELECT id FROM remembered_devices ORDER BY id")]

    def step_up(self, c, token, code=None, kind="recovery_code", password=PW):
        return self.post(c, "auth/stepup/factor",
                         {"password": password, "kind": kind, "code": code or self.recovery.pop()}, token)

    def test_overview(self):
        here, _ = self.login(remember_device=True)
        self.login(PHONE)
        a = self.overview(here)
        self.assertEqual((a["name"], a["has_password"], a["codes_left"]), ("ann", True, 8))
        self.assertEqual(a["app_added_at"], store.get_credential(self.conn, self.ann, "totp")["updated_at"])
        self.assertEqual(sorted((s["label"], s["current"]) for s in a["sessions"]),
                         [("Firefox on Linux", True), ("Safari on iPhone", False)])
        self.assertEqual([d["label"] for d in a["devices"]], ["Firefox on Linux"])
        self.assertLess(a["devices"][0]["added_at"], a["devices"][0]["expires_at"])
        self.assertNotIn("Mozilla", str(a))
        with self.conn:         # someone who signs in with a passkey or the provider only
            self.conn.execute("DELETE FROM credentials WHERE user_id=? AND kind='password'", (self.ann,))
        self.assertIs(self.overview(here)["has_password"], False)

    def test_labels(self):
        for agent, label in ((None, "Unknown browser"), ("<script>", "Unknown browser"),
                             ("curl on Windows", "Unknown browser on Windows"),
                             ("Mozilla/5.0 (Windows NT 10.0) Chrome/1 Safari/1 Edg/1", "Edge on Windows"),
                             ("Mozilla/5.0 (Linux; Android 14) Chrome/1 Safari/1", "Chrome on Android"),
                             ("Mozilla/5.0 (Macintosh; Intel Mac OS X) Version/1 Safari/1", "Safari on macOS")):
            self.assertEqual(account.device_label(agent), label, agent)

    def test_only_ones_own_sessions_and_devices(self):
        bob_id = self.other("bob")
        bob, bob_token = self.login(PHONE, "bob")
        theirs = self.overview(bob)
        c, token = self.login()
        mine = self.overview(c)
        self.assertEqual((len(mine["sessions"]), mine["devices"]), (1, []))
        credentials.remember_device(self.conn, bob_id, PHONE)
        bobs_device = self.conn.execute("SELECT max(id) FROM remembered_devices").fetchone()[0]
        for path, theirs_id in (("account/sessions/end", theirs["sessions"][0]["id"]),
                                ("account/devices/forget", bobs_device)):
            answers = [self.post(c, path, {"id": i}, token) for i in (theirs_id, 999999)]
            self.error(answers[0], 404, "not_found")
            self.assertEqual(answers[0].json(), answers[1].json())
        self.assertEqual(self.post(c, "account/devices/forget-all", {}, token).json(), {"removed": 0})
        self.assertEqual(self.post(c, "account/sessions/end-others", {}, token).json(), {"removed": 0})
        self.assertEqual(self.overview(bob)["sessions"], theirs["sessions"])
        self.assertEqual(len(self.overview(bob)["devices"]), 1)

    def test_ending_sessions_and_forgetting_devices(self):
        here, token = self.login(remember_device=True)
        first, _ = self.login(remember_device=True)
        second, _ = self.login(PHONE, remember_device=True)
        a = self.overview(here)
        own = next(s["id"] for s in a["sessions"] if s["current"])
        phone = next(s["id"] for s in a["sessions"] if s["label"] == "Safari on iPhone")
        self.error(self.post(here, "account/sessions/end", {"id": own}, token), 409, "conflict")
        # ending a session needs a fresh sign-in, forgetting a device doesn't
        self.clock.advance(minutes=20)
        self.error(self.post(here, "account/sessions/end", {"id": phone}, token), 403, "step_up_required")
        r = self.step_up(here, token)
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["csrf_token"]
        self.clock.advance(minutes=9)
        self.assertEqual(self.post(here, "account/sessions/end", {"id": phone}, token).json(), {"removed": 1})
        self.assertEqual((self.signed_in_as(second), self.signed_in_as(first)), (None, self.ann))
        self.assertEqual(self.post(here, "account/sessions/end-others", {}, token).json(), {"removed": 1})
        self.assertEqual((self.signed_in_as(first), self.signed_in_as(here)), (None, self.ann))
        self.clock.advance(minutes=20)
        devices = self.overview(here)["devices"]
        self.assertEqual(len(devices), 3)
        r = self.post(here, "account/devices/forget", {"id": devices[0]["id"]}, token)
        self.assertEqual(r.json(), {"removed": 1})
        self.assertEqual(self.post(here, "account/devices/forget-all", {}, token).json(), {"removed": 2})
        self.assertEqual(self.overview(here)["devices"], [])

    def test_nobody_else_gets_in(self):
        c, token = self.login()
        before = self.stored()
        for path, body in WRITES.items():
            with self.subTest(path):
                for headers in ({}, {"X-CSRF-Token": "wrong"}):
                    r = c.post(f"/api/v1/{path}", json=body, headers={"Origin": PUBLIC, **headers})
                    self.error(r, 403, "forbidden")
                # a machine token is no sign-in here: with or without the CSRF token of a pre-session
                m = self.browser()
                bearer = {"Authorization": "Bearer afcm_1_" + "0" * 64}
                self.assertEqual(self.post(m, path, body, **bearer).status_code, 401)
                r = self.browser().post(f"/api/v1/{path}", json=body, headers={"Origin": PUBLIC, **bearer})
                self.assertIn(r.status_code, (401, 403))
                half = self.browser()
                t = self.sign_in(half).json()["csrf_token"]
                self.error(self.post(half, path, body, t), 401, "unauthenticated")
        self.error(self.browser().get("/api/v1/account", headers={"Authorization": "Bearer afcm_1_" + "0" * 64,
                                                                 "Sec-Fetch-Site": "same-origin"}),
                   401, "unauthenticated")
        after = self.stored()
        self.assertEqual(after[:2] + after[3:], before[:2] + before[3:])

    def test_step_up(self):
        c, token = self.login()
        self.assertEqual(self.post(c, "account/app/begin", {}, token).status_code, 200)     # just signed in
        self.clock.advance(minutes=11)
        before = self.stored()
        for path in STEP_UP:
            self.error(self.post(c, path, WRITES[path], token), 403, "step_up_required")
        self.assertEqual(self.stored(), before)
        old = c.cookies[SESSION]
        r = self.step_up(c, token)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual((r.json()["csrf_token"], c.cookies[SESSION]), (token, old))
        self.assertEqual(self.me(c)["csrf_token"], r.json()["csrf_token"])
        token = r.json()["csrf_token"]
        self.assertEqual(self.post(c, "account/app/begin", {}, token).status_code, 200)
        self.clock.advance(minutes=11)
        self.error(self.post(c, "account/app/begin", {}, token), 403, "step_up_required")

    def test_a_remembered_device_sign_in_opens_no_window(self):
        c, token = self.login(remember_device=True)
        self.assertEqual(self.post(c, "auth/logout", {}, token).status_code, 200)
        r = self.sign_in(c)
        self.assertTrue(r.json()["signed_in"], r.text)
        token = r.json()["csrf_token"]
        for path in STEP_UP:
            self.error(self.post(c, path, WRITES[path], token), 403, "step_up_required")
        self.assertEqual(self.step_up(c, token).status_code, 200)

    def test_step_up_refusals_count_like_the_sign_in(self):
        c, token = self.login()
        left = self.overview(c)["codes_left"]
        spare = self.recovery.pop()
        self.error(self.step_up(c, token, spare, password=PW2), 422, "validation")
        self.assertEqual(self.overview(c)["codes_left"], left)          # no code used up by a wrong password
        self.error(self.step_up(c, token, "000000x", "totp"), 422, "validation")
        key = credentials.sign_in_key(self.conn, self.ann, "ann", HOME)     # signed in from here: its own counter
        self.assertEqual(self.failures(key), 2)
        for _ in range(3):
            self.error(self.step_up(c, token, spare, password=PW2), 422, "validation")
        self.error(self.step_up(c, token, spare), 429, "rate_limited")
        # the same lockout as the sign-in's from this address; from elsewhere the name is free
        self.error(self.sign_in(self.browser()), 429, "rate_limited")
        self.assertEqual(self.sign_in(self.browser(OTHER)).status_code, 200)

    def test_a_remembered_browser_has_its_own_counter(self):
        c, token = self.login(remember_device=True)
        self.error(self.step_up(c, token, password=PW2), 422, "validation")
        self.assertEqual((self.failures(credentials.account_key("ann")),
                          self.failures(credentials.device_key(c.cookies[DEVICE]))), (0, 1))

    def test_change_password(self):
        here, token = self.login(remember_device=True)
        there, _ = self.login(PHONE)
        before = self.stored()
        e = self.error(self.post(here, "account/password", {"current_password": PW2, "new_password": PW2}, token),
                       422, "validation")
        self.assertEqual(e["details"]["field"], "current_password")
        self.assertEqual(self.failures(credentials.device_key(here.cookies[DEVICE])), 1)
        e = self.error(self.post(here, "account/password", {"current_password": PW, "new_password": "short"}, token),
                       422, "validation")
        self.assertEqual(e["details"]["field"], "new_password")
        # a long pasted one arrives whole and is refused, not cut
        for n in (129, 512):
            e = self.error(self.post(here, "account/password", {"current_password": PW, "new_password": "ab c" * 32 + "x" * (n - 128)},
                                     token), 422, "validation")
            self.assertEqual((e["message"], e["details"]["field"]),
                             ("The password can have at most 128 characters.", "new_password"))
        self.assertEqual(self.stored(), before)
        old = here.cookies[SESSION]
        r = self.post(here, "account/password", {"current_password": PW, "new_password": PW2}, token)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(here.cookies[SESSION], old)
        self.assertEqual(self.me(here)["csrf_token"], r.json()["csrf_token"])
        self.assertEqual((self.signed_in_as(here), self.signed_in_as(there)), (self.ann, None))
        a = self.overview(here)
        self.assertEqual((len(a["sessions"]), a["devices"]), (1, []))
        replay = self.browser()
        replay.cookies.set(SESSION, old, domain="afc.example.test", path="/")
        self.assertIsNone(self.me(replay)["user"])
        self.assertEqual(self.sign_in(self.browser(), password=PW).status_code, 422)
        self.assertEqual(self.sign_in(self.browser(), password=PW2).status_code, 200)

    def begin(self, c, token):
        r = self.post(c, "account/app/begin", {}, token)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["qr_svg"].startswith("data:image/svg+xml"))
        self.assertIn(r.json()["seed_base32"].rstrip("="), r.json()["provisioning_uri"])
        return base64.b32decode(r.json()["seed_base32"])

    def app_code(self, seed, offset=0):
        return totp.code_at(seed, totp.step_at(time.time() + offset))

    def confirm(self, c, token, code):
        return self.post(c, "account/app/confirm", {"code": code}, token)

    def test_replace_the_app(self):
        here, token = self.login(remember_device=True)
        there, there_token = self.login(PHONE)
        self.error(self.confirm(here, token, "123456"), 409, "conflict")             # nothing begun
        seed = self.begin(here, token)
        self.error(self.confirm(there, there_token, self.app_code(seed)), 409, "conflict")   # not their session's
        # the old app works until the new one is confirmed
        self.signed_in(self.browser(), "totp")
        before = self.stored()
        self.error(self.confirm(here, token, self.code()), 422, "validation")
        self.assertEqual(self.stored(), before)
        old = here.cookies[SESSION]
        r = self.confirm(here, token, self.app_code(seed))
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["csrf_token"]
        self.assertNotEqual(here.cookies[SESSION], old)
        self.assertEqual((self.signed_in_as(here), self.signed_in_as(there)), (self.ann, None))
        self.assertEqual(self.overview(here)["devices"], [])
        c = self.browser()
        step = self.sign_in(c).json()["csrf_token"]
        self.error(self.factor(c, step, "totp", self.code(30)), 422, "validation")
        self.assertEqual(self.factor(c, step, "totp", self.app_code(seed, 30)).status_code, 200)

    def test_a_begun_app_runs_out_and_survives_a_step_up(self):
        self.set("auth_reauth_window_min", 1)
        c, token = self.login()
        seed = self.begin(c, token)
        self.clock.advance(minutes=2)
        self.error(self.confirm(c, token, self.app_code(seed)), 403, "step_up_required")
        token = self.step_up(c, token).json()["csrf_token"]
        self.assertEqual(self.confirm(c, token, self.app_code(seed)).status_code, 200)
        self.set("auth_reauth_window_min", 60)
        c, token = self.login()
        seed = self.begin(c, token)
        self.clock.advance(seconds=account.PENDING_TTL_S + 1)
        self.error(self.confirm(c, token, self.app_code(seed)), 409, "conflict")

    def test_an_app_replaced_meanwhile_is_not_overwritten(self):
        c, token = self.login()
        seed = self.begin(c, token)
        current = self.conn.execute("SELECT id_sha256 FROM auth_sessions WHERE ended_at IS NULL").fetchone()[0]
        credentials.replace_totp(self.conn, self.ann, self.seed, self.code(30), keep=current)
        before = self.stored()
        self.error(self.confirm(c, token, self.app_code(seed)), 409, "conflict")
        self.assertEqual(self.stored(), before)

    def new_codes(self, c, token):
        """Begun, not yet confirmed. -> (the codes, the set's id)."""
        r = self.post(c, "account/recovery-codes/begin", {}, token)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["recovery_codes"], r.json()["set_id"]

    def keep_codes(self, c, token, set_id):
        return self.post(c, "account/recovery-codes/confirm", {"set_id": set_id}, token)

    def code_works(self, code):
        """Whether a sign-in takes this recovery code (it is then used up)."""
        c = self.browser()
        step = self.sign_in(c).json()["csrf_token"]
        return self.factor(c, step, "recovery_code", code).status_code == 200

    def test_new_recovery_codes(self):
        here, token = self.login(remember_device=True)
        there, _ = self.login(PHONE)
        unused, spare = self.recovery.pop(), self.recovery.pop()
        before = self.stored()
        codes, set_id = self.new_codes(here, token)
        self.assertEqual((len(codes), len(set(codes))), (10, 10))
        # nothing changed yet: a lost answer or a closed tab leaves the old codes working
        self.assertEqual(self.stored(), before)
        self.assertEqual((self.signed_in_as(there), self.me(here)["csrf_token"]), (self.ann, token))
        self.assertTrue(self.code_works(spare))
        self.assertFalse(self.code_works(codes[0]))
        old = here.cookies[SESSION]
        r = self.keep_codes(here, token, set_id)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(here.cookies[SESSION], old)
        token = r.json()["csrf_token"]
        self.assertEqual(self.me(here)["csrf_token"], token)
        self.assertEqual((self.signed_in_as(here), self.signed_in_as(there)), (self.ann, None))
        a = self.overview(here)
        self.assertEqual((a["codes_left"], a["devices"]), (10, []))
        self.assertFalse(self.code_works(unused))
        self.assertTrue(self.code_works(codes[0]))

    def test_new_codes_that_are_gone_or_not_ones_own(self):
        here, token = self.login()
        there, there_token = self.login(PHONE)
        before = self.stored()[:2]
        self.error(self.keep_codes(here, token, "made-up"), 409, "conflict")       # nothing begun
        first, first_id = self.new_codes(here, token)
        self.error(self.keep_codes(there, there_token, first_id), 409, "conflict")  # not their session's
        # asking again gives another set, and only that one can be confirmed
        second, second_id = self.new_codes(here, token)
        self.assertFalse(set(first) & set(second))
        self.error(self.keep_codes(here, token, first_id), 409, "conflict")
        self.clock.advance(seconds=account.PENDING_TTL_S + 1)
        token = self.step_up(here, token).json()["csrf_token"]
        self.error(self.keep_codes(here, token, second_id), 409, "conflict")       # run out
        self.assertEqual(self.stored()[:1], before[:1])
        self.assertEqual(self.overview(here)["codes_left"], 7)

    def test_new_codes_survive_a_step_up_and_not_a_sign_out(self):
        self.set("auth_reauth_window_min", 1)
        c, token = self.login()
        codes, set_id = self.new_codes(c, token)
        self.clock.advance(minutes=2)
        self.error(self.keep_codes(c, token, set_id), 403, "step_up_required")
        token = self.step_up(c, token).json()["csrf_token"]
        self.assertEqual(self.keep_codes(c, token, set_id).status_code, 200)
        self.assertTrue(self.code_works(codes[1]))

        self.set("auth_reauth_window_min", 60)
        holders, put = set(), account.Pending.put

        def spy(holder, session_id, pending):
            holders.add(holder)
            put(holder, session_id, pending)

        patched = mock.patch.object(account.Pending, "put", spy)
        patched.start()
        self.addCleanup(patched.stop)
        other = self.browser()
        step = self.sign_in(other).json()["csrf_token"]
        token = self.factor(other, step, "recovery_code", codes[2]).json()["csrf_token"]
        self.new_codes(other, token)
        self.post(other, "account/app/begin", {}, token)
        self.assertEqual(sum(len(h._pending) for h in holders), 3)    # c's confirmed one too
        self.assertEqual(self.post(other, "auth/logout", {}, token).status_code, 200)
        self.assertEqual(sum(len(h._pending) for h in holders), 1)

    def test_codes_replaced_meanwhile_are_not_overwritten(self):
        c, token = self.login()
        _, set_id = self.new_codes(c, token)
        current = self.conn.execute("SELECT id_sha256 FROM auth_sessions WHERE ended_at IS NULL").fetchone()[0]
        credentials.new_recovery_codes(self.conn, self.ann, keep=current)
        before = self.stored()
        self.error(self.keep_codes(c, token, set_id), 409, "conflict")
        self.assertEqual(self.stored(), before)

    def test_a_change_and_the_rotation_happen_together_or_not_at_all(self):
        self.login()
        before = self.stored()
        gone = sessions.Session("0" * 64, "tok", sessions.Principal(self.ann, "person", "owner"))
        with self.assertRaises((store.NotFound, store.InvalidTransition)):
            asyncio.run(sessions.SessionStore(self.db).rotate(
                gone, change=lambda conn: credentials.new_recovery_codes(conn, self.ann)))
        self.assertEqual(self.stored(), before)

    def test_a_lost_answer_to_a_confirmation_can_be_fetched_again(self):
        """Only the new cookie arrived: `me` gives its token, and the same request says what is true, the new ones
        are in use. Nothing is written a second time and nobody is alerted twice."""
        for what in ("app", "codes"):
            with self.subTest(what):
                c, token = self.login()
                if what == "app":
                    seed = self.begin(c, token)
                    # any code: an answer about it would be a place to guess the authenticator's codes
                    send = lambda t, code: self.confirm(c, t, code)
                    first, again = self.app_code(seed), "000000"
                else:
                    codes, first = self.new_codes(c, token)
                    send, again = lambda t, set_id: self.keep_codes(c, t, set_id), first
                self.assertEqual(send(token, first).status_code, 200)
                told, before = len(self.alerts), self.stored()[:2]
                for _ in range(2):                                      # this answer may be lost as well
                    old = c.cookies[SESSION]
                    r = send(self.me(c)["csrf_token"], again)
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertNotEqual(c.cookies[SESSION], old)
                    self.assertEqual(self.me(c)["csrf_token"], r.json()["csrf_token"])
                self.assertEqual((self.stored()[:2], len(self.alerts)), (before, told))
                if what == "codes":
                    self.error(self.keep_codes(c, r.json()["csrf_token"], "made-up"), 409, "conflict")
                    self.new_codes(c, r.json()["csrf_token"])           # another set: the one before is over
                else:
                    self.begin(c, r.json()["csrf_token"])
                    self.error(send(r.json()["csrf_token"], "000000"), 422, "validation")
                if what == "codes":
                    self.error(send(r.json()["csrf_token"], first), 409, "conflict")
                else:
                    self.recovery = credentials.new_recovery_codes(self.conn, self.ann)

    def test_a_repeated_confirmation_needs_the_window_and_runs_out(self):
        self.set("auth_reauth_window_min", 1)
        c, token = self.login()
        _, set_id = self.new_codes(c, token)
        token = self.keep_codes(c, token, set_id).json()["csrf_token"]
        self.clock.advance(minutes=2)
        self.error(self.keep_codes(c, token, set_id), 403, "step_up_required")
        self.set("auth_reauth_window_min", 60)
        self.clock.advance(seconds=account.PENDING_TTL_S)
        self.error(self.keep_codes(c, token, set_id), 409, "conflict")

    def test_a_changed_factor_raises_an_alert(self):
        c, token = self.login()
        seed = self.begin(c, token)
        self.error(self.confirm(c, token, "000000"), 422, "validation")
        self.error(self.post(c, "account/password", {"current_password": PW2, "new_password": PW2}, token),
                   422, "validation")
        _, set_id = self.new_codes(c, token)
        self.assertEqual(self.alerts, [])                               # nothing changed yet
        token = self.confirm(c, token, self.app_code(seed)).json()["csrf_token"]
        _, set_id = self.new_codes(c, token)
        token = self.keep_codes(c, token, set_id).json()["csrf_token"]
        self.post(c, "account/password", {"current_password": PW, "new_password": PW2}, token)
        self.assertEqual({subject for subject, _ in self.alerts}, {"The sign-in to the dashboard was changed"})
        for (_, body), what in zip(self.alerts, ("authenticator app", "recovery codes", "password"), strict=True):
            self.assertTrue(body.startswith(f"The {what} of the account ann changed"), body)

    def rotation_fails(self, where):
        """The change is written, then the rotation, or the commit after both, fails."""
        if where == "rotate":
            real = actions.perform

            def perform(conn, name, *a, **kw):
                if name == "auth.session_rotate":
                    raise sqlite3.OperationalError("disk I/O error")
                return real(conn, name, *a, **kw)
            return mock.patch.object(actions, "perform", perform)
        real_transaction = store.transaction

        @contextmanager
        def transaction(conn, tables=()):
            outer = not conn.in_transaction
            with real_transaction(conn, tables):
                yield conn
                if outer and conn.total_changes:
                    raise sqlite3.OperationalError("disk I/O error")
        return mock.patch.object(store, "transaction", transaction)

    def test_a_factor_change_that_fails_halfway_changes_nothing(self):
        here, token = self.login(remember_device=True)
        there, _ = self.login(PHONE)
        seed = self.begin(here, token)
        _, set_id = self.new_codes(here, token)
        before, old = self.stored(), here.cookies[SESSION]
        for where in ("rotate", "commit"):
            for path, body in (("account/password", {"current_password": PW, "new_password": PW2}),
                               ("account/app/confirm", {"code": self.app_code(seed)}),
                               ("account/recovery-codes/confirm", {"set_id": set_id})):
                with self.subTest(where=where, path=path):
                    with self.rotation_fails(where), self.assertLogs(level="ERROR"):
                        self.error(self.post(here, path, body, token), 503, "unavailable")
                    self.assertEqual(self.stored(), before)
                    self.assertEqual((here.cookies[SESSION], self.alerts), (old, []))
                    self.assertEqual((self.signed_in_as(here), self.signed_in_as(there)), (self.ann, self.ann))
        # and what was begun is still there
        self.assertEqual(self.confirm(here, token, self.app_code(seed)).status_code, 200)

    def test_a_busy_database_is_tried_again_with_the_whole_change(self):
        c, token = self.login()
        real, tries = store.transaction, []

        @contextmanager
        def busy_once(conn, tables=()):
            outer = not conn.in_transaction
            with real(conn, tables):
                yield conn
                if outer and conn.execute("SELECT 1 FROM audit_log WHERE action='auth.session_rotate'").fetchone():
                    tries.append(1)
                    if len(tries) == 1:
                        raise sqlite3.OperationalError("database is locked")

        with mock.patch.object(store, "transaction", busy_once), mock.patch.object(store, "_sleep"):
            r = self.post(c, "account/password", {"current_password": PW, "new_password": PW2}, token)
        self.assertEqual((r.status_code, len(tries)), (200, 2), r.text)
        self.assertEqual(self.sign_in(self.browser(), password=PW2).status_code, 200)

    def test_the_old_cookie_and_token_are_dead_after_each_change(self):
        c, token = self.login()
        seed = self.begin(c, token)
        for change in (lambda: self.confirm(c, token, self.app_code(seed)),
                       lambda: self.keep_codes(c, token, self.new_codes(c, token)[1]),
                       lambda: self.post(c, "account/password", {"current_password": PW, "new_password": PW2}, token)):
            old = c.cookies[SESSION]
            r = change()
            self.assertEqual(r.status_code, 200, r.text)
            self.error(self.post(c, "account/devices/forget-all", {}, token), 403, "forbidden")
            replay = self.browser()
            replay.cookies.set(SESSION, old, domain="afc.example.test", path="/")
            self.error(self.post(replay, "account/devices/forget-all", {}, token), 401, "unauthenticated")
            token = r.json()["csrf_token"]

    def test_no_secret_or_code_in_a_log_or_audit_row(self):
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(handler.format(record))
        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        c, token = self.login()
        spare = self.recovery.pop()
        secrets = [PW, PW2, spare]
        self.step_up(c, token, spare, password=PW2)
        token = self.step_up(c, token, spare).json()["csrf_token"]
        seed = self.begin(c, token)
        code = self.app_code(seed)
        token = self.confirm(c, token, code).json()["csrf_token"]
        r = self.post(c, "account/password", {"current_password": PW, "new_password": PW2}, token)
        codes, set_id = self.new_codes(c, r.json()["csrf_token"])
        self.assertEqual(self.keep_codes(c, r.json()["csrf_token"], set_id).status_code, 200)
        secrets += [base64.b32encode(seed).decode("ascii").rstrip("="), *codes]
        rows = [str(tuple(row)) for row in self.conn.execute("SELECT * FROM audit_log")]
        self.assertTrue(any("auth.set_totp" in row for row in rows))
        self.assertTrue(any("auth.set_recovery_codes" in row for row in rows))
        text = "\n".join(records + rows + [str(a) for a in self.alerts])
        for secret in secrets:
            self.assertNotIn(secret, text)
        for row in rows + records:
            self.assertNotIn(f'"{code}"', row)


if __name__ == "__main__":
    unittest.main()
