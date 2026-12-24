#!/usr/bin/env python3
"""Tests for dashboard/auth/mds.py (phase 6b P1, docs/phase6b_plan.md §3.2): the pinned root, the
blob's chain (test CA hierarchy incl. the cross-certificate shape of FIDO's R3 -> R46 move, dates,
the host name), the JWS signature and algorithms, the payload, the serial rule, the cache record,
the entry filter, both stale rules, fetch() against a mock transport, refresh()'s alert on failure.

Offline (synthetic blobs from auth_testkit). One live check against FIDO's real blob runs only with
AFCLAUDE_LIVE_MDS=1 (one GET; FIDO allows one an hour).

Needs the project venv (fido2, cryptography, httpx2; Python 3.12):
    .venv/bin/python -m unittest test_mds
"""
import functools
import importlib.util
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)

import actions  # noqa: E402
import runner  # noqa: E402
import runner_jobs  # noqa: E402
import store  # noqa: E402

REAL_CONNECT = store.connect
# Like test_dashboard: under another interpreter every test here is skipped with the reason, so a
# combined `python3 -m unittest discover` stays green.
_MISSING = [m for m in ("fido2", "cryptography", "httpx2") if importlib.util.find_spec(m) is None]
SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'fido2'} (not {sys.executable}): "
        "run with .venv/bin/python -m unittest test_mds") if _MISSING or sys.version_info < (3, 12) else ""
LIVE = os.environ.get("AFCLAUDE_LIVE_MDS") == "1"

if not SKIP:
    import hashlib

    import httpx2
    from cryptography.hazmat.primitives import serialization
    from fido2.mds3 import MetadataBlobPayloadEntry

    import auth_testkit as kit
    from dashboard import mds_cache
    from dashboard.auth import mds

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)
AAGUID = "11111111-1111-1111-1111-111111111111"


