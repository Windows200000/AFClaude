#!/usr/bin/env python3
"""Tests for the local login's tables and actions (phase 6a S4, docs/phase6a_plan.md §3.2; D-150, D-179):
store.py's CREDENTIAL_SCHEMA, actions.py's user.create_person / auth.* and dashboard/credentials.py. No
plaintext or hash where it may not be (the DB files, the audit log, the DB-error record), sealed values bound to
their user, single-use codes under two racing connections, a factor change ending the other sessions, who may
call what, and the backup bundle carrying the tables.

Needs the venv (cryptography): .venv/bin/python -m unittest test_dashboard_credentials
"""
import base64
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import permissions  # noqa: E402
import roles  # noqa: E402
import store  # noqa: E402

_MISSING = [m for m in ("cryptography", "starlette") if importlib.util.find_spec(m) is None]
SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'the web stack'} (not {sys.executable}): "
        "run with .venv/bin/python -m unittest test_dashboard_credentials"
        ) if _MISSING or sys.version_info < (3, 12) else ""
if not SKIP:
    import backup  # noqa: E402
    import masterkey  # noqa: E402
    from dashboard import credentials  # noqa: E402
    from dashboard.auth import passwords, ratelimit, totp  # noqa: E402

PW = "correct horse battery staple"
PW2 = "another long passphrase here"
UA = "Test Browser/1.0"
NOW = 1_800_000_000.0
NEW_ACTIONS = ("user.create_person", "user.set_display_tz", "auth.set_password", "auth.rehash_password",
               "auth.set_totp", "auth.use_totp_step", "auth.set_recovery_codes", "auth.use_recovery_code",
               "auth.remember_device", "auth.forget_devices", "auth.clear_factors", "auth.record_failure")


def h(text):
    return credentials._token_sha256(text)


