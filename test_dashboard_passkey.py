#!/usr/bin/env python3
"""Tests for the passkey ceremonies over HTTP (phase 6b §3.3-§3.5, §5 P3; D-159, D-293, D-179): adding one,
signing in with it, as the second step, and on a setup link. The authenticator is auth_testkit's, the metadata
list a test one (no network).
Needs the venv: .venv/bin/python -m unittest test_dashboard_passkey
"""
import base64
import functools
import importlib.util
import json
import os
import secrets
import sys
import threading
import unittest
from datetime import date, timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)

import actions  # noqa: E402
import store  # noqa: E402
import test_dashboard_login as base  # noqa: E402

SKIP = base.SKIP or ("" if importlib.util.find_spec("fido2") else "needs fido2 (the venv)")
if not SKIP:
    from fido2 import cbor

    import auth_testkit as kit
    from dashboard import api_types, credentials, mds_cache, passkey_store, security, setup, webauthn
    from dashboard.auth import mds, passkeys, totp

PUBLIC = base.PUBLIC
AAGUID = b"\x22" * 16


@unittest.skipIf(bool(SKIP), SKIP)
class Case(base.Case):
    def setUp(self):
        self.pki, self.ca = kit.Pki(), kit.AttestationCa(AAGUID)
        self.entry = kit.entry(aaguid=kit.uuid_str(AAGUID), roots=[kit.der(self.ca.root)])
        self.blob = self.make_blob(date.today() + timedelta(days=30))
        self.fetches = 0
        self.patch(mock.patch.object(mds_cache, "Keeper", functools.partial(
            mds_cache.Keeper, fetcher=self.fetch, root=self.pki.root)))
        super().setUp()

    def make_blob(self, next_update):
        return kit.make_blob(kit.payload([self.entry], next_update=next_update), self.pki.leaf_key,
                             self.pki.x5c)

    def fetch(self):
        self.fetches += 1
        if self.blob is None:
            raise mds.MdsError("fetch", "no network")
        return self.blob

    def key(self):
        return kit.SoftAuthenticator(AAGUID, self.ca)

    # -- the ceremonies

    def signed_browser(self):
        c = self.browser()
        token = self.signed_in(c).json()["csrf_token"]
        return c, token

    def add(self, c, token, auth, **how):
        begun = self.post(c, "auth/passkeys/register/begin", {}, token)
        self.assertEqual(begun.status_code, 200, begun.text)
        return self.post(c, "auth/passkeys/register/finish",
                         {"credential": auth.create(begun.json(), PUBLIC, **how)}, token)

    def added(self, synced=False, confirm=True):
        """ann with a passkey. -> its authenticator."""
        c, token = self.signed_browser()
        auth = kit.SoftAuthenticator() if synced else self.key()
        r = self.add(c, token, auth, **({"fmt": "none", "be": True, "bs": True} if synced else {}))
        self.assertEqual(r.status_code, 200, r.text)
        auth.id = r.json()["passkey"]["id"]
        if synced and confirm:
            r = self.post(c, "auth/passkeys/confirm", {"id": auth.id}, token)
            self.assertEqual(r.status_code, 200, r.text)
        auth.flags = {"be": True, "bs": True} if synced else {}
        return auth

    def begin(self, c, step="login", token=None):
        r = self.post(c, f"auth/passkeys/{step}/begin", {}, token)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def finish(self, c, credential, step="login", token=None, **more):
        return self.post(c, f"auth/passkeys/{step}/finish", {"credential": credential, **more}, token)

    def login_with(self, auth, c=None, counter=1, **more):
        c = c or self.browser()
        options = self.begin(c)
        return self.finish(c, auth.get(options, PUBLIC, counter=counter, **auth.flags), **more)