@unittest.skipIf(bool(SKIP), SKIP)
class PinnedRoot(unittest.TestCase):
    def test_root_file_matches_pin(self):
        with open(mds.ROOT_PATH, "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), mds.ROOT_SHA256)
        root = mds.pinned_root()
        self.assertIn("GlobalSign Root R46", root.subject.rfc4514_string())
        self.assertEqual(root.subject, root.issuer)
        self.assertEqual(root.not_valid_after_utc.year, 2046)

    def test_tampered_root_refused(self):
        with tempfile.NamedTemporaryFile(suffix=".der", delete=False) as fh:
            fh.write(kit.der(kit.Pki().root))
        try:
            with self.assertRaises(mds.MdsError) as ctx:
                mds.pinned_root(fh.name)
            self.assertEqual(ctx.exception.code, "root_mismatch")
        finally:
            os.unlink(fh.name)


@unittest.skipIf(bool(SKIP), SKIP)
class VerifyBlob(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pki = kit.Pki()
        cls.body = kit.payload([kit.entry(aaguid=AAGUID)])

    def verify(self, blob, root=None, **kw):
        return mds.verify_blob(blob, now=kw.pop("now", NOW), root=root or self.pki.root, **kw)

    def refused(self, code, blob, **kw):
        with self.assertRaises(mds.MdsError) as ctx:
            self.verify(blob, **kw)
        self.assertEqual(ctx.exception.code, code, str(ctx.exception))

    def test_valid_chain(self):
        blob = kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c)
        vb = self.verify(blob)
        self.assertEqual((vb.serial, vb.next_update, len(vb.payload.entries)), (291, date(2026, 11, 1), 1))
        self.assertEqual(vb.sha256, hashlib.sha256(blob).hexdigest())
        self.assertEqual(len(vb.chain), 3)

    def test_cross_certificate_in_x5c(self):
        # the live shape: leaf, intermediate, and the new root cross-signed by the old one
        blob = kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c + [self.pki.cross])
        self.assertEqual(self.verify(blob).serial, 291)

    def test_x5c_order_does_not_matter(self):
        blob = kit.make_blob(self.body, self.pki.leaf_key, [self.pki.leaf, self.pki.cross, self.pki.intermediate])
        self.assertEqual(self.verify(blob).serial, 291)

    def test_rs256(self):
        pki = kit.Pki(leaf_rsa=True)
        blob = kit.make_blob(self.body, pki.leaf_key, pki.x5c, alg="RS256")
        self.assertEqual(self.verify(blob, root=pki.root).serial, 291)

    def test_wrong_root(self):
        self.refused("chain", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c), root=kit.Pki().root)

    def test_old_root_anchors_only_through_the_cross_certificate(self):
        # the shape fido2's strict-order check can't follow; path building can, either way
        blob = kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c + [self.pki.cross])
        self.assertEqual(self.verify(blob, root=self.pki.old_root).serial, 291)
        self.refused("chain", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c), root=self.pki.old_root)

    def test_pinned_root_refuses_test_chain(self):
        with self.assertRaises(mds.MdsError) as ctx:
            mds.verify_blob(kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c), now=NOW)
        self.assertEqual(ctx.exception.code, "chain")

    def test_expired_intermediate(self):
        pki = kit.Pki(int_end=NOW - timedelta(days=1))
        self.refused("chain", kit.make_blob(self.body, pki.leaf_key, pki.x5c), root=pki.root)

    def test_not_yet_valid_at_time(self):
        self.refused("chain", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c),
                     now=NOW - timedelta(days=60))

    def test_missing_intermediate(self):
        self.refused("chain", kit.make_blob(self.body, self.pki.leaf_key, [self.pki.leaf]))

    def test_wrong_host(self):
        pki = kit.Pki(host="mds.example.test")
        self.refused("chain", kit.make_blob(self.body, pki.leaf_key, pki.x5c), root=pki.root)

    def test_bad_signature(self):
        blob = kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c)
        h, p, s = blob.split(b".")
        other = kit.make_blob(kit.payload([], no=999), self.pki.leaf_key, self.pki.x5c).split(b".")[1]
        self.refused("bad_signature", b".".join([h, other, s]))

    def test_signed_by_another_key(self):
        self.refused("bad_signature", kit.make_blob(self.body, kit.ec_key(), self.pki.x5c))

    def test_algorithms_refused(self):
        for alg in ("none", "HS256", "ES384", "PS256"):
            with self.subTest(alg=alg):
                self.refused("bad_alg", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c, alg=alg))

    def test_alg_key_mismatch(self):
        self.refused("bad_key", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c,
                                              header={"alg": "RS256"}))

    def test_malformed(self):
        good = kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c)
        h, p, s = good.split(b".")
        self.refused("malformed", h + b"." + p)
        self.refused("malformed", kit.b64url(b"{not json") + b"." + p + b"." + s)
        self.refused("malformed", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c, header={"x5c": []}))
        self.refused("malformed", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c, header={"crit": ["b64"]}))
        self.refused("malformed", kit.make_blob(self.body, self.pki.leaf_key, self.pki.x5c, header={"x5c": ["@@"]}))

    def test_malformed_payload(self):
        for raw in (b"not json", b"[]", b'{"no": 1}'):
            with self.subTest(raw=raw):
                self.refused("payload_malformed",
                             kit.make_blob({}, self.pki.leaf_key, self.pki.x5c, raw_payload=raw))
        for body in (kit.payload(["not an object"]), {k: v for k, v in kit.payload([]).items() if k != "nextUpdate"},
                     dict(kit.payload([]), no="many")):
            with self.subTest(body=body):
                self.refused("payload_malformed", kit.make_blob(body, self.pki.leaf_key, self.pki.x5c))

    def test_unparseable_entry_skipped_as_warning(self):
        # live since 2026: a passkey-provider statement (a password manager's) leaves out two fields
        # fido2 2.2.1 requires; that entry is left out (unknown model), the rest of the list stands
        other = "22222222-2222-2222-2222-222222222222"
        body = kit.payload([kit.entry(aaguid=AAGUID),
                            kit.entry(aaguid=other, drop=("userVerificationDetails", "attachmentHint"),
                                      key_protection=("software",), multi_device="explicit",
                                      description="Some Password Manager"),
                            kit.entry(key_ids=[b"\x44" * 20], drop=("keyProtection",),
                                      statuses=("FIDO_CERTIFIED", "REVOKED"))])
        vb = self.verify(kit.make_blob(body, self.pki.leaf_key, self.pki.x5c))
        self.assertEqual([str(e.aaguid) for e in vb.payload.entries], [AAGUID])
        self.assertEqual([(s.aaguid, s.description, s.problem_statuses) for s in vb.skipped],
                         [(other, "Some Password Manager", ()), (None, "Test Security Key", ("REVOKED",))])
        self.assertIn("TypeError", vb.skipped[0].reason)
        self.assertEqual(vb.skipped[1].key_ids, ("44" * 20,))
        lst = mds.load_record(mds.to_record(vb, NOW))      # the warnings come back with the cached list
        self.assertEqual(lst.skipped, vb.skipped)
        self.assertEqual(lst.skipped_for(mds.Aaguid.parse(other)), vb.skipped[0])
        self.assertEqual(lst.skipped_for(mds.Aaguid.NONE, [b"\x44" * 20]), vb.skipped[1])
        self.assertIsNone(lst.skipped_for(mds.Aaguid.parse(AAGUID)))


