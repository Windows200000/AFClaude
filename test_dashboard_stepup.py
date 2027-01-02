#!/usr/bin/env python3
"""Tests for the step-up (phase 6b §3.8, §5 P7; D-159): which endpoints ask for it, the 403's methods, the
passkey and two-factor ways, what it does to the session, and that a retried write applies once. The provider's
way: test_dashboard_oidc.
Needs the venv: .venv/bin/python -m unittest test_dashboard_stepup
"""
import os
import sys
import threading
import time
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)

import actions  # noqa: E402
import store  # noqa: E402
import test_dashboard_login as base  # noqa: E402
import test_dashboard_passkey as pk  # noqa: E402

SKIP = pk.SKIP
if not SKIP:
    from starlette.testclient import TestClient

    from dashboard import api_types, credentials, routes, sessions
    from dashboard.app import create_app

# the auth_* and account_* writes and those of a session that need no step-up, and why
NO_STEP_UP = {
    "auth_login": "the sign-in itself", "auth_factor": "the sign-in's second step",
    "auth_passkey_login_begin": "the sign-in itself", "auth_passkey_login_finish": "the sign-in itself",
    "auth_passkey_factor_begin": "the sign-in's second step",
    "auth_passkey_factor_finish": "the sign-in's second step",
    "auth_oidc_begin": "the sign-in itself", "auth_logout": "only ends the own session",
    "auth_stepup_factor": "is the step-up", "auth_stepup_passkey_begin": "is the step-up",
    "auth_stepup_passkey_finish": "is the step-up", "auth_stepup_oidc_begin": "is the step-up",
    "account_time_zone": "display only",
    "account_passkey_rename": "a label",
    "account_device_forget": "only takes trust away",
    "account_devices_forget_all": "only takes trust away",
    "notice_put_away": "a mark for oneself only, changes nothing for anyone else (D-635)",
    "question_answer": "work, not one of design §9.5's", "question_decide": "the yes asks in the handler",
    "project_message": "a message", "message_reply": "a message", "notice_reply": "a message",
    "message_dismiss": "a mark for oneself only (D-731)", "message_retry": "sends the same message again",
    "postbox_put_away": "a mark for oneself only, changes nothing for anyone else (D-634, D-635)",
    "file_upload": "only a file for a message of one's own",
    "storage_compress": "lossless: the same pixels",
    "storage_remove": "files one at a time by name, the message says so; not one of design §9.5's (D-733)",
    "tidy_decide": "undone with one press (docs/phase7_plan.md §0)",
    "project_add": "who may is the owner's setting, changing it asks (D-732)",
    "project_edit": "a name and a description, changed back with one press",
    "suggestion_review": "work the reader may do themselves",
    "decision_new": "a message", "decision_talk": "a message",
    "decision_undo": "takes back a change made by a message, not one of design §9.5's",
    "colors_share": "colours, changed back with one press", "preference": "the reader's own colours and guide mark",
}


@unittest.skipIf(bool(SKIP), SKIP)
class Table(unittest.TestCase):
    def test_every_sign_in_or_signed_in_write_asks_for_a_step_up_or_says_why_not(self):
        writes = {e.name: e.step_up for e in routes.ENDPOINTS if e.method != "GET"
                  and (e.access == "session" or e.name.startswith(("auth_", "account_")))}
        self.assertEqual(sorted(n for n, flagged in writes.items() if not flagged), sorted(NO_STEP_UP))