@unittest.skipIf(bool(SKIP), SKIP)
class Sizes(unittest.TestCase):
    def test_a_tpm_attestation_fits_the_body_limit(self):
        """The largest real statement there is (a TPM's, two certificates), as a browser sends it."""
        v = kit.VECTORS["tpm"]
        attestation = cbor.encode({"fmt": "tpm", "attStmt": v["statement"], "authData": v["auth_data"]})
        cred_id = kit.b64text(bytes(32))
        body = json.dumps({"label": "x" * 100, "credential": {
            "id": cred_id, "rawId": cred_id, "type": "public-key", "clientExtensionResults": {},
            "response": {"clientDataJSON": kit.b64text(bytes(400)), "attestationObject": kit.b64text(attestation),
                         "authenticatorData": kit.b64text(v["auth_data"]), "transports": ["internal", "hybrid"]}}})
        api_types.PasskeyRegisterFinishRequest.model_validate_json(body)
        self.assertLess(len(body), security.BODY_MAX // 4)


class Account(Case):
    def test_a_hardware_passkey_is_added_listed_renamed_and_removed(self):
        c, token = self.signed_browser()
        auth = self.key()
        r = self.add(c, token, auth)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["passkey"]["kind"], r.json()["warning"]), ("hardware", None))
        self.assertEqual(self.fetches, 1)                       # the first list, fetched for this
        pid = r.json()["passkey"]["id"]
        renamed = self.post(c, "account/passkeys/rename", {"id": pid, "label": "Blue key"}, token)
        self.assertEqual(renamed.json()["passkeys"][0]["label"], "Blue key", renamed.text)
        listed = c.get("/api/v1/account/passkeys", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual([p["id"] for p in listed.json()["passkeys"]], [pid], listed.text)
        again = self.begin(c, "register", token)
        self.assertEqual(again["excludeCredentials"][0]["id"], kit.b64text(auth.cred_id))
        self.error(self.add(c, token, auth), 422, "validation")   # registered already
        removed = self.post(c, "account/passkeys/remove", {"id": pid}, token)
        self.assertEqual(removed.json()["passkeys"], [], removed.text)
        self.error(self.post(c, "account/passkeys/remove", {"id": pid}, token), 404, "not_found")
        self.assertEqual(self.fetches, 1)

    def test_a_synced_one_warns_and_waits_for_its_confirmation(self):
        c, token = self.signed_browser()
        r = self.add(c, token, kit.SoftAuthenticator(), fmt="none", be=True, bs=True)
        self.assertEqual(r.json()["warning"], passkeys.SYNCED_WARNING, r.text)
        self.assertIsNotNone(r.json()["passkey"]["pending_until"])
        done = self.post(c, "auth/passkeys/confirm", {"id": r.json()["passkey"]["id"]}, token)
        self.assertIsNone(done.json()["passkeys"][0]["pending_until"], done.text)
        self.error(self.post(c, "auth/passkeys/confirm", {"id": r.json()["passkey"]["id"]}, token), 409, "conflict")

    def test_refusals(self):
        c, token = self.signed_browser()
        self.error(self.add(c, token, self.key(), uv=False), 422, "validation")
        options = self.begin(c, "register", token)
        wrong_origin = self.key().create(options, "https://evil.example.test")
        self.error(self.post(c, "auth/passkeys/register/finish", {"credential": wrong_origin}, token), 422,
                   "validation")
        # the challenge was spent on that try
        good = self.key().create(options, PUBLIC)
        self.error(self.post(c, "auth/passkeys/register/finish", {"credential": good}, token), 409, "conflict")
        junk = self.key().create(self.begin(c, "register", token), PUBLIC)
        junk["response"]["attestationObject"] = "AAAA"
        self.error(self.post(c, "auth/passkeys/register/finish", {"credential": junk}, token), 422, "validation")
        junk["extra"] = 1
        self.error(self.post(c, "auth/passkeys/register/finish", {"credential": junk}, token), 422, "validation")
        self.assertEqual(store.list_passkeys(self.conn, self.ann), [])

    def test_needs_a_sign_in_and_a_fresh_one_to_add(self):
        anonymous = self.browser()
        self.error(self.post(anonymous, "auth/passkeys/register/begin", {}), 401, "unauthenticated")
        c, token = self.signed_browser()
        self.clock.advance(minutes=15)
        self.error(self.post(c, "auth/passkeys/register/begin", {}, token), 403, "step_up_required")

    def test_no_list_no_passkey_and_it_says_what_to_do(self):
        self.blob = None
        c, token = self.signed_browser()
        r = self.post(c, "auth/passkeys/register/begin", {}, token)
        self.assertEqual(self.error(r, 503, "unavailable")["message"], passkeys.MESSAGES["mds_unavailable"])
        self.post(c, "auth/passkeys/register/begin", {}, token)
        self.assertEqual(self.fetches, 1)                       # not again within the hour

    def test_a_stale_list_refuses_and_alerts_once(self):
        self.blob = self.make_blob(date.today() - timedelta(days=30))
        c, token = self.signed_browser()
        for _ in range(2):
            r = self.post(c, "auth/passkeys/register/begin", {}, token)
            self.assertEqual(self.error(r, 503, "unavailable")["message"], passkeys.MESSAGES["mds_out_of_date"])
        self.assertEqual(sum("out of date" in s for s, _ in self.alerts), 1)


class SignIn(Case):
    def test_a_hardware_passkey_signs_in_alone(self):
        auth = self.added()
        c = self.browser()
        r = self.login_with(auth, c)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["signed_in"], r.text)
        self.assertIsNotNone(self.me(c)["user"])
        self.assertIsNone(c.cookies.get(base.DEVICE))

    def test_a_synced_one_needs_a_code_then_the_device_is_remembered(self):
        auth = self.added(synced=True)
        c = self.browser()
        r = self.login_with(auth, c)
        self.assertEqual((r.json()["signed_in"], r.json()["second_factor_passkey"]), (False, False), r.text)
        self.assertIn("recovery_code", r.json()["second_factors"])
        done = self.factor(c, r.json()["csrf_token"], "recovery_code", self.recovery.pop(), remember_device=True)
        self.assertTrue(done.json()["signed_in"], done.text)
        self.assertIsNotNone(c.cookies.get(base.DEVICE))
        c.cookies.delete(base.SESSION)
        again = self.login_with(auth, c, counter=2)
        self.assertTrue(again.json()["signed_in"], again.text)

    def test_password_then_passkey(self):
        auth = self.added()
        c = self.browser()
        first = self.sign_in(c)
        self.assertTrue(first.json()["second_factor_passkey"], first.text)
        token = first.json()["csrf_token"]
        options = self.begin(c, "factor", token)
        self.assertEqual([d["id"] for d in options["allowCredentials"]], [kit.b64text(auth.cred_id)])
        r = self.finish(c, auth.get(options, PUBLIC), "factor", token)
        self.assertTrue(r.json()["signed_in"], r.text)

    def test_the_second_step_refuses_another_users_passkey(self):
        mine = self.added()
        bob = self.person("bob")
        other = self.key()
        passkey_store.register(self.conn, bob, passkeys.Classification(
            kind="hardware", reason="mds_verified", aaguid=kit.uuid_str(AAGUID), backup_eligible=False,
            backed_up=False, attestation_format="packed", sign_count=0, mds_serial=None, mds_description=None,
            mds_key_id=None), credential_id=other.cred_id,
            public_key=b"\x05" * 77, send=lambda s, b: None)
        other.handle = kit.b64text(store.webauthn_handle(self.conn, bob))
        c = self.browser()
        token = self.sign_in(c).json()["csrf_token"]
        options = self.begin(c, "factor", token)
        self.error(self.finish(c, other.get(options, PUBLIC), "factor", token), 401, "unauthenticated")
        options = self.begin(c, "factor", token)
        r = self.finish(c, mine.get(options, PUBLIC), "factor", token)
        self.assertTrue(r.json()["signed_in"], r.text)

    def test_the_second_step_needs_the_first(self):
        self.error(self.post(self.browser(), "auth/passkeys/factor/begin", {}), 401, "unauthenticated")

    def test_unknown_and_known_fail_alike(self):
        auth = self.added()
        answers, checks = [], []
        real = webauthn.Fido2Server.authenticate_complete
        def counting(server, *args):
            checks.append(1)
            return real(server, *args)
        with mock.patch.object(webauthn.Fido2Server, "authenticate_complete", counting):
            for cred_id in (auth.cred_id, os.urandom(32)):
                bad = self.key()
                bad.cred_id, bad.handle = cred_id, auth.handle
                c = self.browser(base.OTHER)
                r = self.finish(c, bad.get(self.begin(c), PUBLIC))
                answers.append(self.error(r, 401, "unauthenticated"))
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(len(checks), 2)
        self.assertEqual(self.failures(credentials.address_key(base.OTHER)), 2)

    def test_disabled_pending_and_wrong_handle_are_refused(self):
        auth = self.added()
        with store.transaction(self.conn):
            store.disable_passkey(self.conn, auth.id, "test")
        self.error(self.login_with(auth), 401, "unauthenticated")
        pending = self.key()
        pending.handle, pending.flags = auth.handle, {}
        self.error(self.login_with(pending), 401, "unauthenticated")
        c = self.browser()
        other = self.added()
        r = self.finish(c, other.get(self.begin(c), PUBLIC, handle=kit.b64text(b"x" * 32)))
        self.error(r, 401, "unauthenticated")

    def test_a_counter_that_went_back_disables_it(self):
        auth = self.added()
        self.assertEqual(self.login_with(auth, counter=5).status_code, 200)
        r = self.login_with(auth, counter=5)
        self.assertEqual(self.error(r, 401, "unauthenticated")["message"],
                         passkeys.MESSAGES["counter_not_increased"])
        self.assertIsNotNone(store.get_passkey(self.conn, auth.id)["disabled_at"])

    def test_an_expired_challenge_and_a_wrong_origin_are_refused(self):
        auth = self.added()
        c = self.browser()
        options = self.begin(c)
        self.clock.advance(minutes=6)
        self.error(self.finish(c, auth.get(options, PUBLIC)), 409, "conflict")
        options = self.begin(c)
        self.error(self.finish(c, auth.get(options, "https://evil.example.test")), 401, "unauthenticated")

    def test_a_challenge_serves_one_finish(self):
        auth = self.added()
        c = self.browser()
        options = self.begin(c)
        token = self.me(c)["csrf_token"]
        credential = auth.get(options, PUBLIC)
        other = self.browser()
        for name, value in c.cookies.items():
            other.cookies.set(name, value)
        gate, results = threading.Barrier(2), []
        def run(client):
            gate.wait()
            results.append(self.finish(client, credential, token=token).status_code)
        threads = [threading.Thread(target=run, args=(x,)) for x in (c, other)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(results), [200, 409])

    def test_a_stranger_cannot_pile_up_challenges(self):
        c = self.browser(base.OTHER)
        with mock.patch.object(webauthn, "BEGIN_PER_ADDRESS", 3):
            for _ in range(3):
                self.begin(c)
            r = self.post(c, "auth/passkeys/login/begin", {})
        self.error(r, 429, "rate_limited")
        self.assertIn("retry-after", r.headers)

    def test_an_old_list_makes_a_hardware_one_one_factor(self):
        auth = self.added()
        self.clock.advance(days=200)
        r = self.login_with(auth)
        self.assertFalse(r.json()["signed_in"], r.text)