@unittest.skipIf(bool(SKIP), SKIP)
class SerialAndRecord(unittest.TestCase):
    def test_serial_rule(self):
        self.assertEqual(mds.check_serial(5, None), "new")
        self.assertEqual(mds.check_serial(6, 5), "new")
        self.assertEqual(mds.check_serial(5, 5), "unchanged")
        with self.assertRaises(mds.MdsRollback):
            mds.check_serial(4, 5)

    def test_record_round_trip(self):
        pki = kit.Pki()
        vb = mds.verify_blob(kit.make_blob(kit.payload([kit.entry(aaguid=AAGUID)] * 3), pki.leaf_key, pki.x5c),
                             now=NOW, root=pki.root)
        rec = mds.to_record(vb, NOW)
        self.assertEqual((rec.serial, rec.entry_count, rec.fetched_at), (291, 3, NOW))
        self.assertLess(len(rec.payload_z), len(vb.payload_json))
        lst = mds.load_record(rec)
        self.assertEqual((lst.serial, lst.verified_at, len(lst.payload.entries)), (291, NOW, 3))
        later = NOW + timedelta(days=3)
        self.assertEqual(mds.load_record(rec, verified_at=later).verified_at, later)

    def test_corrupt_record(self):
        rec = mds.CacheRecord(serial=1, next_update=date(2026, 11, 1), fetched_at=NOW, sha256="",
                              payload_z=b"garbage", entry_count=0)
        with self.assertRaises(mds.MdsError) as ctx:
            mds.load_record(rec)
        self.assertEqual(ctx.exception.code, "cache_corrupt")


def _entry(**kw):
    return MetadataBlobPayloadEntry.from_dict(kit.entry(aaguid=AAGUID, **kw)) if not SKIP else None