@unittest.skipIf(bool(SKIP), SKIP)
class Case(pk.Case):
    def late(self):
        """ann signed in, her window over. -> (client, CSRF token)."""
        c, token = self.signed_browser()
        self.clock.advance(minutes=11)
        return c, token

    def high_impact(self, c, token):
        return self.post(c, "account/app/begin", {}, token)

    def factor_up(self, c, token, **sent):
        return self.post(c, "auth/stepup/factor", {"password": None, "kind": None, "code": None, **sent}, token)

    def code_up(self, c, token, **sent):
        return self.factor_up(c, token, kind="recovery_code", code=self.recovery.pop(), **sent)

    def assertion(self, c, auth, token, counter=1):
        r = self.post(c, "auth/stepup/passkey/begin", {}, token)
        self.assertEqual(r.status_code, 200, r.text)
        return auth.get(r.json(), pk.PUBLIC, counter=counter, **auth.flags)

    def passkey_up(self, c, auth, token, counter=1):
        credential = self.assertion(c, auth, token, counter)
        return self.post(c, "auth/stepup/passkey/finish", {"credential": credential}, token)

    def live(self):
        return store.open_auth_sessions(self.conn, self.ann)

    def passed(self, c, r):
        """A step-up that worked. -> the new CSRF token."""
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["csrf_token"]
        self.assertEqual(self.high_impact(c, token).status_code, 200)
        return token

    def methods(self, c, token):
        r = self.high_impact(c, token)
        self.error(r, 403, "step_up_required")
        return r.json()["error"]["details"]