class Setup(Case):
    def setUp(self):
        super().setUp()
        self.token = self.link("first_owner")

    def link(self, kind, user_id=None):
        token = secrets.token_urlsafe(32)
        actions.perform(self.conn, "setup.mint_code", {"kind": kind, "user_id": user_id,
                        "code_hash": setup.hash_token(token), "ttl_hours": 24}, actor="cli", via="cli")
        return token

    def start(self, c, token=None, username="olive"):
        r = self.post(c, "setup/passkey/begin", {"token": token or self.token, "username": username})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def people(self):
        return self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def test_a_hardware_passkey_is_the_whole_first_owner(self):
        c = self.browser()
        options = self.start(c)["options"]
        auth = self.key()
        r = self.post(c, "setup/passkey/finish", {"credential": auth.create(options, PUBLIC)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["complete"])
        uid = store.find_person_login(self.conn, "olive")["user_id"]
        self.assertTrue(store.has_person_owner(self.conn))
        self.assertIsNone(store.get_credential(self.conn, uid, "password"))
        auth.flags = {}
        self.assertTrue(self.login_with(auth).json()["signed_in"])
        self.error(self.post(c, "setup/passkey/begin", {"token": self.token, "username": "x"}), 404, "not_found")

    def test_an_abandoned_one_leaves_nobody_and_the_link_usable(self):
        before = self.people()
        self.start(self.browser())
        self.assertEqual(self.people(), before)
        self.assertFalse(store.has_person_owner(self.conn))
        c = self.browser()
        options = self.start(c)["options"]
        r = self.post(c, "setup/passkey/finish", {"credential": self.key().create(options, PUBLIC)})
        self.assertTrue(r.json()["complete"], r.text)
        self.assertEqual(self.people(), before + 1)

    def test_a_synced_one_is_one_factor_and_needs_the_app(self):
        before = self.people()
        c = self.browser()
        options = self.start(c)["options"]
        auth = kit.SoftAuthenticator()
        made = auth.create(options, PUBLIC, fmt="none", be=True, bs=True)
        r = self.post(c, "setup/passkey/finish", {"credential": made})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["complete"], r.json()["warning"]), (False, passkeys.SYNCED_WARNING))
        self.assertEqual(self.people(), before)
        seed = base64.b32decode(r.json()["seed_base32"])
        right = totp.code_at(seed, totp.step_at(self.clock().timestamp()))
        self.error(self.post(c, "setup/passkey/confirm", {"code": "000000" if right != "000000" else "111111"}),
                   422, "validation")
        done = self.post(c, "setup/passkey/confirm", {"code": right})
        self.assertEqual(done.status_code, 200, done.text)
        again = self.post(c, "setup/passkey/confirm", {"code": right})
        self.assertEqual(again.json(), done.json())
        uid = store.find_person_login(self.conn, "olive")["user_id"]
        self.assertTrue(store.has_person_owner(self.conn))
        self.assertEqual(len(store.list_passkeys(self.conn, uid, usable=True)), 1)
        self.assertEqual(len(store.recovery_code_rows(self.conn, uid)), len(done.json()["recovery_codes"]))
        auth.flags = {"be": True, "bs": True}
        self.assertEqual(self.login_with(auth).json()["second_factors"], ["totp", "recovery_code"])

    def test_a_reset_link_takes_a_passkey(self):
        token = self.link("reset", self.ann)
        c = self.browser()
        begun = self.start(c, token, "ann")
        self.assertEqual(begun["options"]["user"]["id"],
                         kit.b64text(store.webauthn_handle(self.conn, self.ann)))
        r = self.post(c, "setup/passkey/finish", {"credential": self.key().create(begun["options"], PUBLIC)})
        self.assertTrue(r.json()["complete"], r.text)
        self.assertEqual(len(store.list_passkeys(self.conn, self.ann, usable=True)), 1)


if __name__ == "__main__":
    unittest.main()