@unittest.skipIf(bool(SKIP), SKIP)
class EntryFilter(unittest.TestCase):
    def usable(self, **kw):
        return mds.hardware_usable(_entry(**kw))

    def test_certified_hardware(self):
        for status in ("FIDO_CERTIFIED", "FIDO_CERTIFIED_L1", "FIDO_CERTIFIED_L2plus", "FIPS140_CERTIFIED_L2",
                       "UPDATE_AVAILABLE", "NOT_FIDO_CERTIFIED"):
            with self.subTest(status=status):
                self.assertEqual(self.usable(statuses=(status,)), (True, "ok"))

    def test_problem_statuses_anywhere_in_history(self):
        for status in ("REVOKED", "USER_VERIFICATION_BYPASS", "ATTESTATION_KEY_COMPROMISE",
                       "USER_KEY_REMOTE_COMPROMISE", "USER_KEY_PHYSICAL_COMPROMISE"):
            with self.subTest(status=status):
                e = _entry(statuses=("FIDO_CERTIFIED_L1", status, "UPDATE_AVAILABLE"))
                self.assertEqual(mds.problem_statuses(e), [status])
                self.assertEqual(mds.hardware_usable(e), (False, "problem_status"))

    def test_newest_status_must_be_good(self):
        for status in ("RETIRED", "SELF_ASSERTION_SUBMITTED"):
            with self.subTest(status=status):
                self.assertEqual(self.usable(statuses=("FIDO_CERTIFIED_L1", status)), (False, "status"))
        self.assertEqual(self.usable(statuses=("RETIRED", "FIDO_CERTIFIED_L1")), (True, "ok"))

    def test_key_protection(self):
        for kp, ok in ((("hardware",), True), (("hardware", "secure_element"), True), (("hardware", "tee"), True),
                       (("tee",), True), (("software",), False), (("hardware", "remote_handle"), False),
                       (("hardware", "secure_element", "remote_handle"), False), (("software", "tee"), False), ((), False)):
            with self.subTest(kp=kp):
                self.assertEqual(self.usable(key_protection=kp)[0], ok)

    def test_syncing_provider_never_hardware(self):
        self.assertEqual(self.usable(multi_device="explicit"), (False, "syncing"))
        self.assertEqual(self.usable(multi_device="implicit"), (False, "syncing"))
        self.assertEqual(self.usable(multi_device="unsupported"), (True, "ok"))

    def test_no_statement(self):
        self.assertEqual(self.usable(statement=False), (False, "no_statement"))


@unittest.skipIf(bool(SKIP), SKIP)
class StaleRules(unittest.TestCase):
    def setUp(self):
        pki = kit.Pki()
        vb = mds.verify_blob(kit.make_blob(kit.payload([], next_update=date(2026, 11, 1)), pki.leaf_key, pki.x5c),
                             now=NOW, root=pki.root)
        self.lst = mds.load_record(mds.to_record(vb, NOW))

    def test_registration_stale_after_next_update_plus_7_days(self):
        edge = datetime(2026, 11, 8, tzinfo=timezone.utc)
        self.assertFalse(self.lst.registration_stale(datetime(2026, 11, 2, tzinfo=timezone.utc)))
        self.assertFalse(self.lst.registration_stale(edge))
        self.assertTrue(self.lst.registration_stale(edge + timedelta(seconds=1)))

    def test_hardware_login_max_age(self):
        self.assertFalse(self.lst.too_old_for_hardware_login(NOW + timedelta(days=30)))
        self.assertTrue(self.lst.too_old_for_hardware_login(NOW + timedelta(days=30, seconds=1)))
        self.assertFalse(self.lst.too_old_for_hardware_login(NOW + timedelta(days=60), max_age_days=90))
        self.assertTrue(self.lst.too_old_for_hardware_login(NOW + timedelta(days=8), max_age_days=7))
        for bad in (6, 91):
            with self.assertRaises(ValueError):
                self.lst.too_old_for_hardware_login(NOW, max_age_days=bad)

    def test_naive_time_refused(self):
        with self.assertRaises(ValueError):
            self.lst.registration_stale(datetime(2026, 11, 2))