class StepUp(Case):
    def test_the_window_is_the_setting_long(self):
        c, token = self.signed_browser()
        self.clock.advance(minutes=9, seconds=59)
        self.assertEqual(self.high_impact(c, token).status_code, 200)
        self.clock.advance(seconds=2)
        self.error(self.high_impact(c, token), 403, "step_up_required")

    def test_a_clock_set_back_keeps_no_window_open(self):
        c, token = self.signed_browser()
        self.clock.advance(minutes=-5)
        self.error(self.high_impact(c, token), 403, "step_up_required")

    def test_with_too_old_a_list_a_hardware_passkey_is_offered_as_one_factor(self):
        """Password and a hardware passkey, no code: it must not end in a method that is refused."""
        auth = self.added()
        self.clock.advance(days=200)
        c, token = self.late()
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM credentials WHERE kind IN ('totp', 'recovery_pepper')")
        self.assertEqual(self.methods(c, token), {"methods": ["factor"], "factors": ["password", "passkey_synced"]})
        self.error(self.passkey_up(c, auth, token), 422, "validation")
        self.passed(c, self.factor_up(c, token, password=base.PW, passkey=self.assertion(c, auth, token, counter=2)))

    def test_a_sign_in_s_challenge_is_no_step_up_s(self):
        auth = self.added()
        c, token = self.late()
        r = self.post(c, "auth/passkeys/login/begin", {}, token)
        self.assertEqual(r.status_code, 200, r.text)
        credential = auth.get(r.json(), pk.PUBLIC, counter=1, **auth.flags)
        self.error(self.post(c, "auth/stepup/passkey/finish", {"credential": credential}, token), 409, "conflict")
        self.error(self.high_impact(c, token), 403, "step_up_required")

    def test_the_answer_names_what_this_person_can_use(self):
        c, token = self.late()
        self.assertEqual(self.methods(c, token),
                         {"methods": ["factor"], "factors": ["password", "totp", "recovery_code"]})
        self.error(self.post(c, "auth/stepup/passkey/begin", {}, token), 409, "conflict")
        self.added()
        self.added(synced=True)
        c, token = self.late()                      # a passkey change signs the other browsers out
        self.assertEqual(self.methods(c, token),
                         {"methods": ["passkey", "factor"],
                          "factors": ["password", "totp", "recovery_code", "passkey_synced"]})

    def test_a_hardware_passkey_confirms_alone_and_keeps_the_login_s_end(self):
        auth = self.added()
        c, token = self.late()
        before, = [s for s in self.live() if s["authenticated_at"] < store.iso_ms(self.clock())][-1:]
        old = c.cookies[base.SESSION]
        token = self.passed(c, self.passkey_up(c, auth, token))
        self.assertNotEqual(c.cookies[base.SESSION], old)
        after = max(self.live(), key=lambda s: s["id"])
        self.assertEqual((after["factors"], after["created_at"]), (["passkey_hw"], before["created_at"]))
        self.assertGreater(after["authenticated_at"], before["authenticated_at"])
        self.clock.advance(hours=12)                            # the login's absolute end stays where it was
        self.assertEqual(self.high_impact(c, token).status_code, 401)

    def test_a_synced_passkey_is_one_factor_only(self):
        auth = self.added(synced=True)
        c, token = self.late()
        r = self.passkey_up(c, auth, token)
        self.error(r, 422, "validation")
        self.assertIn("doesn't confirm it on its own", r.json()["error"]["message"])
        self.error(self.high_impact(c, token), 403, "step_up_required")
        self.passed(c, self.factor_up(c, token, password=base.PW,
                                      passkey=self.assertion(c, auth, token, counter=2)))
        self.assertEqual(max(self.live(), key=lambda s: s["id"])["factors"], ["password", "passkey_synced"])

    def test_without_a_password_a_synced_passkey_and_a_code_do_it(self):
        auth = self.added(synced=True)
        c, token = self.late()
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM credentials WHERE user_id=? AND kind='password'", (self.ann,))
        self.assertEqual(self.methods(c, token),
                         {"methods": ["factor"], "factors": ["totp", "recovery_code", "passkey_synced"]})
        self.passed(c, self.code_up(c, token, passkey=self.assertion(c, auth, token)))

    def test_exactly_two_factors(self):
        auth = self.added(synced=True)
        c, token = self.late()
        code = self.recovery[-1]
        for sent in ({"password": base.PW}, {"code": code, "kind": "recovery_code"},
                     {"passkey": self.assertion(c, auth, token)}, {"password": base.PW, "code": code},
                     {"password": base.PW, "kind": "recovery_code"},
                     {"password": base.PW, "code": code, "kind": "recovery_code",
                      "passkey": self.assertion(c, auth, token)}):
            with self.subTest(sorted(sent)):
                self.error(self.factor_up(c, token, **sent), 422, "validation")
        self.passed(c, self.code_up(c, token, password=base.PW))

    def test_a_wrong_password_or_passkey_uses_up_no_code_and_counts(self):
        auth = self.added(synced=True)
        c, token = self.late()
        left = store.unused_recovery_codes(self.conn, self.ann)
        forged = self.assertion(c, auth, token)
        forged["response"]["signature"] = forged["response"]["signature"][::-1]
        self.error(self.code_up(c, token, password="not the password at all"), 422, "validation")
        self.error(self.code_up(c, token, passkey=forged), 422, "validation")
        self.assertEqual(store.unused_recovery_codes(self.conn, self.ann), left)
        for _ in range(20):
            r = self.factor_up(c, token, password="not the password at all", kind="totp", code="000000")
            if r.status_code == 429:
                break
        self.error(r, 429, "rate_limited")

    def test_a_remembered_device_is_no_step_up(self):
        c = self.browser()
        token = self.signed_in(c, remember_device=True).json()["csrf_token"]
        self.assertEqual(self.post(c, "auth/logout", {}, token).status_code, 200)
        r = self.sign_in(c)
        self.assertTrue(r.json()["signed_in"], r.text)
        token = r.json()["csrf_token"]
        self.error(self.high_impact(c, token), 403, "step_up_required")
        self.error(self.factor_up(c, token, password=base.PW), 422, "validation")
        self.error(self.high_impact(c, token), 403, "step_up_required")

    def test_nobody_else_s_passkey_or_challenge(self):
        mine = self.added()
        uid = self.person("bob")
        credentials.replace_totp(self.conn, uid, self.seed, self.code(-3600), now=time.time() - 3600)
        codes = credentials.new_recovery_codes(self.conn, uid)
        bob = self.browser()
        first = self.sign_in(bob, "bob")
        token = self.factor(bob, first.json()["csrf_token"], "recovery_code", codes.pop()).json()["csrf_token"]
        theirs = self.key()
        r = self.add(bob, token, theirs)
        self.assertEqual(r.status_code, 200, r.text)
        bob_token = r.json()["csrf_token"]
        c, token = self.late()
        # bob's passkey in ann's step-up
        theirs.flags = {}
        self.error(self.passkey_up(c, theirs, token), 422, "validation")
        self.error(self.high_impact(c, token), 403, "step_up_required")
        # ann's signed answer to her own challenge, posted by bob's session
        credential = self.assertion(c, mine, token)
        r = self.post(bob, "auth/stepup/passkey/finish", {"credential": credential}, bob_token)
        self.assertIn(r.status_code, (409, 422), r.text)
        self.error(self.high_impact(bob, bob_token), 403, "step_up_required")
        self.passed(c, self.post(c, "auth/stepup/passkey/finish", {"credential": credential}, token))

    def test_two_at_once_give_one_new_session(self):
        auth = self.added()
        c, token = self.late()
        credential = self.assertion(c, auth, token)
        for name, path, bodies in (
                ("passkey", "auth/stepup/passkey/finish", [{"credential": credential}] * 2),
                ("codes", "auth/stepup/factor",
                 [{"password": base.PW, "kind": "recovery_code", "code": self.recovery.pop()} for _ in range(2)])):
            with self.subTest(name):
                sessions_before = len(self.live())
                signed_in, got, go = c.cookies, [], threading.Barrier(2)

                def run(body):
                    other = self.browser()
                    other.cookies.update(signed_in)
                    go.wait()
                    got.append((other, self.post(other, path, body, token)))
                threads = [threading.Thread(target=run, args=(b,)) for b in bodies]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(60)
                codes = sorted(r.status_code for _, r in got)
                self.assertEqual(codes[0], 200, [r.text for _, r in got])
                self.assertIn(codes[1], (401, 409), [r.text for _, r in got])
                self.assertEqual(len(self.live()), sessions_before)
                winner, r = next(x for x in got if x[1].status_code == 200)
                c, token = winner, r.json()["csrf_token"]
                self.clock.advance(minutes=11)


