#!/usr/bin/env python3
"""Tests for the stored side of passkeys (phase 6b P2, docs/phase6b_plan.md §3.2, §3.3, §3.5; D-159, D-293):
store.py's PASSKEY_SCHEMA and the users' WebAuthn handles, actions.py's auth.mds_store, auth.challenge_* and
passkey.*, dashboard/passkey_store.py, dashboard/mds_cache.py, the CLI and the runner job's condition. Offline
(auth_testkit's soft authenticator and test MDS blobs).
Needs the venv (fido2): .venv/bin/python -m unittest test_passkey_store
"""
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import store  # noqa: E402

_MISSING = [m for m in ("fido2", "cryptography", "httpx2") if importlib.util.find_spec(m) is None]
SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'fido2'} (not {sys.executable}): "
        "run with .venv/bin/python -m unittest test_passkey_store") if _MISSING or sys.version_info < (3, 12) else ""
if not SKIP:
    import auth_testkit as kit  # noqa: E402
    import runner  # noqa: E402
    from dashboard import mds_cache, passkey_store  # noqa: E402
    from dashboard.auth import mds, passkeys  # noqa: E402
    from tools import afclaude_auth  # noqa: E402

AAGUID = b"\x11" * 16
NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)


def classification(kind="hardware"):
    synced = kind == "synced"
    return passkeys.Classification(
        kind=kind, reason="backup_eligible" if synced else "mds_verified", aaguid=kit.uuid_str(AAGUID),
        backup_eligible=synced, backed_up=synced, attestation_format="packed", sign_count=0,
        mds_serial=None if synced else 291, mds_description=None if synced else "Test Security Key", mds_key_id=None)