@unittest.skipIf(SKIP, SKIP)
class Case(unittest.TestCase):
    """A temp data dir with its master key and two persons with a login (ids self.a, self.b)."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-cred-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AFCLAUDE_MASTER_KEY", None)
        self.dir = os.path.join(self.tmp, "data")
        os.makedirs(self.dir)
        self.db = os.path.join(self.dir, "afclaude.db")
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)
        masterkey.ensure(self.dir, self.conn)
        self.addCleanup(masterkey.forget)
        self.a = self.person("Ann", "ann")
        self.b = self.person("Bo", "bo")

    def do(self, name, actor="cli", **params):
        via = "cli" if actor == "cli" else "dashboard"
        return actions.perform(self.conn, name, params, actor=actor, via=via)

    def person(self, label, username):
        return self.do("user.create_person", label=label, username=username)["user_id"]

    def as_user(self, uid, name, **params):
        return self.do(name, actor=f"user:{uid}", user_id=uid, **params)

    def session(self, uid, n):
        self.as_user(uid, "auth.session_login", id_sha256=h(f"s{n}"), csrf_sha256=h(f"c{n}"),
                     factors=["password", "totp"], user_agent=UA)
        return h(f"s{n}")

    def open_sessions(self, uid):
        return {r["id_sha256"] for r in store.open_auth_sessions(self.conn, uid)}

    def audit_text(self):
        return json.dumps([dict(r) for r in self.conn.execute("SELECT * FROM audit_log")])

    def enrol(self, uid, keep=None):
        credentials.set_password(self.conn, uid, PW, keep)
        seed = totp.new_seed()
        credentials.replace_totp(self.conn, uid, seed, totp.code_at(seed, totp.step_at(NOW)), keep, NOW)
        return seed, credentials.new_recovery_codes(self.conn, uid, keep)


class Secrets(Case):
    def test_no_plaintext_in_db_files_or_audit_and_no_hash_in_audit(self):
        sid = self.session(self.a, 1)
        seed, codes = self.enrol(self.a, sid)
        token, _ = credentials.remember_device(self.conn, self.a, UA)
        typed = "a-password-typed-into-the-name-field"
        credentials.record_failure(self.conn, typed, "192.0.2.7")
        self.assertTrue(credentials.use_recovery_code(self.conn, self.a, codes[0]))
        plain = [PW.encode(), seed, base64.b32encode(seed).rstrip(b"="), token.encode(), typed.encode(),
                 b"192.0.2.7"]
        plain += [c.encode() for c in codes] + [c.replace("-", "").encode() for c in codes]
        files = [p for p in (self.db, self.db + "-wal") if os.path.exists(p)]
        self.assertIn(self.db + "-wal", files)
        blob = b""
        for p in files:
            with open(p, "rb") as fh:
                blob += fh.read()
        self.assertIn(b"ann", blob)                           # the search does see what is stored
        for value in plain:
            self.assertNotIn(value, blob, value)
        audit = self.audit_text()
        stored = [r[0] for r in self.conn.execute(
            "SELECT secret FROM credentials UNION ALL SELECT code_hash FROM recovery_codes "
            "UNION ALL SELECT token_sha256 FROM remembered_devices UNION ALL SELECT key_hash FROM auth_failures")]
        self.assertGreaterEqual(len(stored), 16)
        for value in [p.decode() for p in plain if p != seed] + stored + [sid]:
            self.assertNotIn(value, audit, value)

    def test_db_error_record_has_no_secret(self):
        seen = []
        with mock.patch.object(actions, "_perform", side_effect=sqlite3.DatabaseError("database disk image is bad")), \
                mock.patch.object(store, "report_db_error", side_effect=lambda e, **kw: seen.append(kw["params"])):
            for name, params in (("auth.set_password", {"phc": "SECRET-phc", "keep": "SECRET-keep"}),
                                 ("auth.set_totp", {"sealed": "SECRET-sealed", "step": 1}),
                                 ("auth.set_recovery_codes", {"sealed_pepper": "SECRET-p", "hashes": ["SECRET-h"]}),
                                 ("auth.remember_device", {"token_sha256": "SECRET-t"})):
                with self.assertRaises(store.DBError):
                    self.as_user(self.a, name, **params)
            with self.assertRaises(store.DBError):
                self.do("auth.record_failure", actor="login", keys=["SECRET-k"])
        self.assertEqual(len(seen), 5)
        self.assertNotIn("SECRET", json.dumps(seen))
        self.assertEqual(seen[0], {"user_id": self.a, "phc": "(secret)", "keep": "(secret)"})

    def test_every_hash_and_sealed_param_is_secret_and_never_a_proposal(self):
        """By name, over all actions: a new one with such a param has to declare it or be named here."""
        harmless = {("install.moved", "sha256"), ("backup.record", "sha256"), ("backup.prune", "keep"),
                    ("decision.seed", "keep"), ("machine.seen", "token_id"),
                    ("decision.resolve", "keep"),       # which of two decisions holds: an id or "both"
                    ("typed.record", "text_sha256"),
                    ("auth.mds_store", "sha256"),       # the hash of a public list
                    ("file.add", "sha256"),             # of the file's content, which the server read itself
                    ("notice.post", "replaces")}        # the id of the notice it replaces
        # the id and version of the password row a sign-in was checked against: numbers, no secret
        harmless |= {(a, p) for a in ("auth.session_login", "auth.remember_device")
                     for p in ("password_id", "password_version")}
        looks = re.compile(r"sha256|hash|phc|sealed|pepper|token|csrf|secret|password|^keep$|^keys$|^replaces$")
        missing = [(name, p) for name, spec in actions.ACTIONS.items() for p in sorted(spec.params)
                   if looks.search(p) and p not in spec.secret and (name, p) not in harmless]
        self.assertEqual(missing, [])
        for name, spec in actions.ACTIONS.items():
            if spec.secret:
                self.assertLessEqual(set(spec.secret), spec.params, name)
                self.assertEqual(permissions.MATRIX[name].agent, "refuse", name)

    def test_session_setup_and_machine_hashes_stay_out_of_the_db_error_record(self):
        seen = []
        with mock.patch.object(actions, "_perform", side_effect=sqlite3.DatabaseError("database disk image is bad")), \
                mock.patch.object(store, "report_db_error", side_effect=lambda e, **kw: seen.append(kw["params"])):
            for name, params in (
                    ("auth.session_login", {"user_id": 1, "id_sha256": "SECRET", "csrf_sha256": "SECRET",
                                            "factors": ["password"], "replaces": "SECRET"}),
                    ("auth.session_rotate", {"id_sha256": "SECRET", "new_id_sha256": "SECRET",
                                             "new_csrf_sha256": "SECRET"}),
                    ("auth.session_logout", {"id_sha256": "SECRET"}),
                    ("setup.mint_code", {"kind": "reset", "user_id": 1, "code_hash": "SECRET", "ttl_hours": 1}),
                    ("machine.code", {"code_sha256": "SECRET"}),
                    ("machine.register", {"code_sha256": "SECRET", "token_sha256": "SECRET", "hostname": "box"})):
                with self.assertRaises(store.DBError):
                    self.do(name, **params)
        self.assertEqual(len(seen), 6)
        self.assertNotIn("SECRET", json.dumps(seen))

    def test_plaintext_is_refused_and_errors_do_not_echo_it(self):
        for name, params in (("auth.set_password", {"phc": PW}),
                             ("auth.set_totp", {"sealed": "JBSWY3DPEHPK3PXP", "step": 987654}),
                             ("auth.set_recovery_codes", {"sealed_pepper": "pepper-in-clear", "hashes": ["x"] * 10}),
                             ("auth.remember_device", {"token_sha256": "raw-device-token"}),
                             ("auth.set_password", {"phc": "SECRET", "keep": "not-a-hash"})):
            with self.assertRaises(ValueError) as c:
                self.as_user(self.a, name, **params)
            for value in params.values():
                self.assertNotIn(str(value), str(c.exception))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM credentials").fetchone()[0], 0)

    def test_sealed_values_are_bound_to_their_user(self):
        self.enrol(self.a)
        for kind in store.SEALED_CREDENTIAL_KINDS:
            sealed = store.get_credential(self.conn, self.a, kind)["secret"]
            self.assertTrue(sealed.startswith("v1:"))
            store.put_credential(self.conn, self.b, kind, sealed)
        self.conn.commit()
        with self.assertRaises(masterkey.MasterKeyError):
            credentials.use_totp(self.conn, self.b, "000000", NOW)
        with self.assertRaises(masterkey.MasterKeyError):
            credentials.use_recovery_code(self.conn, self.b, "AAAA-AAAA-AAAA-AAAA")


class Password(Case):
    def test_check_change_and_rehash(self):
        self.assertFalse(credentials.check_password(self.conn, self.a, PW))      # none set yet
        self.assertFalse(credentials.check_password(self.conn, None, PW))
        sid = self.session(self.a, 1)
        credentials.set_password(self.conn, self.a, PW)
        self.assertTrue(credentials.check_password(self.conn, self.a, PW))
        sid = self.session(self.a, 2)
        with self.assertRaises(credentials.WrongCredential):
            credentials.change_password(self.conn, self.a, "wrong password here", PW2, sid)
        with self.assertRaises(passwords.PasswordRuleError):
            credentials.change_password(self.conn, self.a, PW, "short", sid)
        credentials.change_password(self.conn, self.a, PW, PW2, sid)
        self.assertEqual(self.open_sessions(self.a), {sid})
        self.assertTrue(credentials.check_password(self.conn, self.a, PW2))
        self.assertFalse(credentials.check_password(self.conn, self.a, PW))

        self.assertFalse(credentials.rehash_if_needed(self.conn, self.a, PW2))
        old = passwords.hash_password(PW2, passwords.Params(64 * 1024, 4, 4))
        self.as_user(self.a, "auth.set_password", phc=old)
        sid = self.session(self.a, 3)
        self.assertFalse(credentials.rehash_if_needed(self.conn, self.a, PW))    # not this password
        self.assertTrue(credentials.rehash_if_needed(self.conn, self.a, PW2))
        row = store.get_credential(self.conn, self.a, "password")
        self.assertFalse(passwords.needs_rehash(row["secret"]))
        self.assertIn(sid, self.open_sessions(self.a))                           # same password: nothing ends
        with self.assertRaisesRegex(store.InvalidTransition, "outdated"):       # not a way to swap the password
            self.as_user(self.a, "auth.rehash_password", phc=row["secret"], credential_id=row["id"],
                         version=row["version"])

    def test_stale_version_is_refused_without_the_row(self):
        credentials.set_password(self.conn, self.a, PW)
        phc = store.get_credential(self.conn, self.a, "password")["secret"]
        with self.assertRaises(actions.Conflict) as c:
            self.as_user(self.a, "auth.set_password", phc=phc, version=0)
        self.assertIsNone(c.exception.current.get("secret"))


class OneTime(Case):
    def test_a_new_authenticator_needs_the_step_that_confirmed_it(self):
        with self.assertRaisesRegex(ValueError, "step"):       # else the confirming code would work once more
            self.as_user(self.a, "auth.set_totp", sealed=credentials.seal_seed(self.a, totp.new_seed()))

    def test_totp_step_once_and_only_forward(self):
        seed, _ = self.enrol(self.a)
        code = totp.code_at(seed, totp.step_at(NOW))
        self.assertFalse(credentials.use_totp(self.conn, self.a, code, NOW))     # it confirmed the enrolment
        later = NOW + 60
        code = totp.code_at(seed, totp.step_at(later))
        self.assertTrue(credentials.use_totp(self.conn, self.a, code, later))
        self.assertFalse(credentials.use_totp(self.conn, self.a, code, later))
        row = store.get_credential(self.conn, self.a, "totp")
        with self.assertRaises(actions.CodeUsed):
            self.as_user(self.a, "auth.use_totp_step", step=row["last_step"], credential_id=row["id"],
                         version=row["version"])
        with self.assertRaises(actions.CodeUsed):                                # a replaced seed
            self.as_user(self.a, "auth.use_totp_step", step=row["last_step"] + 5, credential_id=row["id"],
                         version=row["version"] - 1)

    def race(self, target, patched, call):
        """Two connections that both pass the check before either writes. -> their two answers."""
        barrier = threading.Barrier(2, timeout=30)
        real = getattr(target, patched)

        def held(*a, **kw):
            out = real(*a, **kw)
            barrier.wait()
            return out
        got = []

        def run():
            conn = store.connect(self.db)
            try:
                got.append(call(conn))
            except BaseException as e:          # noqa: B036 - shown by the assert below
                got.append(e)
            finally:
                conn.close()
        with mock.patch.object(target, patched, held):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
        return got

    def test_two_racing_connections_use_a_totp_code_once(self):
        seed, _ = self.enrol(self.a)
        later = NOW + 60
        code = totp.code_at(seed, totp.step_at(later))
        got = self.race(totp, "verify", lambda c: credentials.use_totp(c, self.a, code, later))
        self.assertEqual(sorted(map(repr, got)), ["False", "True"])

    def test_two_racing_connections_spend_a_recovery_code_once(self):
        _, codes = self.enrol(self.a)
        got = self.race(credentials.recovery, "find", lambda c: credentials.use_recovery_code(c, self.a, codes[3]))
        self.assertEqual(sorted(map(repr, got)), ["False", "True"])
        self.assertEqual(store.unused_recovery_codes(self.conn, self.a), 9)

    def test_recovery_codes_replaced_and_scoped(self):
        _, old = self.enrol(self.a)
        self.enrol(self.b)
        self.assertFalse(credentials.use_recovery_code(self.conn, self.b, old[0]))    # not Bo's
        new = credentials.new_recovery_codes(self.conn, self.a)
        self.assertFalse(credentials.use_recovery_code(self.conn, self.a, old[0]))
        self.assertTrue(credentials.use_recovery_code(self.conn, self.a, new[0].lower().replace("-", " ")))
        self.assertFalse(credentials.use_recovery_code(self.conn, self.a, new[0]))
        bo_row = store.recovery_code_rows(self.conn, self.b)[0]["id"]
        with self.assertRaises(actions.CodeUsed):                                     # another user's row id
            self.as_user(self.a, "auth.use_recovery_code", code_id=bo_row)


class FactorChange(Case):
    def test_every_change_ends_the_other_sessions_and_forgets_devices(self):
        seed, _ = self.enrol(self.a)
        bo = self.session(self.b, 100)
        credentials.remember_device(self.conn, self.b)
        changes = (lambda keep: credentials.set_password(self.conn, self.a, PW2, keep),
                   lambda keep: credentials.replace_totp(self.conn, self.a, seed,
                                                         totp.code_at(seed, totp.step_at(NOW + 90)), keep, NOW + 90),
                   lambda keep: credentials.new_recovery_codes(self.conn, self.a, keep))
        for n, change in enumerate(changes):
            keep, other = self.session(self.a, 2 * n), self.session(self.a, 2 * n + 1)
            token, _ = credentials.remember_device(self.conn, self.a)
            self.assertTrue(credentials.device_remembered(self.conn, self.a, token))
            change(keep)
            self.assertEqual(self.open_sessions(self.a), {keep}, n)
            self.assertNotIn(other, self.open_sessions(self.a))
            self.assertFalse(credentials.device_remembered(self.conn, self.a, token))
            store.end_auth_session(self.conn, store.get_auth_session(self.conn, keep)["id"], "logout")
        self.assertEqual(self.open_sessions(self.b), {bo})
        self.assertEqual(len(credentials.list_devices(self.conn, self.b)), 1)

    def test_keep_must_be_an_own_open_session_and_a_refusal_changes_nothing(self):
        credentials.set_password(self.conn, self.a, PW)
        mine, theirs = self.session(self.a, 1), self.session(self.b, 2)
        for keep in (theirs, h("nothing")):
            with self.assertRaisesRegex(store.InvalidTransition, "not an open session"):
                credentials.set_password(self.conn, self.a, PW2, keep)
        self.assertTrue(credentials.check_password(self.conn, self.a, PW))
        self.assertEqual(self.open_sessions(self.a), {mine})

    def test_clear_factors_and_revoke(self):
        _, codes = self.enrol(self.a)
        self.session(self.a, 1)
        token, _ = credentials.remember_device(self.conn, self.a)
        out = self.do("auth.clear_factors", user_id=self.a)
        self.assertEqual(out["factors"], ["password", "recovery_pepper", "totp"])
        self.assertEqual((self.open_sessions(self.a), len(out["forgotten_devices"])), (set(), 1))
        self.assertFalse(credentials.check_password(self.conn, self.a, PW))
        self.assertFalse(credentials.use_recovery_code(self.conn, self.a, codes[0]))
        self.assertFalse(credentials.device_remembered(self.conn, self.a, token))

        self.enrol(self.b)
        token, _ = credentials.remember_device(self.conn, self.b)
        self.assertEqual(credentials.find_login(self.conn, "BO")["user_id"], self.b)
        self.assertEqual(len(self.do("user.revoke", user_id=self.b)["forgotten_devices"]), 1)
        self.assertIsNone(credentials.find_login(self.conn, "bo"))
        self.assertFalse(credentials.check_password(self.conn, self.b, PW))
        self.assertFalse(credentials.device_remembered(self.conn, self.b, token))
        with self.assertRaises(actions.Forbidden):                     # a revoked user writes nothing
            self.as_user(self.b, "auth.remember_device", token_sha256=h("t"))
        with self.assertRaises(store.InvalidTransition):               # nor does the host owner for it
            self.do("auth.remember_device", user_id=self.b, token_sha256=h("t"))


class Account(Case):
    def test_usernames_are_unique_whatever_the_case(self):
        for name in ("ann", "ANN", "Ann"):
            with self.assertRaisesRegex(actions.Conflict, "taken"):
                self.person("Other", name)
        with self.assertRaises(sqlite3.IntegrityError):
            store.add_person_login(self.conn, 999, "aNN", None)
        for bad in ("", " x", "a b", "änn", "-x", "a" * 65, "ann\n", "new\n", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.person("Other", bad)

    def test_a_name_that_cannot_exist_is_an_unknown_one(self):
        for typed in ("ann\n", " ann", "\ud800", "x" * 100_000, "\0"):
            self.assertIsNone(credentials.find_login(self.conn, typed), repr(typed[:9]))
            credentials.record_failure(self.conn, typed, "192.0.2.1")
        self.assertEqual(credentials.find_login(self.conn, "ANN")["user_id"], self.a)

    def test_a_password_with_half_a_character(self):
        credentials.set_password(self.conn, self.a, PW)
        self.assertFalse(credentials.check_password(self.conn, self.a, PW + "\ud800"))
        self.assertFalse(credentials.check_password(self.conn, None, PW + "\ud800"))
        with self.assertRaises(passwords.PasswordRuleError) as c:
            credentials.set_password(self.conn, self.a, PW + "\ud800")
        self.assertEqual(c.exception.code, "bad_character")

    def test_one_client_is_one_address(self):
        key = credentials.address_key
        self.assertEqual(key("2001:db8:1:2::1"), key("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(key("2001:db8:1:2::1"), key("2001:db8:1:3::1"))
        self.assertEqual(key("::ffff:192.0.2.1"), key("192.0.2.1"))
        self.assertNotEqual(key("192.0.2.1"), key("192.0.2.2"))
        self.assertNotEqual(key("testclient"), key("other"))

    def test_failed_logins_write_one_audit_row_an_hour(self):
        start = datetime.now(timezone.utc)
        for minutes in (0, 1, 30, 61):
            with mock.patch.object(store, "_utcnow", lambda m=minutes: start + timedelta(minutes=m)), \
                    mock.patch.object(store, "now_iso", lambda m=minutes: store.iso_ms(start + timedelta(minutes=m))):
                for i in range(5):
                    credentials.record_failure(self.conn, f"name{i}", f"192.0.2.{i}")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_failures").fetchone()[0], 40)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='auth.record_failure'"
                                           ).fetchone()[0], 2)

    def test_display_zone(self):
        self.as_user(self.a, "user.set_display_tz", tz="Asia/Tokyo")
        self.assertEqual(store.get_person_login(self.conn, self.a)["display_tz"], "Asia/Tokyo")
        with self.assertRaises(ValueError):
            self.as_user(self.a, "user.set_display_tz", tz="Mars/Base")

    def test_own_sessions_and_devices(self):
        one, two = self.session(self.a, 1), self.session(self.a, 2)
        self.session(self.b, 3)
        listed = credentials.list_sessions(self.conn, self.a, one)
        self.assertEqual([(s["current"], s["user_agent"]) for s in listed], [(True, UA), (False, UA)])
        self.assertFalse([k for s in listed for k in s if "sha" in k])
        bo_session = credentials.list_sessions(self.conn, self.b)[0]["id"]
        with self.assertRaises(actions.RoleRefusal):
            self.do("auth.session_revoke", actor=f"user:{self.a}", session_id=bo_session)
        with self.assertRaises(actions.RoleRefusal):
            self.do("auth.session_revoke", actor=f"user:{self.a}", user_id=self.b)
        self.as_user(self.a, "auth.session_revoke", keep=one)
        self.assertEqual(self.open_sessions(self.a), {one})
        self.do("auth.session_revoke", actor=f"user:{self.a}", session_id=listed[0]["id"])
        self.assertEqual((self.open_sessions(self.a), len(self.open_sessions(self.b))), (set(), 1))

        tokens = [credentials.remember_device(self.conn, self.a, UA)[0] for _ in range(2)]
        other = credentials.remember_device(self.conn, self.b)[0]
        devices = credentials.list_devices(self.conn, self.a)
        self.assertEqual(sorted(devices[0]), ["created_at", "expires_at", "id", "user_agent", "user_id"])
        theirs = credentials.list_devices(self.conn, self.b)[0]["id"]
        self.assertEqual(self.as_user(self.a, "auth.forget_devices", device_id=theirs)["forgotten"], [])
        self.assertTrue(credentials.device_remembered(self.conn, self.b, other))
        self.assertFalse(credentials.device_remembered(self.conn, self.b, tokens[0]))    # not Bo's token
        self.as_user(self.a, "auth.forget_devices", device_id=devices[0]["id"])
        self.assertEqual([credentials.device_remembered(self.conn, self.a, t) for t in tokens], [False, True])
        self.as_user(self.a, "auth.forget_devices")
        self.assertEqual(credentials.list_devices(self.conn, self.a), [])

    def test_remember_device_follows_the_setting(self):
        token, expires = credentials.remember_device(self.conn, self.a)
        days = (store.parse_iso(expires) - datetime.now(timezone.utc)) / timedelta(days=1)
        self.assertAlmostEqual(days, 7, delta=0.01)
        self.do("setting.set", key="auth_remember_device_days", value=0)
        self.assertFalse(credentials.device_remembered(self.conn, self.a, token))
        self.assertEqual(credentials.list_devices(self.conn, self.a), [])

    def test_failed_logins_count_per_key_and_old_ones_go(self):
        start = datetime.now(timezone.utc)
        with mock.patch.object(store, "_utcnow", lambda: start - timedelta(hours=25)):
            credentials.record_failure(self.conn, "ann", "192.0.2.1")
        for name in ("ann", "ANN"):
            credentials.record_failure(self.conn, name, "192.0.2.2")
        times = credentials.failure_times(self.conn, credentials.account_key("Ann"))
        self.assertEqual(len(times), 2)
        self.assertEqual(len(credentials.failure_times(self.conn, credentials.address_key("192.0.2.2"))), 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_failures").fetchone()[0], 4)
        self.assertEqual(ratelimit.retry_after(times, times[-1], ratelimit.ACCOUNT), 0.0)
        self.assertEqual(actions.FAILURE_KEEP.total_seconds(),
                         max(ratelimit.ACCOUNT.horizon_s, ratelimit.IP.horizon_s))


class Who(Case):
    def test_every_new_action_has_an_entry(self):
        self.assertLessEqual(set(NEW_ACTIONS), set(actions.ACTIONS))
        self.assertEqual(permissions.mismatch(actions.ACTIONS), [])

    def test_machines_agents_task_managers_runners_and_other_users_are_refused(self):
        machine = store.add_user(self.conn, "machine", "box", "cli")["id"]
        self.conn.execute("INSERT INTO grants(user_id, scope, source, created_at, created_by) "
                          "VALUES (?, 'owner', 'manual', ?, 'cli')", (machine, store.now_iso()))
        self.conn.commit()
        base = {"user_id": self.a}
        params = {"user.create_person": {"label": "x", "username": "x"},
                  "user.set_display_tz": {**base, "tz": "UTC"},
                  "auth.record_failure": {"keys": [h("k")]}}
        self.session(self.a, 1)
        actors = [f"machine:{machine}", "agent:s1", "task-manager:s2", "dispatcher", "runner:x", f"user:{self.b}",
                  "mcp", "setup"]
        owners_too = {"user.create_person", "auth.forget_devices", "auth.session_revoke"}    # D-198
        for name in (*NEW_ACTIONS, "auth.session_revoke"):
            p = params.get(name, {**base, **{k: 1 for k in actions.ACTIONS[name].required - {"user_id"}}})
            for actor in actors:
                if actor == f"machine:{machine}" and name in owners_too:
                    continue
                with self.assertRaises(actions.Forbidden, msg=(name, actor)):
                    actions.perform(self.conn, name, p, actor=actor, via="mcp")
            if name != "auth.record_failure":
                with self.assertRaises(actions.Forbidden, msg=(name, "login")):
                    self.do(name, actor="login", **p)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 3)
        for table in ("credentials", "recovery_codes", "remembered_devices", "auth_failures"):
            self.assertEqual(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
        self.assertEqual(self.open_sessions(self.a), {h("s1")})

    def test_a_machine_owner_manages_accounts_but_no_factor(self):
        machine = store.add_user(self.conn, "machine", "box", "cli")["id"]
        other = store.add_user(self.conn, "machine", "spare", "cli")["id"]      # no grant
        self.do("grant.set", user_id=machine, scope="owner")
        self.session(self.a, 1)
        calls = (("user.create_person", {"label": "Cy", "username": "cy"}),
                 ("auth.forget_devices", {"user_id": self.a}),
                 ("auth.session_revoke", {"user_id": self.a}))
        for name, p in calls:
            with self.assertRaises(actions.Forbidden, msg=name):
                self.do(name, actor=f"machine:{other}", **p)
        for name, p in calls:
            self.do(name, actor=f"machine:{machine}", **p)
        self.assertIsNotNone(store.find_person_login(self.conn, "cy"))
        self.assertEqual(self.open_sessions(self.a), set())
        with self.assertRaisesRegex(actions.Forbidden, "plain terminal"):
            self.do("setup.mint_code", actor=f"machine:{machine}", kind="reset", user_id=self.a,
                    code_hash=h("c"), ttl_hours=1)

    def test_an_actor_string_names_its_own_kind_only(self):
        machine = store.add_user(self.conn, "machine", "box", "cli")["id"]
        for uid, scope in ((machine, "owner"), (self.a, "owner")):
            self.do("grant.set", user_id=uid, scope=scope)
        for actor, uid in ((f"user:{machine}", machine), (f"machine:{self.a}", self.a)):     # an owner's row, the wrong kind
            self.assertFalse(permissions.who_is(self.conn, actor).active)
            for name, p in (("auth.session_login", {"user_id": uid, "id_sha256": h("x"), "csrf_sha256": h("y"),
                                                    "factors": ["password"]}),
                            ("user.create_person", {"label": "x", "username": "x"}),
                            ("auth.session_revoke", {"user_id": self.b})):
                with self.assertRaises(actions.Forbidden, msg=(actor, name)):
                    self.do(name, actor=actor, **p)
        for actor in ("login\n", "cli\n", f"user:{self.a}\n", f"machine:{machine}\n", "agent:s1\n"):
            with self.assertRaisesRegex(ValueError, "bad actor"):
                self.do("auth.record_failure", actor=actor, keys=[h("k")])
            self.assertEqual(roles.parse_actor(actor).kind, "other")

    def test_an_autonomous_session_on_the_cli_changes_no_factor(self):
        with mock.patch.object(actions, "decision_autonomous", return_value=True):
            for name, p in (("user.create_person", {"label": "x", "username": "x"}),
                            ("auth.clear_factors", {"user_id": self.a}),
                            ("auth.set_password", {"user_id": self.a, "phc": "x"}),
                            ("auth.set_totp", {"user_id": self.a, "sealed": "x", "step": 1}),
                            ("auth.use_totp_step", {"user_id": self.a, "step": 1, "credential_id": 1, "version": 1}),
                            ("auth.use_recovery_code", {"user_id": self.a, "code_id": 1}),
                            ("auth.forget_devices", {"user_id": self.a}),
                            ("auth.session_revoke", {"user_id": self.a}),
                            ("setup.mint_code", {"kind": "reset", "user_id": self.a, "code_hash": h("c"), "ttl_hours": 1}),
                            ("user.set_display_tz", {"user_id": self.a, "tz": "UTC"}),
                            ("auth.remember_device", {"user_id": self.a, "token_sha256": "x"})):
                with self.assertRaisesRegex(actions.Forbidden, "autonomous", msg=name):
                    self.do(name, **p)

    def test_the_last_person_owner_stays(self):
        self.do("grant.set", user_id=self.a, scope="owner")
        self.do("grant.set", user_id=self.b, scope="owner")
        self.do("user.revoke", user_id=self.b)
        for name, p in (("grant.remove", {"user_id": self.a, "scope": "owner"}),
                        ("user.revoke", {"user_id": self.a})):
            with self.assertRaisesRegex(actions.Forbidden, "owner", msg=name):
                self.do(name, **p)
        self.do("auth.clear_factors", user_id=self.a)          # reset-auth: the owner stays an owner
        self.assertEqual(credentials.find_login(self.conn, "ann")["user_id"], self.a)


class Backup(Case):
    def test_a_code_used_after_the_backup_stays_unusable(self):
        reset = self.do("setup.mint_code", kind="reset", user_id=self.a, code_hash=h("r"), ttl_hours=1)["id"]
        first = self.do("setup.mint_code", kind="first_owner", code_hash=h("f"), ttl_hours=1)["id"]
        code = roles.new_registration_code()
        self.do("machine.code", code_sha256=roles.code_sha256(code))
        claims = ({"id": reset, "kind": "reset", "user_id": self.a}, {"id": first, "kind": "first_owner"})
        res = backup.create(os.path.join(self.tmp, "out"), self.db)
        for p in claims:                                    # used on the live install, after the backup
            self.do("setup.claim_code", **p)
        actions.register_machine(self.conn, code, "box", actor="cli", via="cli")
        db = backup.restore(res["path"], os.path.join(self.tmp, "new-data"))["db"]
        conn = store.connect(db)
        try:
            for p in claims:
                with self.assertRaises(store.InvalidTransition):
                    actions.perform(conn, "setup.claim_code", p, actor="cli", via="cli")
            with self.assertRaises(actions.RegistrationRefused):
                actions.register_machine(conn, code, "box", actor="cli", via="cli")
        finally:
            conn.close()

    def test_bundle_and_restore_keep_the_tables_and_the_seed_opens(self):
        sid = self.session(self.a, 1)
        seed, codes = self.enrol(self.a, sid)
        token, _ = credentials.remember_device(self.conn, self.a)
        credentials.record_failure(self.conn, "ann", "192.0.2.1")
        res = backup.create(os.path.join(self.tmp, "out"), self.db)
        into = os.path.join(self.tmp, "new-data")
        db = backup.restore(res["path"], into)["db"]
        for table in ("person_logins", "credentials", "recovery_codes", "remembered_devices", "auth_failures"):
            self.assertGreater(res["manifest"]["row_counts"][table], 0, table)
        masterkey.forget()
        conn = store.connect(db)
        try:
            masterkey.ensure(into, conn)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM recovery_codes").fetchone()[0], 10)
            self.assertTrue(credentials.check_password(conn, self.a, PW))
            self.assertEqual(masterkey.open(credentials.TOTP_PURPOSE,
                                            store.get_credential(conn, self.a, "totp")["secret"], str(self.a)), seed)
            self.assertTrue(credentials.use_recovery_code(conn, self.a, codes[0]))
            # the copy still held them open: whoever was signed out since the backup must not be back in
            self.assertIsNotNone(store.get_remembered_device(conn, h(token)))
            self.assertFalse(credentials.device_remembered(conn, self.a, token))
            self.assertEqual(store.open_auth_sessions(conn, self.a), [])
            self.assertEqual(store.get_auth_session(conn, sid)["end_reason"], "revoked")
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