class Retried(Case):
    def test_the_retried_write_applies_once(self):
        """403 takes no idempotency key: the retry after the step-up does the write, a repeat of it doesn't."""
        ran = []

        async def write(call):
            ran.append(call.idempotency_key)
            conn = store.connect(self.db)
            try:
                actions.perform(conn, "setting.set", {"key": "auth_idle_timeout_min", "value": 45}, actor="cli",
                                via="cli", key=call.idempotency_key)
            finally:
                conn.close()
            return routes.Reply(api_types.RemovedResponse(removed=1))

        endpoint = routes.Endpoint("test_write", "POST", "/api/v1/test-write", "session", None,
                                   api_types.RemovedResponse, write, "A high-impact write.", role="signed_in",
                                   step_up=True, idempotent=True)
        app = create_app(base.PUBLIC, self.dist, sessions.SessionStore(self.db), db_path=self.db,
                         endpoints=(*routes.ENDPOINTS, endpoint))
        c = self.browser(app=app)
        token = self.signed_in(c).json()["csrf_token"]
        self.clock.advance(minutes=11)
        key = str(uuid.uuid4())
        self.error(self.post(c, "test-write", {}, token, **{"Idempotency-Key": key}), 403, "step_up_required")
        self.assertEqual(ran, [])
        token = self.code_up(c, token, password=base.PW).json()["csrf_token"]
        for _ in range(2):
            r = self.post(c, "test-write", {}, token, **{"Idempotency-Key": key})
            self.assertEqual(r.json(), {"removed": 1}, r.text)
        rows = self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='setting.set'").fetchone()
        self.assertEqual((ran, rows[0]), ([key, key], 1))


if __name__ == "__main__":
    unittest.main()