@unittest.skipIf(bool(SKIP), SKIP)
class Case(unittest.TestCase):
    """A temp database with two persons with a login (self.a, self.b)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-pk-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "afclaude.db")
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)
        self.a, self.b = self.person("A", "alice"), self.person("B", "bob")
        self.sent = []

    def send(self, subject, body):
        self.sent.append((subject, body))

    def do(self, name, actor="cli", **params):
        return actions.perform(self.conn, name, params, actor=actor, via="cli" if actor == "cli" else "dashboard")

    def person(self, label, username):
        return self.do("user.create_person", label=label, username=username)["user_id"]

    def at(self, delta):
        """The clock `delta` from now."""
        return mock.patch.object(store, "_utcnow", return_value=datetime.now(timezone.utc) + delta)

    def register(self, uid, kind="hardware", cred=None, **kw):
        cred = cred or os.urandom(32)
        out = passkey_store.register(self.conn, uid, classification(kind), credential_id=cred,
                                     public_key=b"\x05" * 77, transports=["usb"], send=self.send, **kw)
        return out["passkey"]["id"], cred

    def device(self, uid):
        with store.transaction(self.conn):
            store.add_remembered_device(self.conn, uid, os.urandom(32).hex(),
                                        store.iso_ms(datetime.now(timezone.utc) + timedelta(days=7)), None)

    def devices(self, uid):
        return len(store.open_remembered_devices(self.conn, uid))

    def audit_text(self):
        return json.dumps([dict(r) for r in self.conn.execute("SELECT * FROM audit_log")])


class Handles(Case):
    def test_new_and_existing_users_get_distinct_random_handles(self):
        first = [store.webauthn_handle(self.conn, u) for u in (self.a, self.b)]
        self.assertEqual({len(h) for h in first}, {store.WEBAUTHN_HANDLE_BYTES})
        self.assertNotEqual(*first)
        # an existing database: its users have none until init
        with store.transaction(self.conn):
            self.conn.execute("UPDATE users SET webauthn_handle=NULL")
        store.init(self.conn)
        again = [store.webauthn_handle(self.conn, u) for u in (self.a, self.b)]
        self.assertNotEqual(*again)
        self.assertEqual({len(h) for h in again}, {store.WEBAUTHN_HANDLE_BYTES})
        store.init(self.conn)
        self.assertEqual(again, [store.webauthn_handle(self.conn, u) for u in (self.a, self.b)])

    def test_not_in_user_rows(self):
        self.assertNotIn("webauthn_handle", store.get_user(self.conn, self.a))
        self.assertTrue(all("webauthn_handle" not in u for u in store.list_users(self.conn)))


class Challenges(Case):
    def begin(self, session="s1", purpose="stepup", user=None, **kw):
        return passkey_store.begin_challenge(self.conn, session_id=session, purpose=purpose, uv="required",
                                             user_id=user, **kw)

    def claim(self, session="s1", purpose="stepup", user=None, conn=None):
        return passkey_store.claim_challenge(conn or self.conn, session_id=session, purpose=purpose, user_id=user)

    def test_single_use_and_replaced(self):
        old = self.begin(user=self.a)
        new = self.begin(user=self.a)
        got = self.claim(user=self.a)
        self.assertEqual((got.challenge, got.uv, got.user_id), (new, "required", self.a))
        self.assertNotEqual(old, new)
        with self.assertRaises(actions.Conflict):
            self.claim(user=self.a)

    def test_bound_to_session_purpose_and_user(self):
        self.begin(user=self.a)
        for kw in ({"session": "s2", "user": self.a}, {"purpose": "register", "user": self.a},
                   {"user": self.b}, {"purpose": "login"}, {"purpose": "setup"}):
            with self.subTest(kw), self.assertRaises(actions.Conflict):
                self.claim(**kw)
        self.claim(user=self.a)                       # none of them used it up

    def test_expires(self):
        self.begin(purpose="login")
        with self.at(actions.CHALLENGE_TTL + timedelta(seconds=1)), self.assertRaises(actions.Conflict):
            self.claim(purpose="login")

    def test_who_may(self):
        h = passkey_store.session_hash("s1")
        for actor, params in (("user:%d" % self.a, {"purpose": "login"}), ("login", {"purpose": "stepup",
                                                                                    "user_id": self.a}),
                              ("user:%d" % self.a, {"purpose": "stepup", "user_id": self.b}),
                              ("agent:x", {"purpose": "login"}), ("task-manager:x", {"purpose": "login"})):
            with self.subTest(actor=actor, **params), self.assertRaises((actions.Forbidden, actions.RoleRefusal)):
                self.do("auth.challenge_begin", actor=actor, session_sha256=h, challenge="00" * 32, uv="required",
                        **params)

    def test_two_racing_claims_have_one_winner(self):
        for _ in range(5):
            self.begin(purpose="login")
            barrier, results = threading.Barrier(2), []

            def run():
                conn = store.connect(self.db)
                try:
                    barrier.wait(10)
                    results.append(self.claim(purpose="login", conn=conn))
                except actions.Conflict:
                    results.append(None)
                finally:
                    conn.close()
            threads = [threading.Thread(target=run) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(sorted(r is None for r in results), [False, True])

    def test_pruned_after_a_day(self):
        self.begin(session="old", purpose="login")
        with self.at(actions.CHALLENGE_TTL + actions.CHALLENGE_KEEP + timedelta(minutes=1)):
            self.begin(session="new", purpose="login")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_challenges").fetchone()[0], 1)

    def test_only_the_newest_are_kept(self):
        with mock.patch.object(actions, "CHALLENGE_MAX", 3):
            for i in range(6):
                self.begin(session=f"s{i}", purpose="login")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_challenges").fetchone()[0], 3)
        self.claim(session="s5", purpose="login")
        with self.assertRaises(actions.Conflict):
            self.claim(session="s2", purpose="login")

    def test_public_pages_are_audited_once_an_hour(self):
        for i in range(5):
            self.begin(session=f"s{i}", purpose="login")
            self.claim(session=f"s{i}", purpose="login")
        n = self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'auth.challenge%'").fetchone()[0]
        self.assertEqual(n, 2)


class Passkeys(Case):
    def usable(self, cred):
        return passkey_store.usable(self.conn, cred)

    def test_hardware_is_usable_at_once(self):
        self.device(self.a)
        self.device(self.b)
        pid, cred = self.register(self.a)
        row = self.usable(cred)
        self.assertEqual((row["id"], row["label"], row["pending_until"], row["kind"]),
                         (pid, "Test Security Key", None, "hardware"))
        self.assertEqual((self.devices(self.a), self.devices(self.b)), (0, 1))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("alice", self.sent[0][1])
        audit = self.audit_text()
        self.assertNotIn(cred.hex(), audit)
        self.assertNotIn("05" * 77, audit)

    def test_unnamed_passkeys_can_be_told_apart(self):
        rows = [self.register(self.a, "synced")[0] for _ in range(3)]
        labels = {r["id"]: r["label"] for r in store.list_passkeys(self.conn, self.a)}
        self.assertEqual([labels[i] for i in rows], ["Passkey", "Passkey 2", "Passkey 3"])
        # another person's don't count, a gap is filled, and a long name keeps its number within the limit
        self.register(self.b, "synced")
        self.assertEqual(store.list_passkeys(self.conn, self.b)[0]["label"], "Passkey")
        passkey_store.remove(self.conn, self.a, rows[1], send=self.send)
        self.assertEqual(actions._free_passkey_name(self.conn, self.a, "Passkey"), "Passkey 2")
        passkey_store.rename(self.conn, self.a, rows[0], "x" * actions.LABEL_MAX)
        self.assertEqual(actions._free_passkey_name(self.conn, self.a, "x" * 500), "x" * (actions.LABEL_MAX - 2) + " 2")

    def test_synced_is_pending_until_confirmed(self):
        pid, cred = self.register(self.a, "synced")
        self.assertIsNone(self.usable(cred))
        self.assertEqual(store.list_passkeys(self.conn, self.a, usable=True), [])
        self.assertEqual([r["id"] for r in store.list_passkeys(self.conn, self.a)], [pid])
        self.device(self.a)
        passkey_store.confirm(self.conn, self.a, pid, send=self.send)
        self.assertEqual(self.usable(cred)["label"], "Passkey")
        self.assertEqual((self.devices(self.a), len(self.sent)), (0, 2))
        with self.assertRaises(actions.Conflict):
            passkey_store.confirm(self.conn, self.a, pid, send=self.send)

    def test_pending_expires(self):
        pid, cred = self.register(self.a, "synced")
        with self.at(actions.PASSKEY_PENDING + timedelta(seconds=1)):
            self.assertEqual(store.list_passkeys(self.conn, self.a), [])
            with self.assertRaises(store.NotFound):
                passkey_store.confirm(self.conn, self.a, pid, send=self.send)
            self.register(self.a, "synced", cred)     # the credential id is free again
        self.assertEqual(len(store.list_passkeys(self.conn, self.a)), 1)

    def test_credential_id_is_unique_across_users(self):
        _, cred = self.register(self.a)
        for uid in (self.a, self.b):
            with self.assertRaises(actions.Conflict):
                self.register(uid, cred=cred)

    def test_refused_classification_is_not_saved(self):
        with self.assertRaises(ValueError):
            passkey_store.register(self.conn, self.a, classification("refused"), credential_id=b"c" * 32,
                                   public_key=b"k" * 77, send=self.send)
        self.assertEqual(store.list_passkeys(self.conn, self.a), [])

    def test_rename_and_remove_own_only(self):
        pid, cred = self.register(self.a)
        with self.assertRaises(store.NotFound):
            passkey_store.remove(self.conn, self.b, pid, send=self.send)
        passkey_store.rename(self.conn, self.a, pid, "Blue key")
        self.assertEqual(self.usable(cred)["label"], "Blue key")
        self.assertEqual(len(self.sent), 1)               # a new name alerts nobody
        with store.transaction(self.conn):                # another way in, so the only key may go
            for kind in ("password", "totp"):
                store.put_credential(self.conn, self.a, kind, "x")
        self.device(self.a)
        passkey_store.remove(self.conn, self.a, pid, send=self.send)
        self.assertEqual((store.find_passkey(self.conn, cred), self.devices(self.a), len(self.sent)), (None, 0, 2))

    def test_nobody_else_reaches_them(self):
        pid, _ = self.register(self.a)
        with store.transaction(self.conn):
            machine = store.add_user(self.conn, "machine", "box", "cli")["id"]
            self.conn.execute("INSERT INTO grants(user_id, scope, source, created_at, created_by) "
                              "VALUES (?, 'owner', 'manual', ?, 'cli')", (machine, store.now_iso()))
        for actor in (f"user:{self.b}", f"machine:{machine}", "agent:s1", "task-manager:s2", "dispatcher",
                      "runner:x", "login", "setup", "cli", "web", "mcp"):
            # invented results of checks: a "verified hardware" key of the caller's own, a counter that passed
            invented = {"credential_id": "ab" * 32, "public_key": "cd" * 77, "sign_count": 0, "kind": "hardware",
                        "aaguid": "x", "reason": "mds_verified", "backup_eligible": False, "backed_up": False,
                        "attestation_format": "packed"}
            with self.subTest(actor=actor, name="passkey.register"), \
                    self.assertRaises((actions.Forbidden, actions.RoleRefusal)):
                self.do("passkey.register", actor=actor, user_id=self.a, **invented)
            for name, extra in (("passkey.remove", {}), ("passkey.confirm", {}), ("passkey.rename", {"label": "x"}),
                                ("passkey.used", {"old_count": 0, "sign_count": 1, "backed_up": False})):
                with self.subTest(actor=actor, name=name), \
                        self.assertRaises((actions.Forbidden, actions.RoleRefusal)):
                    self.do(name, actor=actor, user_id=self.a, passkey_id=pid, **extra)
        with self.assertRaises(actions.Forbidden):        # an autonomous session posing as the person
            actions.perform(self.conn, "passkey.remove", {"user_id": self.a, "passkey_id": pid},
                            actor=f"user:{self.a}", via="cli", autonomous=True)
        self.assertEqual(len(store.list_passkeys(self.conn, self.a)), 1)

    def test_assertions(self):
        pid, cred = self.register(self.a)
        row = self.usable(cred)
        self.assertEqual(passkey_store.stored(row).sign_count, 0)

        def check(ok=True, disable=False, count=7):
            return passkeys.AssertionCheck(ok, "ok_hardware" if ok else "counter_not_increased",
                                           "hardware" if ok else None, count, False, disable, disable)
        passkey_store.assertion_checked(self.conn, row, check(), send=self.send)
        self.assertEqual(self.usable(cred)["sign_count"], 7)
        with self.assertRaises(actions.Conflict):         # compared with the old counter
            passkey_store.assertion_checked(self.conn, row, check(count=8), send=self.send)
        self.device(self.a)
        passkey_store.assertion_checked(self.conn, row, check(ok=False, disable=True), send=self.send)
        self.assertIsNone(self.usable(cred))
        self.assertEqual(store.get_passkey(self.conn, pid)["disabled_why"], "counter_not_increased")
        self.assertEqual((self.devices(self.a), len(self.sent)), (0, 2))
        passkey_store.assertion_checked(self.conn, row, check(ok=False, disable=True), send=self.send)
        self.assertEqual(len(self.sent), 2)               # off already

    def test_reset_auth_removes_passkeys_and_challenges(self):
        self.register(self.a)
        self.register(self.b)
        passkey_store.begin_challenge(self.conn, session_id="s", purpose="stepup", uv="required", user_id=self.a)
        out = self.do("auth.clear_factors", user_id=self.a)
        self.assertEqual(out["passkeys"], 1)
        self.assertEqual(store.list_passkeys(self.conn, self.a), [])
        self.assertEqual(len(store.list_passkeys(self.conn, self.b)), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_challenges").fetchone()[0], 0)


class WaysIn(Case):
    """The last way in (phase 6b P8, D-293): refused to remove, security-key-only allowed."""

    def have(self, *kinds, uid=None):
        """Factors present; only their presence counts here."""
        with store.transaction(self.conn):
            for kind in kinds:
                store.put_credential(self.conn, uid or self.a, kind, "x")

    def remove(self, pid, conn=None):
        passkey_store.remove(conn or self.conn, self.a, pid, send=self.send)

    def refused(self, pid):
        sent = len(self.sent)
        self.device(self.a)
        before = self.devices(self.a)
        with self.assertRaises(actions.LastWayIn):
            self.remove(pid)
        self.assertIsNotNone(store.get_passkey(self.conn, pid))
        self.assertEqual((self.devices(self.a), len(self.sent)), (before, sent))     # nothing happened

    def test_security_key_only(self):
        first, _ = self.register(self.a)
        self.refused(first)
        second, _ = self.register(self.a)
        self.remove(first)
        self.refused(second)

    def test_password_needs_a_second_step(self):
        pid, _ = self.register(self.a)
        self.have("password", "recovery_pepper")          # recovery codes are no way in of their own
        self.refused(pid)
        self.have("totp")
        self.remove(pid)
        self.assertEqual(actions.ways_in(self.conn, self.a), ["password"])

    def test_synced_passkey(self):
        pid, _ = self.register(self.a, "synced")
        passkey_store.confirm(self.conn, self.a, pid, send=self.send)
        self.have("password")
        self.assertEqual(actions.ways_in(self.conn, self.a), ["password"])
        self.refused(pid)
        other, _ = self.register(self.a, "synced")
        passkey_store.confirm(self.conn, self.a, other, send=self.send)
        self.remove(pid)
        self.refused(other)
        self.have("totp")
        self.assertEqual(actions.ways_in(self.conn, self.a), ["password", "passkey_synced"])
        self.remove(other)

    def test_pending_and_disabled_ones_can_always_go(self):
        key, _ = self.register(self.a)
        pending, _ = self.register(self.a, "synced")
        self.remove(pending)
        off, _ = self.register(self.a)
        self.do("passkey.disable", actor=f"user:{self.a}", user_id=self.a, passkey_id=off, reason="test")
        self.remove(off)
        self.refused(key)

    def test_provider_link_counts_while_the_provider_is_on(self):
        pid, _ = self.register(self.a)
        with store.transaction(self.conn):
            store.add_identity(self.conn, self.a, "https://idp.example", "sub-1", None, None)
        real = actions.get_setting
        on = {"auth_oidc_enabled": False, "auth_oidc_issuer": "https://idp.example"}
        with mock.patch.object(actions, "get_setting", lambda conn, key: on.get(key, real(conn, key))):
            self.refused(pid)
            on.update(auth_oidc_enabled=True, auth_oidc_issuer="https://other.example")
            self.refused(pid)
            on.update(auth_oidc_issuer="https://idp.example")
            self.remove(pid)

    def test_two_removals_at_once_leave_one(self):
        for _ in range(5):
            ids = [r["id"] for r in store.list_passkeys(self.conn, self.a)]
            while len(ids) < 2:
                ids.append(self.register(self.a)[0])
            barrier, results = threading.Barrier(2), []

            def run(pid):
                conn = store.connect(self.db)
                try:
                    barrier.wait(10)
                    self.remove(pid, conn)
                    results.append("removed")
                except actions.LastWayIn:
                    results.append("refused")
                finally:
                    conn.close()
            threads = [threading.Thread(target=run, args=(pid,)) for pid in ids]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(sorted(results), ["refused", "removed"])
            self.assertEqual(len(store.list_passkeys(self.conn, self.a)), 1)


class Cap(Case):
    def test_at_most_passkeys_max(self):
        with mock.patch.object(actions, "PASSKEYS_MAX", 3):
            first, _ = self.register(self.a)
            self.register(self.a, "synced")               # a waiting one counts
            self.register(self.a)
            sent = len(self.sent)
            with self.assertRaises(actions.PasskeyLimit):
                self.register(self.a)
            self.assertEqual((len(store.list_passkeys(self.conn, self.a)), len(self.sent)), (3, sent))
            self.register(self.b)                         # per person
            passkey_store.remove(self.conn, self.a, first, send=self.send)
            self.register(self.a)

    def test_the_number(self):
        self.assertEqual(actions.PASSKEYS_MAX, 20)


class ResetUser(Case):
    """auth.reset_user (phase 6b P8, §3.9; D-439): who may reset whom, and what goes."""

    def setUp(self):
        super().setUp()
        self.owner = self.person("Olga", "olga")
        self.grant(self.owner, "owner")
        self.register(self.a)
        with store.transaction(self.conn):
            store.put_credential(self.conn, self.a, "password", "x")
            store.add_identity(self.conn, self.a, "https://idp.example", "sub-a", None, None)
        self.device(self.a)

    def grant(self, uid, scope):
        with store.transaction(self.conn):
            self.conn.execute("INSERT INTO grants(user_id, scope, source, created_at, created_by) "
                              "VALUES (?, ?, 'manual', ?, 'cli')", (uid, scope, store.now_iso()))

    def reset(self, uid, actor=None, via="dashboard", **kw):
        return actions.perform(self.conn, "auth.reset_user", {"user_id": uid},
                               actor=actor or f"user:{self.owner}", via=via, **kw)

    def state(self, uid):
        return (len(store.list_passkeys(self.conn, uid)), store.get_credential(self.conn, uid, "password") is not None,
                store.has_identity(self.conn, uid, "https://idp.example"), self.devices(uid))

    def test_factors_go_grants_stay(self):
        self.grant(self.a, "owner")                       # another owner can be reset: D-183's guard is about grants
        passkey_store.begin_challenge(self.conn, session_id="s", purpose="stepup", uv="required", user_id=self.a)
        grants = self.conn.execute("SELECT * FROM grants ORDER BY id").fetchall()
        out = self.reset(self.a)
        self.assertEqual((out["factors"], out["passkeys"], out["forgotten_devices"] != []),
                         (["oidc", "password"], 1, True))
        self.assertEqual(self.state(self.a), (0, False, False, 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_challenges").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT * FROM grants ORDER BY id").fetchall(), grants)
        self.assertEqual(len(out["alerts"]), 1)
        self.assertIn("alice", out["alerts"][0]["body"])
        self.assertIn("Olga", out["alerts"][0]["body"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='auth.reset_user' "
                                           "AND actor=?", (f"user:{self.owner}",)).fetchone()[0], 1)
        self.assertEqual(self.reset(self.a)["alerts"], [])                          # nothing left: nothing to tell

    def test_an_open_reset_link_ends(self):
        link = actions.perform(self.conn, "setup.mint_code", {"kind": "reset", "code_hash": "a" * 64, "ttl_hours": 1,
                                                              "user_id": self.a}, actor="cli", via="cli")
        self.reset(self.a)
        with self.assertRaises(store.InvalidTransition):
            actions.perform(self.conn, "setup.claim_code", {"id": link["id"], "kind": "reset", "user_id": self.a},
                            actor="setup", via="dashboard")

    def test_revoked_users_links_stay(self):
        with store.transaction(self.conn):
            self.conn.execute("UPDATE users SET revoked_at=? WHERE id=?", (store.now_iso(), self.a))
        self.assertEqual(self.reset(self.a)["factors"], ["password"])
        self.assertTrue(store.has_identity(self.conn, self.a, "https://idp.example"))

    def test_who_may_not(self):
        with store.transaction(self.conn):
            machine = store.add_user(self.conn, "machine", "box", "cli")["id"]
        self.grant(machine, "owner")
        before = self.state(self.a)
        refused = (actions.Forbidden, actions.RoleRefusal)
        for actor, via in ((f"user:{self.b}", "dashboard"),                  # no owner
                           (f"machine:{machine}", "dashboard"), (f"machine:{machine}", "mcp"),
                           ("cli", "cli"), ("cli", "mcp"), (f"user:{self.owner}", "cli"),
                           (f"user:{self.owner}", "mcp"), ("agent:s1", "mcp"), ("task-manager:s2", "cli"),
                           ("login", "dashboard"), ("setup", "dashboard")):
            with self.subTest(actor=actor, via=via), self.assertRaises(refused):
                self.reset(self.a, actor=actor, via=via)
        with self.assertRaises(actions.Forbidden):
            self.reset(self.a, autonomous=True)
        with self.assertRaises(actions.Forbidden):                              # not one's own account
            self.reset(self.owner)
        self.assertEqual(self.state(self.a), before)


class MdsCache(Case):
    def setUp(self):
        super().setUp()
        self.pki = kit.Pki()
        self.alerts, self.fetches = [], 0

    def refresh(self, no, at=NOW, actor="cli", **kw):
        entry = kit.entry(aaguid=kit.uuid_str(AAGUID), roots=[kit.der(kit.AttestationCa(AAGUID).root)])
        blob = kit.make_blob(kit.payload([entry], no=no), self.pki.leaf_key, self.pki.x5c)

        def fetcher():
            self.fetches += 1
            return blob
        return mds_cache.refresh(self.conn, actor=actor, via="cli", fetcher=fetcher, root=self.pki.root, now=at,
                                 alert=lambda s, b: self.alerts.append(s), **kw)

    def test_new_unchanged_newer_and_rollback(self):
        self.assertIsNone(mds_cache.current_list(self.conn))
        self.assertEqual(self.refresh(300, actor="runner:mds").outcome, "new")
        self.assertEqual(self.refresh(300, at=NOW + timedelta(days=1)).outcome, "unchanged")
        got = mds_cache.current_list(self.conn)
        self.assertEqual((got.serial, got.verified_at), (300, NOW + timedelta(days=1)))
        self.assertIsNotNone(got.by_aaguid(mds.Aaguid.parse(kit.uuid_str(AAGUID))))
        self.assertEqual(self.refresh(301, at=NOW + timedelta(days=2)).outcome, "new")
        with self.assertRaises(mds.MdsRollback):
            self.refresh(299, at=NOW + timedelta(days=3))
        self.assertEqual(self.alerts, [mds.ALERT_SUBJECT])
        self.assertEqual(store.mds_state(self.conn)["serial"], 301)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM mds_cache").fetchone()[0], 1)

    def test_refused_before_the_fetch(self):
        for kw in ({"autonomous": True}, {"actor": "agent:x"}, {"actor": f"user:{self.a}"}):
            with self.subTest(**kw), self.assertRaises((actions.Forbidden, actions.RoleRefusal)):
                self.refresh(300, **kw)
        self.assertEqual(self.fetches, 0)

    def test_max_age_setting(self):
        self.assertEqual(mds_cache.max_age_days(self.conn), 30)

    def test_runner_job_waits_for_a_login_and_a_stored_list(self):
        pending = runner.POLL_PENDING["mds_refresh"]
        self.assertFalse(pending(self.conn, NOW + timedelta(days=9)))     # a login, no list: passkeys unused
        self.refresh(300)
        self.assertFalse(pending(self.conn, NOW + timedelta(hours=23)))
        self.assertTrue(pending(self.conn, NOW + timedelta(hours=25)))
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM person_logins")
        self.assertFalse(pending(self.conn, NOW + timedelta(hours=25)))

    def test_cli(self):
        result = mds.RefreshResult("unchanged", 300, NOW, 0.1, None, (), ())
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mds_cache, "refresh", return_value=result) as refresh, redirect_stdout(out):
            self.assertEqual(afclaude_auth.main(["--db", self.db, "mds-refresh"]), 0)
        self.assertIn("serial 300", out.getvalue())
        self.assertEqual(refresh.call_args.kwargs["via"], "cli")
        with mock.patch.object(mds_cache, "refresh", side_effect=mds.MdsError("fetch", "no")), redirect_stderr(err):
            self.assertEqual(afclaude_auth.main(["--db", self.db, "mds-refresh"]), 1)
        self.assertIn("MdsError", err.getvalue())


if __name__ == "__main__":
    unittest.main()