@unittest.skipIf(bool(SKIP), SKIP)
class Fetch(unittest.TestCase):
    def fetch(self, handler, **kw):
        return mds.fetch("https://mds.example.test/", transport=httpx2.MockTransport(handler), **kw)

    def failed(self, code, handler, **kw):
        with self.assertRaises(mds.MdsError) as ctx:
            self.fetch(handler, **kw)
        self.assertEqual(ctx.exception.code, code, str(ctx.exception))

    def test_ok(self):
        self.assertEqual(self.fetch(lambda req: httpx2.Response(200, content=b"a.b.c")), b"a.b.c")

    def test_redirect_not_followed(self):
        self.failed("http_status", lambda req: httpx2.Response(301, headers={"location": "https://elsewhere.test/"}))

    def test_http_error_status(self):
        self.failed("http_status", lambda req: httpx2.Response(503))

    def test_too_large(self):
        self.failed("too_large", lambda req: httpx2.Response(200, content=b"x" * 2048), max_bytes=1024)

    def test_timeout(self):
        def handler(req):
            raise httpx2.ReadTimeout("slow", request=req)
        self.failed("timeout", handler)

    def test_total_deadline(self):
        def slow():
            for _ in range(3):
                time.sleep(0.03)
                yield b"x"
        self.failed("timeout", lambda req: httpx2.Response(200, content=slow()), timeout=0.05)

    def test_connect_error(self):
        def handler(req):
            raise httpx2.ConnectError("refused", request=req)
        self.failed("fetch", handler)

    def transient(self, handler, **kw):
        with self.assertRaises(mds.MdsError) as ctx:
            self.fetch(handler, **kw)
        return ctx.exception.transient

    def test_transient_causes(self):
        def raising(cls):
            def handler(req):
                raise cls("x", request=req)
            return handler
        for status in (429, 500, 502, 503, 504):
            self.assertTrue(self.transient(lambda req: httpx2.Response(status)), status)
        for status in (301, 403, 404):
            self.assertFalse(self.transient(lambda req: httpx2.Response(status)), status)
        for cls in (httpx2.ConnectError, httpx2.ReadError, httpx2.ReadTimeout, httpx2.ConnectTimeout,
                    httpx2.RemoteProtocolError):
            self.assertTrue(self.transient(raising(cls)), cls.__name__)
        for cls in (httpx2.DecodingError, httpx2.UnsupportedProtocol):
            self.assertFalse(self.transient(raising(cls)), cls.__name__)
        self.assertFalse(self.transient(lambda req: httpx2.Response(200, content=b"x" * 2048), max_bytes=1024))

    def test_a_wrong_certificate_is_not_transient(self):
        """A real TLS handshake on the loopback: the server's certificate is under the test root, not trusted."""
        pki = kit.Pki()
        with tempfile.TemporaryDirectory() as tmp:
            chain, key = os.path.join(tmp, "chain.pem"), os.path.join(tmp, "key.pem")
            with open(chain, "wb") as fh:
                fh.write(b"".join(c.public_bytes(serialization.Encoding.PEM) for c in pki.x5c))
            with open(key, "wb") as fh:
                fh.write(pki.leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(chain, key)
        with socket.create_server(("127.0.0.1", 0)) as server:
            server.settimeout(10)

            def serve():
                conn, _ = server.accept()
                try:
                    context.wrap_socket(conn, server_side=True).close()
                except OSError:
                    conn.close()            # the client refuses the certificate

            thread = threading.Thread(target=serve)
            thread.start()
            with mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                with self.assertRaises(mds.MdsError) as ctx:
                    mds.fetch(f"https://127.0.0.1:{server.getsockname()[1]}/", timeout=10)
            thread.join(10)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", ctx.exception.detail)
        self.assertEqual((ctx.exception.code, ctx.exception.transient), ("fetch", False))

    def test_rate_limit(self):
        self.assertTrue(mds.may_fetch(None, NOW))
        self.assertFalse(mds.may_fetch(NOW - timedelta(minutes=59), NOW))
        self.assertTrue(mds.may_fetch(NOW - timedelta(hours=1), NOW))


@unittest.skipIf(bool(SKIP), SKIP)
class Refresh(unittest.TestCase):
    def setUp(self):
        self.pki = kit.Pki()
        self.alerts = []

    def refresh(self, blob=None, stored=None, last=None, fetcher=None):
        blob = blob or kit.make_blob(kit.payload([kit.entry(aaguid=AAGUID)], no=300), self.pki.leaf_key, self.pki.x5c)
        return mds.refresh(stored_serial=stored, last_fetched_at=last, now=NOW, fetcher=fetcher or (lambda: blob),
                           alert=lambda s, b: self.alerts.append((s, b)), root=self.pki.root)

    def test_new(self):
        res = self.refresh(stored=299)
        self.assertEqual((res.outcome, res.serial, res.record.serial, res.record.entry_count), ("new", 300, 300, 1))
        self.assertEqual(res.skipped, ())
        self.assertEqual(self.alerts, [])

    def test_unchanged(self):
        res = self.refresh(stored=300)
        self.assertEqual((res.outcome, res.record), ("unchanged", None))

    def test_rollback_alerts_and_raises(self):
        with self.assertRaises(mds.MdsRollback):
            self.refresh(stored=301)
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.alerts[0][0], mds.ALERT_SUBJECT)
        self.assertIn("rollback", self.alerts[0][1])

    def test_failed_fetch_alerts_and_raises(self):
        def fetcher():
            raise mds.MdsError("timeout", "GET: not done after 30 s")
        with self.assertRaises(mds.MdsError):
            self.refresh(fetcher=fetcher)
        self.assertEqual([s for s, _ in self.alerts], [mds.ALERT_SUBJECT])

    def test_failed_verify_alerts(self):
        with self.assertRaises(mds.MdsError):
            self.refresh(blob=kit.make_blob(kit.payload([]), kit.ec_key(), self.pki.x5c))
        self.assertEqual(len(self.alerts), 1)

    def test_transient_failure_raises_without_alert(self):
        def fetcher():
            raise mds.MdsError("timeout", "GET: not done after 30 s", transient=True)
        with self.assertRaises(mds.MdsError):
            self.refresh(fetcher=fetcher)
        self.assertEqual(self.alerts, [])

    def test_too_soon_no_fetch_no_alert(self):
        def fetcher():
            raise AssertionError("fetched")
        with self.assertRaises(mds.MdsTooSoon):
            self.refresh(last=NOW - timedelta(minutes=10), fetcher=fetcher)
        self.assertEqual(self.alerts, [])


@unittest.skipIf(bool(SKIP), SKIP)
class Retries(unittest.TestCase):
    """D-367: mds_cache holds a transient failure; a fake clock and a fake transport, a throwaway DB."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "tasks.db")
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(lambda: self.conn.close())
        actions.perform(self.conn, "user.create_person", {"label": "Ann", "username": "ann"}, actor="owner", via="cli")
        self.assertTrue(store.has_person_login(self.conn))
        self.pki = kit.Pki()
        self.now = NOW
        self.alerts, self.gets = [], 0
        self.answer = 200
        self.blob = self.make_blob(300)

    def make_blob(self, no, key=None):
        return kit.make_blob(kit.payload([kit.entry(aaguid=AAGUID)], no=no), key or self.pki.leaf_key, self.pki.x5c)

    def fetcher(self):
        def handler(req):
            self.gets += 1
            if self.answer is None:
                raise httpx2.ConnectError("refused", request=req)
            return httpx2.Response(self.answer, content=self.blob)
        return mds.fetch("https://mds.example.test/", transport=httpx2.MockTransport(handler))

    def refresh(self, **kw):
        return mds_cache.refresh(self.conn, actor=kw.pop("actor", "runner:mds"), via="runner", now=self.now,
                                 fetcher=self.fetcher, root=self.pki.root,
                                 alert=lambda s, b: self.alerts.append((s, b)), **kw)

    def held(self):
        with self.assertRaises(mds_cache.MdsHeld):
            self.refresh()

    def stored(self):
        """A list stored a day ago."""
        self.refresh()
        self.now += timedelta(hours=24)

    def pending(self):
        return runner._mds_refresh_pending(self.conn, self.now)

    def test_hiccup_then_success(self):
        self.stored()
        self.assertTrue(self.pending())
        before = store.mds_state(self.conn)
        self.answer = 503
        self.held()
        self.assertEqual(store.mds_state(self.conn), before)             # the last good list stays
        self.assertFalse(self.pending())
        self.now += timedelta(minutes=59)
        self.assertFalse(self.pending())
        self.now += timedelta(minutes=1)
        self.assertTrue(self.pending())
        self.answer = 200
        self.assertEqual(self.refresh().outcome, "unchanged")
        self.assertIsNone(store.mds_retry(self.conn))
        self.assertEqual(self.alerts, [])
        self.assertFalse(self.pending())

    def test_a_clock_put_back_does_not_stop_the_checks(self):
        self.assertEqual(store.MDS_RETRY_MAX_WAIT, max(mds.RETRY_BACKOFF))
        self.stored()
        right, self.now = self.now, self.now + timedelta(days=400)
        self.answer = 503
        self.held()
        self.assertFalse(self.pending())
        self.now = right
        self.assertTrue(self.pending())
        self.held()                                                      # counted, and due soon again
        retry = store.mds_retry(self.conn)
        self.assertEqual((retry["failures"], retry["next_try"]), (2, store.iso_ms(right + timedelta(hours=2))))

    def test_a_failure_overtaken_by_another_process_holds_nothing(self):
        self.stored()
        for _ in range(len(mds.RETRY_BACKOFF)):                          # the next one would be the cap's
            self.answer = 503
            self.held()
            self.now = store.parse_iso(store.mds_retry(self.conn)["next_try"])

        def overtaken():
            self.answer = 200
            self.refresh()
            raise mds.MdsError("timeout", "GET: not done", transient=True)
        with self.assertRaises(mds_cache.MdsHeld):
            mds_cache.refresh(self.conn, actor="runner:mds", via="runner", now=self.now, fetcher=overtaken,
                              root=self.pki.root, alert=lambda s, b: self.alerts.append((s, b)))
        self.assertIsNone(store.mds_retry(self.conn))
        self.assertEqual((self.alerts, self.pending()), ([], False))

    def test_a_dead_address_is_given_up_early(self):
        seen = []

        def handler(req):
            seen.append(req.extensions["timeout"])
            return httpx2.Response(200, content=b"x")
        mds.fetch("https://mds.example.test/", transport=httpx2.MockTransport(handler))
        self.assertEqual((seen[0]["connect"], seen[0]["read"]), (mds.CONNECT_TIMEOUT_S, mds.FETCH_TIMEOUT_S))

    def test_backoff_then_one_alert_at_the_cap(self):
        self.stored()
        self.answer = None
        started, waits = self.now, []
        for _ in range(len(mds.RETRY_BACKOFF)):
            self.held()
            due = store.parse_iso(store.mds_retry(self.conn)["next_try"])
            waits.append(due - self.now)
            self.now = due
        self.assertEqual(tuple(waits), mds.RETRY_BACKOFF)
        self.assertEqual(self.alerts, [])
        with self.assertRaises(mds.MdsError) as ctx:
            self.refresh()
        self.assertNotIsInstance(ctx.exception, mds_cache.MdsHeld)       # the runner job fails: alert and pause
        self.assertEqual([s for s, _ in self.alerts], [mds.ALERT_SUBJECT])
        self.assertIn("6 tries in a row", self.alerts[0][1])
        self.assertIsNone(store.mds_retry(self.conn))
        self.assertLess(self.now - started, timedelta(days=1))
        self.assertFalse(mds_cache.current_list(self.conn).too_old_for_hardware_login(self.now, mds.MAX_AGE_MIN_DAYS))

    def test_bad_signature_alerts_at_once_and_ends_a_held_retry(self):
        self.stored()
        self.answer = 429
        self.held()
        self.now += timedelta(hours=1)
        self.answer, self.blob = 200, self.make_blob(301, key=kit.ec_key())
        with self.assertRaises(mds.MdsError) as ctx:
            self.refresh()
        self.assertEqual(ctx.exception.code, "bad_signature")
        self.assertEqual(len(self.alerts), 1)
        self.assertIsNone(store.mds_retry(self.conn))
        self.blob = self.make_blob(299)                                  # an older list: the same
        self.now += timedelta(hours=1)
        with self.assertRaises(mds.MdsRollback):
            self.refresh()
        self.assertEqual(len(self.alerts), 2)

    def test_a_restart_keeps_the_count_and_the_next_try(self):
        self.stored()
        self.answer = None
        self.held()
        self.now += timedelta(hours=1)
        self.held()
        self.conn.close()
        self.conn = store.connect(self.db)
        self.assertEqual(store.mds_retry(self.conn)["failures"], 2)
        self.now += timedelta(hours=1)
        self.assertFalse(self.pending())
        self.now += timedelta(hours=1)
        self.assertTrue(self.pending())
        self.held()
        self.assertEqual(store.mds_retry(self.conn)["failures"], 3)

    def test_a_fetch_before_the_next_try_does_not_count(self):
        self.stored()
        self.answer = None
        self.held()
        held = store.mds_retry(self.conn)
        self.now += timedelta(minutes=5)
        self.held()                                                      # by hand, ahead of the runner
        self.assertEqual(store.mds_retry(self.conn), held)

    def test_the_first_fetch_ever(self):
        self.answer = None
        self.assertFalse(self.pending())                                 # no list, nothing held
        with mock.patch.object(store, "_utcnow", lambda: self.now):
            keeper = mds_cache.Keeper(fetcher=self.fetcher, root=self.pki.root)
            self.assertIsNone(keeper.ensure(self.conn))
            self.assertIsNone(store.mds_state(self.conn))
            self.assertEqual(store.mds_retry(self.conn)["failures"], 1)
            self.assertIsNone(mds_cache.Keeper(fetcher=self.fetcher).ensure(self.conn))   # no fetch before it's due
            self.assertEqual(self.gets, 1)
        self.now += timedelta(hours=1)
        self.assertTrue(self.pending())                                  # the runner's job takes it up
        self.answer = 200
        self.assertEqual(self.refresh().outcome, "new")
        self.assertIsNone(store.mds_retry(self.conn))
        self.assertEqual(self.alerts, [])

    def test_the_runner_tick_reports_a_held_fetch_as_its_note(self):
        with mock.patch.object(store, "connect", lambda *a: REAL_CONNECT(self.db)), \
                mock.patch.object(mds_cache, "refresh",
                                  functools.partial(mds_cache.refresh, fetcher=self.fetcher)):
            self.answer = 503
            self.assertIn("fetch held", runner_jobs.mds_refresh_tick())
        self.assertEqual(store.mds_retry(self.conn)["failures"], 1)


@unittest.skipIf(bool(SKIP) or not LIVE, SKIP or "live MDS check: set AFCLAUDE_LIVE_MDS=1 (one GET to FIDO)")
class LiveBlob(unittest.TestCase):
    def test_live_blob_verifies_with_pinned_root(self):
        blob = mds.fetch()
        started = time.monotonic()
        vb = mds.verify_blob(blob, now=datetime.now(timezone.utc))
        seconds = time.monotonic() - started
        print(f"\nlive MDS: serial {vb.serial}, nextUpdate {vb.next_update}, {len(vb.payload.entries)} entries, "
              f"{len(blob)} bytes, verified in {seconds:.2f} s; chain {vb.chain}", file=sys.stderr)
        self.assertGreater(len(vb.payload.entries), 100)


if __name__ == "__main__":
    unittest.main()
