#!/usr/bin/env python3
"""Tests for the dashboard's browser sessions (phase 6a W5, docs/phase6a_plan.md §3.5; W9's route ×
role matrix): the auth_* settings, the auth.session_* actions and their audit rows, lifetimes with a
fake clock (idle, absolute, max sessions, rotation), the touch write without an audit row, the
stateless pre-session token (signed, tamper- and expiry-checked, no DB row) and the opportunistic
prune of sessions past their end plus retention at login; and, with the web stack, the cookie flags,
`me` (including its Sec-Fetch-Site gate on starting a pre-session), the CSRF token (missing, wrong,
another session's), a revoked session refused at once, and every endpoint × owner / manager / editor /
viewer / no grant / machine user / nobody against its declared role, the last one also with real users
and grants through dashboard.access (S5: a removed grant, a revoked user, a database error, the
per-project check of each request and the guard for an endpoint that forgets it).

The actions part runs under any python3; the app part needs the venv (Python 3.12, Starlette):
    .venv/bin/python -m unittest test_dashboard_sessions
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import store  # noqa: E402

_MISSING = [m for m in ("starlette", "pydantic", "jsonschema") if importlib.util.find_spec(m) is None]
SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'the web stack'} (not {sys.executable}): "
        "run with .venv/bin/python -m unittest test_dashboard_sessions") if _MISSING or sys.version_info < (3, 12) else ""
PUBLIC = "https://afc.example.test"


def h(n):
    return hashlib.sha256(f"id-{n}".encode()).hexdigest()


KEY = b"k" * 32          # of the stateless tokens (else the master key)


class Clock:
    def __init__(self):
        self.t = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-sessions-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "t.db")
        self.clock = Clock()
        saved = store._utcnow
        store._utcnow = self.clock
        self.addCleanup(setattr, store, "_utcnow", saved)
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)
        for uid in range(7, 13):       # the matrix asks that a session's user exists
            self.conn.execute("INSERT INTO users(id, kind, label, created_at, created_by) "
                              "VALUES (?, 'person', ?, ?, 'owner')", (uid, f"login{uid}", store.now_iso()))
        self.conn.commit()

    def act(self, name, params, actor="user:7"):
        return actions.perform(self.conn, name, params, actor=actor, via="dashboard")

    def login(self, n, user=7, replaces=None, factors=("password", "totp")):
        return self.act("auth.session_login", {"user_id": user, "id_sha256": h(n), "csrf_sha256": h(f"c{n}"),
                                               "factors": list(factors), "replaces": replaces}, f"user:{user}")

    def row(self, n):
        return store.get_auth_session(self.conn, h(n))

    def set(self, key, value):
        actions.perform(self.conn, "setting.set", {"key": key, "value": value}, actor="cli", via="cli")

    def audits(self, action):
        return [a for a in store.audit_log(self.conn, 200) if a["action"] == action]


class Settings(DbCase):
    def test_defaults_d162_d179(self):
        s = actions.settings(self.conn)
        self.assertEqual({k: s[k]["value"] for k in s if k.startswith("auth_")},
                         {"auth_idle_timeout_min": 30, "auth_absolute_lifetime_h": 12, "auth_remember_device_days": 7,
                          "auth_reauth_window_min": 10, "auth_max_sessions_per_user": 10,
                          "auth_login_rate": {"account_failures": 5, "ip_failures": 20, "window_min": 15},
                          "auth_trusted_proxies": [],
                          "auth_mds_max_age_days": 30, "auth_sign_in_ways": "all",
                          "auth_oidc_enabled": False, "auth_oidc_issuer": "", "auth_oidc_client_id": "",
                          "auth_oidc_client_secret": False, "auth_oidc_label": "Single sign-on",
                          "auth_oidc_scopes": "openid profile email groups", "auth_oidc_groups_claim": "groups",
                          "auth_oidc_group_map": [], "auth_oidc_backchannel_logout": True})
        self.assertTrue(all(s[k]["section"] == "auth" for k in s if k.startswith("auth_")))

    def test_checks(self):
        for key, bad in (("auth_idle_timeout_min", 4), ("auth_idle_timeout_min", 30.5), ("auth_max_sessions_per_user", 51),
                         ("auth_remember_device_days", True), ("auth_login_rate", {"account_failures": 5}),
                         ("auth_login_rate", {"account_failures": 0, "ip_failures": 20, "window_min": 15})):
            with self.assertRaises(ValueError, msg=(key, bad)):
                self.set(key, bad)
        self.set("auth_remember_device_days", 0)
        self.assertEqual(actions.AuthLifetimes(self.conn).remember_device, timedelta(0))

    def test_an_invalid_saved_value_is_an_error_not_the_default(self):
        self.conn.execute("INSERT INTO settings(key, value, version, updated_at, updated_by) VALUES (?, ?, 1, ?, 'x')",
                          ("auth_idle_timeout_min", json.dumps(9999), store.now_iso()))
        with self.assertRaisesRegex(ValueError, "auth_idle_timeout_min"):
            actions.AuthLifetimes(self.conn)


class Actions(DbCase):
    def test_login_is_audited_and_a_stateless_pre_sessions_replaces_hash_is_a_noop(self):
        """A pre-session is never a row (finding 1 of the W5 review): `replaces` naming one simply
        matches nothing, so login ends up with nothing of it to end."""
        res = self.login(1, replaces=h("pre"))
        self.assertEqual(res["ended"], {})
        r = self.row(1)
        self.assertEqual((r["kind"], r["user_id"], r["factors"], r["authenticated_at"]),
                         ("full", 7, ["password", "totp"], r["created_at"]))
        audit = self.audits("auth.session_login")
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["actor"], "user:7")
        self.assertNotIn(h(1), json.dumps(audit[0]))           # row ids in the audit, never a hash

    def test_login_prunes_sessions_past_their_end_plus_retention(self):
        """Finding 2 of the W5 review: a session is swept opportunistically at login (as the
        idempotency-key prune, actions.IDEMPOTENCY_TTL, happens on a write rather than from a
        periodic job), past actions.SESSION_PRUNE_RETENTION -- both one explicitly ended (logout)
        and one that silently expired and was never noticed again."""
        self.login(1, user=8)
        self.act("auth.session_logout", {"id_sha256": h(1)}, actor="user:8")   # ended_at = T0
        self.login(2, user=9)                                                   # created_at = T0, never touched
        self.clock.advance(days=7, minutes=-1)
        self.login(3, user=10)                                   # just under retention: row 1 survives
        self.assertIsNotNone(self.row(1))
        self.clock.advance(minutes=2)
        n_audits_before = len(store.audit_log(self.conn, 200))
        self.login(4, user=11)                                   # past retention: row 1 (ended) swept
        self.assertIsNone(self.row(1))
        self.assertIsNotNone(self.row(2))                        # not abandoned long enough yet (needs + 12h)
        self.assertEqual(len(store.audit_log(self.conn, 200)), n_audits_before + 1)   # no audit row of its own
        self.clock.advance(hours=12)
        self.login(5, user=12)
        self.assertIsNone(self.row(2))                           # now past absolute lifetime + retention too

    def test_only_the_user_logs_in_as_themself(self):
        with self.assertRaises(actions.Forbidden):
            self.act("auth.session_login", {"user_id": 8, "id_sha256": h(1), "csrf_sha256": h(2),
                                            "factors": ["oidc"]}, "user:7")
        with self.assertRaises(ValueError):
            self.login(1, factors=("password", "magic"))
        with self.assertRaises(ValueError):
            self.act("auth.session_login", {"user_id": 7, "id_sha256": "short", "csrf_sha256": h(2),
                                            "factors": ["oidc"]})

    def test_max_sessions_ends_the_oldest(self):
        self.set("auth_max_sessions_per_user", 2)
        for n in range(3):
            self.login(n)
            self.clock.advance(seconds=5)
        self.assertEqual(self.row(0)["end_reason"], "evicted")
        self.assertIsNone(self.row(1)["ended_at"])
        self.assertIsNone(self.row(2)["ended_at"])
        self.login(9, user=8)                                   # another user's count is its own
        self.assertIsNone(self.row(1)["ended_at"])

    def test_login_ends_sessions_past_a_lifetime(self):
        self.login(1)
        self.clock.advance(minutes=31)
        self.login(2)
        self.assertEqual(self.row(1)["end_reason"], "idle")

    def test_lifetimes(self):
        lt = actions.AuthLifetimes(self.conn)
        self.login(1)
        state = lambda: actions.auth_session_state(self.row(1), lt)     # noqa: E731
        self.clock.advance(minutes=30)
        self.assertEqual(state(), "live")
        self.clock.advance(seconds=1)
        self.assertEqual(state(), "idle")
        for _ in range(12 * 6):                                 # active every 10 minutes: still ends at 12 h
            actions.auth_session_touch(self.conn, self.row(1)["id"])
            self.clock.advance(minutes=10)
        self.assertEqual(state(), "expired")

    def test_touch_writes_at_most_once_a_minute(self):
        self.login(1)
        sid = self.row(1)["id"]
        self.clock.advance(seconds=30)
        self.assertFalse(actions.auth_session_touch(self.conn, sid))
        self.clock.advance(seconds=31)
        self.assertTrue(actions.auth_session_touch(self.conn, sid))
        self.assertEqual(self.row(1)["last_seen_at"], store.now_iso())
        self.assertEqual(len(store.audit_log(self.conn, 50)), 1)     # the login's only

    def test_rotate(self):
        self.login(1)
        created = self.row(1)["created_at"]
        self.clock.advance(minutes=20)
        self.act("auth.session_rotate", {"id_sha256": h(1), "new_id_sha256": h(2), "new_csrf_sha256": h("c2"),
                                         "factors": ["passkey_hw"], "authenticated": True})
        old, new = self.row(1), self.row(2)
        self.assertEqual(old["end_reason"], "rotated")
        self.assertEqual((new["created_at"], new["factors"], new["authenticated_at"]),
                         (created, ["passkey_hw"], store.now_iso()))
        self.clock.advance(minutes=1)
        self.act("auth.session_rotate", {"id_sha256": h(2), "new_id_sha256": h(3), "new_csrf_sha256": h("c3")})
        self.assertEqual(self.row(3)["authenticated_at"], new["authenticated_at"])   # no step-up: window kept
        with self.assertRaises(store.InvalidTransition):
            self.act("auth.session_rotate", {"id_sha256": h(1), "new_id_sha256": h(4), "new_csrf_sha256": h("c4")})
        with self.assertRaises(actions.Forbidden):
            self.act("auth.session_rotate", {"id_sha256": h(3), "new_id_sha256": h(4), "new_csrf_sha256": h("c4")},
                     "user:8")
        self.clock.advance(minutes=31)
        with self.assertRaisesRegex(store.InvalidTransition, "lifetime"):
            self.act("auth.session_rotate", {"id_sha256": h(3), "new_id_sha256": h(4), "new_csrf_sha256": h("c4")})

    def test_logout_and_revoke(self):
        for n in range(3):
            self.login(n)
        self.act("auth.session_logout", {"id_sha256": h(0)})
        self.assertEqual(self.row(0)["end_reason"], "logout")
        res = self.act("auth.session_revoke", {"session_id": self.row(1)["id"]}, "cli")
        self.assertEqual(res["ended"], [self.row(1)["id"]])
        self.assertEqual(self.act("auth.session_revoke", {"user_id": 7}, "cli")["ended"], [self.row(2)["id"]])
        self.assertEqual(self.act("auth.session_revoke", {"user_id": 7}, "cli")["ended"], [])   # no-op
        self.assertEqual(len(self.audits("auth.session_revoke")), 2)
        with self.assertRaises(ValueError):
            self.act("auth.session_revoke", {"session_id": 1, "user_id": 7}, "cli")


if not SKIP:
    from starlette.testclient import TestClient  # noqa: E402

    from dashboard import routes, sessions  # noqa: E402
    from dashboard.access import Access  # noqa: E402
    from dashboard.api_types import Model  # noqa: E402
    from dashboard.app import create_app  # noqa: E402
    from dashboard.auth import factors  # noqa: E402
    from dashboard.pages.table import ENDPOINTS as PAGE_ENDPOINTS  # noqa: E402
    from dashboard.routes import ENDPOINTS, Endpoint, Principal, Reply, Session  # noqa: E402
    from dashboard.api_types import Params  # noqa: E402

    class Ok(Model):
        ok: bool

    class Empty(Model):
        pass

    async def _ok(call):
        return Reply(Ok(ok=True))

    class Seen(Model):
        all_projects: bool
        ids: list[int]

    async def _seen_projects(call):
        v = await call.visible_projects()
        return Reply(Seen(all_projects=v.all_projects, ids=sorted(v.project_ids)))

    VISIBLE = Endpoint("t_visible", "GET", "/api/v1/t/visible", "session", None, Seen, _seen_projects, "x",
                       role="signed_in")

    # one test write, and one read per minimum role (the matrix covers every level, not only those
    # ENDPOINTS uses today)
    EXTRA = (Endpoint("t_write", "POST", "/api/v1/t/write", "session", Empty, Ok, _ok, "x", role="signed_in"),
             *(Endpoint(f"t_{r}", "GET", f"/api/v1/t/{r}", "session", None, Ok, _ok, "x", role=r,
                        no_project_data=r in routes.PROJECT_ROLES)
               for r in routes.ROLE_RANK))

    class InProject(Params):
        project: int

    class ProjectBody(Model):
        project: int

    WRITES = []                                         # the writes that reached their handler

    async def _write(call):
        WRITES.append(call.json_body(ProjectBody).project)
        return Reply(Ok(ok=True))

    # per project role: a read and a write that declare their project (the dispatcher checks it)
    SCOPED = tuple(ep for r in ("viewer", "editor", "manager") for ep in (
        Endpoint(f"p_{r}", "GET", f"/api/v1/t/p_{r}/{{project}}", "session", None, Ok, _ok, "x", role=r,
                 params=InProject, project="project"),
        Endpoint(f"w_{r}", "POST", f"/api/v1/t/w_{r}", "session", ProjectBody, Ok, _write, "x", role=r,
                 project="project")))
    PRINCIPALS = {"owner": Principal(1, role="owner"), "manager": Principal(2, role="manager"),
                  "editor": Principal(3, role="editor"), "viewer": Principal(4, role="viewer"),
                  "no grant": Principal(5), "machine": Principal(6, kind="machine", role="owner")}


def _dist(test):
    d = tempfile.mkdtemp(prefix="afc-dist-")
    test.addCleanup(shutil.rmtree, d, True)
    os.makedirs(os.path.join(d, "assets"))
    with open(os.path.join(d, "index.html"), "w") as fh:
        fh.write("<!doctype html><title>AFClaude</title>")
    return d


@unittest.skipIf(bool(SKIP), SKIP)
class PreToken(unittest.TestCase):
    """dashboard.sessions' stateless pre-session token in isolation (finding 1 of the W5 review): no
    DB involved at all."""

    def test_round_trip_tamper_and_expiry(self):
        now = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        raw = sessions.new_pre_token(KEY, now + timedelta(minutes=30))
        self.assertRegex(raw, sessions.PRE_TOKEN_RE)
        self.assertTrue(sessions.pre_token_live(KEY, raw, now))
        self.assertTrue(sessions.pre_token_live(KEY, raw, now + timedelta(minutes=29, seconds=59)))
        self.assertFalse(sessions.pre_token_live(KEY, raw, now + timedelta(minutes=30)))     # exactly at expiry: no grace
        payload, mac = raw.split(".")
        flipped = payload[:-1] + ("A" if payload[-1] != "A" else "B")
        tampered = f"{flipped}.{mac}"
        self.assertRegex(tampered, sessions.PRE_TOKEN_RE)                               # still well-formed...
        self.assertFalse(sessions.pre_token_live(KEY, tampered, now))                        # ...but wrong signature
        self.assertEqual(sessions.csrf_token(raw), sessions.csrf_token(raw))            # derived, not stored
        self.assertNotEqual(sessions.csrf_token(raw), sessions.csrf_token(sessions.new_pre_token(KEY, now)))

    def test_two_tokens_from_the_same_process_share_a_key(self):
        now = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
        expires = now + timedelta(minutes=5)
        a, b = sessions.new_pre_token(KEY, expires), sessions.new_pre_token(KEY, expires)
        self.assertNotEqual(a, b)                 # a fresh random nonce each time
        self.assertTrue(sessions.pre_token_live(KEY, a, now) and sessions.pre_token_live(KEY, b, now))


@unittest.skipIf(bool(SKIP), SKIP)
class App(DbCase):
    def setUp(self):
        super().setUp()
        import masterkey
        with mock.patch.dict(os.environ):       # a sign-in keys the client's address
            os.environ.pop("AFCLAUDE_MASTER_KEY", None)
            masterkey.ensure(self.tmp, self.conn)
        self.addCleanup(masterkey.forget)
        self.principals = {7: Principal(7, role="editor"), 9: Principal(9, kind="machine")}

        async def roles(user_id):
            return self.principals[user_id]
        self.store = sessions.SessionStore(self.db, roles, KEY)
        app = create_app(PUBLIC, _dist(self), self.store, db_path=self.db, endpoints=ENDPOINTS + EXTRA)
        self.c = TestClient(app, base_url=PUBLIC, raise_server_exceptions=False)

    def me(self, client=None):
        r = (client or self.c).get("/api/v1/me")
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def write(self, token, client=None):
        hdr = {"Content-Type": "application/json", "Origin": PUBLIC}
        if token is not None:
            hdr["X-CSRF-Token"] = token
        return (client or self.c).post("/api/v1/t/write", content="{}", headers=hdr)

    def sign_in(self, user=7, client=None):
        """A login as W6 will do it: the store's login on the browser's pre-session, then its cookie."""
        c = client or self.c
        c.cookies.clear()
        self.me(c)
        self.pre_raw = c.cookies.get(sessions.COOKIE)
        req = _Req(self.pre_raw)
        import asyncio
        _, cookie = asyncio.run(self.store.login(req, user, ["oidc"]))
        raw = cookie.split(";")[0].split("=", 1)[1]
        c.cookies.clear()
        c.cookies.set(sessions.COOKIE, raw)
        return sessions.csrf_token(raw)

    def test_me_starts_a_stateless_pre_session_with_the_cookie_flags(self):
        """Finding 1 of the W5 review: a pre-session is a signed, expiring token, never a row (no
        write-lock contention from a cookieless flood)."""
        r = self.me()
        body = r.json()
        self.assertEqual((body["user"], body["time_zone"]), (None, "Europe/Berlin"))
        cookie = r.headers["set-cookie"]
        name_value, *flags = cookie.split("; ")
        raw = name_value.removeprefix("__Host-afc_session=")
        self.assertRegex(raw, sessions.PRE_TOKEN_RE)
        self.assertEqual(set(flags), {"Path=/", "Max-Age=1800", "Secure", "HttpOnly", "SameSite=Lax"})
        self.assertEqual(body["csrf_token"], sessions.csrf_token(raw))
        self.assertTrue(sessions.pre_token_live(KEY, raw, self.clock.t))
        self.assertFalse(sessions.pre_token_live(KEY, raw, self.clock.t + timedelta(minutes=31)))
        self.assertIsNone(self.store_row(raw))                       # no row at all: stateless
        with open(self.db, "rb") as fh:
            data = fh.read()
        self.assertNotIn(raw.encode(), data)                         # nothing of it is stored
        self.assertNotIn(body["csrf_token"].encode(), data)
        again = self.me()
        self.assertNotIn("set-cookie", again.headers)
        self.assertEqual(again.json()["csrf_token"], body["csrf_token"])

    def store_row(self, raw):
        return store.get_auth_session(self.conn, sessions.id_sha256(raw))

    def test_me_refuses_a_pre_session_for_a_cross_site_request(self):
        r = self.c.get("/api/v1/me", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.c.get("/api/v1/me", headers={"Sec-Fetch-Site": "same-site"}).status_code, 403)
        for site in ("same-origin", "none"):
            self.c.cookies.clear()
            self.assertEqual(self.c.get("/api/v1/me", headers={"Sec-Fetch-Site": site}).status_code, 200)
        self.c.cookies.clear()
        self.assertEqual(self.me().status_code, 200)                 # absent: a non-browser client

    def test_login_rotates_the_id_and_me_shows_the_user(self):
        token = self.sign_in()
        self.assertNotEqual(token, sessions.csrf_token(self.pre_raw))
        self.assertNotEqual(self.c.cookies.get(sessions.COOKIE), self.pre_raw)
        self.assertIsNone(self.store_row(self.pre_raw))              # the pre-session was never a row
        self.assertEqual(self.me().json()["user"], {"id": 7, "role": "editor", "name": "login7", "time_zone_set": True,
                                                    "time_zone_moves_run_hours": False})

    def test_csrf_token(self):
        self.me()
        self.assertEqual(self.write("x").status_code, 403)          # a wrong token with a pre-session...
        token = self.sign_in()
        other = TestClient(self.c.app, base_url=PUBLIC)
        other_token = self.me(other).json()["csrf_token"]
        for bad in (None, "", "wrong", other_token, token + "x"):
            r = self.write(bad)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "forbidden"), bad)
        self.assertEqual(self.write(token).json(), {"ok": True})
        self.assertEqual(self.write(token, other).status_code, 403)   # ...and a right token, wrong session

    def test_a_write_without_any_session(self):
        fresh = TestClient(self.c.app, base_url=PUBLIC)
        self.assertEqual(self.write("x", fresh).status_code, 401)    # a session endpoint: sign in first

    def test_revoked_session_refused_at_once(self):
        self.sign_in()
        self.assertEqual(self.c.get("/api/v1/t/signed_in").status_code, 200)
        actions.perform(self.conn, "auth.session_revoke", {"user_id": 7}, actor="cli", via="cli")
        self.assertEqual(self.c.get("/api/v1/t/signed_in").status_code, 401)
        self.assertIsNone(self.me().json()["user"])

    def test_idle_and_absolute_lifetime(self):
        self.sign_in()
        self.clock.advance(minutes=29)
        self.assertEqual(self.c.get("/api/v1/t/signed_in").status_code, 200)   # touches last_seen
        self.clock.advance(minutes=29)
        self.assertEqual(self.c.get("/api/v1/t/signed_in").status_code, 200)
        self.clock.advance(minutes=31)
        self.assertEqual(self.c.get("/api/v1/t/signed_in").status_code, 401)
        self.sign_in()
        for _ in range(12 * 4 + 1):                             # active every 15 min: ends after 12 h
            self.clock.advance(minutes=15)
            self.c.get("/api/v1/t/signed_in")
        self.assertEqual(self.c.get("/api/v1/t/signed_in").status_code, 401)

    def test_touch_once_a_minute(self):
        self.sign_in()
        raw = self.c.cookies.get(sessions.COOKIE)
        seen = self.store_row(raw)["last_seen_at"]
        self.clock.advance(seconds=59)
        self.c.get("/api/v1/t/signed_in")
        self.assertEqual(self.store_row(raw)["last_seen_at"], seen)
        self.clock.advance(seconds=1)
        self.c.get("/api/v1/t/signed_in")
        self.assertEqual(self.store_row(raw)["last_seen_at"], store.now_iso())

    def test_rotate_and_logout(self):
        import asyncio
        self.sign_in()
        old_raw = self.c.cookies.get(sessions.COOKIE)
        sess = asyncio.run(self.store.authenticate(_Req(old_raw)))
        new, cookie = asyncio.run(self.store.rotate(sess, step_up=True))
        new_raw = cookie.split(";")[0].split("=", 1)[1]
        self.assertIsNone(asyncio.run(self.store.authenticate(_Req(old_raw))))
        cur = asyncio.run(self.store.authenticate(_Req(new_raw)))
        self.assertEqual((cur.csrf_token, cur.principal), (new.csrf_token, Principal(7, role="editor")))
        cleared = asyncio.run(self.store.logout(cur))
        self.assertIn("Max-Age=0", cleared)
        self.assertIsNone(asyncio.run(self.store.authenticate(_Req(new_raw))))

    def test_machine_user_refused(self):
        self.sign_in(user=9)
        self.assertEqual(self.c.get("/api/v1/t/signed_in").status_code, 403)
        self.assertEqual(self.c.get("/api/v1/me").status_code, 403)

    def test_factor_names_match_the_factor_rule(self):
        self.assertEqual(set(actions.AUTH_FACTORS), factors.FACTORS)


class _Req:
    """The part of a Starlette request the store reads (cookies, headers, peer address)."""
    def __init__(self, raw):
        self.cookies = {sessions.COOKIE: raw} if raw else {}
        self.headers = {"user-agent": "test"}
        self.client = SimpleNamespace(host="192.0.2.10")


# a write that needs a fresh sign-in can't be walked here; each is named, so that the next one fails the matrix
# until someone decides: server_renew's roles are in test_dashboard_page_server
STEP_UP_ELSEWHERE = ("server_renew",)
BODY_WRITES = ("auth_login", "auth_factor", "setup_check", "setup_begin", "setup_confirm", "account_time_zone",
               "machines_register",
               # the passkey ceremonies before a session: test_dashboard_passkey
               "auth_passkey_login_begin", "auth_passkey_login_finish", "auth_passkey_factor_begin",
               "auth_passkey_factor_finish", "setup_passkey_begin", "setup_passkey_finish", "setup_passkey_confirm",
               "machines_register", "auth_oidc_begin", "auth_oidc_settings_save", "auth_oidc_test",      # test_dashboard_oidc
               "decision_new",      # per role: test_decision_chat
               "file_upload",       # its body is a file: test_files
               "storage_compress", "storage_remove",       # per role: test_storage
               "project_add", "project_edit", "suggestion_review", "project_create_by",   # test_dashboard_page_project_writes
               "colors_share", "preference")      # test_dashboard_page_colors
# the person's own sign-in: the made-up principals have no rows, so only who is refused (the rest: test_dashboard_account)
OWN_SIGN_IN = ("account_overview", "auth_stepup_factor", "auth_stepup_passkey_begin",
               "auth_stepup_passkey_finish", "auth_stepup_oidc_begin", "account_password", "account_app_begin",
               "account_app_confirm", "account_recovery_codes_begin", "account_recovery_codes_confirm",
               "account_session_end", "account_sessions_end_others", "account_device_forget",
               "account_devices_forget_all", "auth_passkey_register_begin", "auth_passkey_register_finish",
               "account_provider_link", "account_provider_unlink",
               "auth_passkey_confirm", "account_passkeys", "account_passkey_rename", "account_passkey_remove")


# a put-away names its item in the body and answers 404 for one that isn't the caller's to see: sent with an id
# nobody has, so 404 means the role let it through (a real one: test_dashboard_page_postbox)
NO_SUCH_ITEM = {"postbox_put_away": '{"id": 999999}', "notice_put_away": '{"id": 999999, "seen_at": null}'}


@unittest.skipIf(bool(SKIP), SKIP)
class RoleMatrix(unittest.TestCase):
    """W9: every endpoint × every kind of principal against its declared role."""

    def setUp(self):
        self.who = None

        test = self
        # the made-up principals have no rows: `me` names them anyway (what it says is RealRows' to check), and a
        # page that filters by the reader's projects finds a person with none
        patched = mock.patch.object(store, "get_user",
                                    lambda conn, uid: {"label": "made up", "kind": "person", "revoked_at": None})
        patched.start()
        self.addCleanup(patched.stop)
        # a handler that reads the grants itself (people: owners and project managers only, D-192) needs the ones
        # the made-up principal's role stands for
        grants = [{"user_id": p.user_id, "scope": "owner" if p.role == "owner" else "project",
                   "project_id": None if p.role == "owner" else 1, "level": None if p.role == "owner" else p.role,
                   "source": "manual"} for p in PRINCIPALS.values() if p.kind == "person" and p.role is not None]
        held = mock.patch.object(store, "list_grants", lambda conn, user_id=None, project_id=None:
                                 [g for g in grants if user_id is None or g["user_id"] == user_id])
        held.start()
        self.addCleanup(held.stop)

        class Fake:
            async def authenticate(self, request):
                if test.who == "nobody":
                    return Session("0" * 64, "tok", None)       # a pre-session
                return Session("0" * 64, "tok", PRINCIPALS[test.who])

            async def start_pre(self, request):
                raise AssertionError("not reached: every request has a session here")

            async def logout(self, session):
                return sessions.clear_cookie_header()
        self.c = TestClient(create_app(PUBLIC, _dist(self), Fake(), db_path=testenv.DB, endpoints=ENDPOINTS + EXTRA),
                            base_url=PUBLIC, raise_server_exceptions=False)

    def expected(self, ep, who):
        if ep.name == "me" and who == "machine":
            return 403
        if ep.access == "public":
            return 200
        if who == "nobody":
            return 401
        p = PRINCIPALS[who]
        return 200 if p.kind == "person" and routes.role_allows(p.role, ep.role) else 403

    def test_matrix(self):
        # the pages' endpoints declare their roles in their own test_dashboard_page_* (§3.4), the others here
        self.assertEqual({e.name: e.role for e in ENDPOINTS if e.access == "session" and e not in PAGE_ENDPOINTS},
                         {"api_schema": "viewer", "auth_logout": "signed_in", "account_time_zone": "signed_in",
                          **dict.fromkeys(OWN_SIGN_IN, "signed_in"),
                          "auth_oidc_settings": "owner", "auth_oidc_settings_save": "owner", "auth_oidc_test": "owner"})
        for ep in ENDPOINTS + EXTRA:
            if ep.name in BODY_WRITES:          # writes with a body: the login, setup and machine registration tests
                continue
            if "{" in ep.path:                  # an item's id in the path: the page's test_dashboard_page_*
                continue
            if ep.name in STEP_UP_ELSEWHERE:
                continue
            for who in (*PRINCIPALS, "nobody"):
                self.who = who
                if ep.name in OWN_SIGN_IN and self.expected(ep, who) == 200:
                    continue
                if ep.method == "GET":
                    r = self.c.get(ep.path)
                else:
                    r = self.c.request(ep.method, ep.path, content=NO_SUCH_ITEM.get(ep.name, "{}"), headers={
                        "Content-Type": "application/json", "Origin": PUBLIC, "X-CSRF-Token": "tok"})
                want = self.expected(ep, who)
                self.assertEqual(r.status_code, 404 if want == 200 and ep.name in NO_SUCH_ITEM else want,
                                 (ep.name, who, r.text))

    def test_unknown_role_refused_in_the_table(self):
        with self.assertRaises(ValueError):
            Endpoint("x", "GET", "/api/v1/x", "session", None, Ok, _ok, "x", role="admin")


@unittest.skipIf(bool(SKIP), SKIP)
class RealRows(DbCase):
    """S5: the route × role matrix and project visibility with real users, grants and sessions, the app's
    own hooks (dashboard.access): nothing injected."""

    ENDPOINTS_UNDER_TEST = () if SKIP else ENDPOINTS + EXTRA + (VISIBLE,)

    def setUp(self):
        super().setUp()
        self.a = store.add_project(self.conn, "alpha")["id"]
        self.b = store.add_project(self.conn, "beta")["id"]
        self.users = {
            "owner": self.user(("owner", None, None)),
            "group owner": self.user(("owner", None, None, "oidc:admins")),
            "manager": self.user(("project", self.a, "manager")),
            "editor": self.user(("project", self.a, "editor")),
            "viewer": self.user(("project", self.a, "viewer")),
            "two projects": self.user(("project", self.a, "viewer"), ("project", self.b, "manager")),
            "no grant": self.user(),
            "machine": self.user(("owner", None, None), kind="machine"),
            "revoked": self.user(("owner", None, None)),
            "unknown": 999,                                  # a session naming no user
        }
        self.db_store = sessions.SessionStore(self.db, pre_key=KEY)
        self.app = create_app(PUBLIC, _dist(self), self.db_store, db_path=self.db,
                              endpoints=self.ENDPOINTS_UNDER_TEST)
        self.raws = {}
        for n, (name, uid) in enumerate(self.users.items()):
            raw = self.raws[name] = sessions.new_id()
            store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                                   factors=["password", "totp"], user_agent=None, authenticated_at=store.now_iso())
        store.revoke_user_row(self.conn, self.users["revoked"])        # its session row stays open
        self.conn.commit()

    def user(self, *grants, kind="person"):
        uid = store.add_user(self.conn, kind, "u", "test")["id"]
        for scope, project, level, *source in grants:
            store.add_grant(self.conn, uid, scope, project, level, source[0] if source else "manual", "test")
        return uid

    def client(self, who):
        c = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        if who != "nobody":
            c.cookies.set(sessions.COOKIE, self.raws[who])
        return c

    def get(self, who, path):
        return self.client(who).get(path)

    def call(self, who, ep):
        if ep.method == "GET":
            return self.get(who, ep.path)
        token = sessions.csrf_token(self.raws[who]) if who != "nobody" else "x"
        return self.client(who).request(ep.method, ep.path, content=NO_SUCH_ITEM.get(ep.name, "{}"), headers={
            "Content-Type": "application/json", "Origin": PUBLIC, "X-CSRF-Token": token})

    # who -> the role `me` shows; a person is the only kind with one
    ROLES = {"owner": "owner", "group owner": "owner", "manager": "manager", "editor": "editor",
             "viewer": "viewer", "two projects": "manager", "no grant": None}
    SIGNED_OUT = ("revoked", "unknown", "nobody")

    def test_route_by_role_matrix(self):
        for ep in self.ENDPOINTS_UNDER_TEST:
            if "{" in ep.path:                                          # an item's id in the path, and its
                continue                                                # project: the page's test_dashboard_page_*
            if ep.name.startswith("auth_") or ep.name in BODY_WRITES:   # a body, and sign-out ends the session:
                continue                                                # the login, setup and machine registration tests
            for who in (*self.users, "nobody"):
                if ep.name == "me":
                    want = 403 if who == "machine" else 200
                elif ep.access == "public":
                    want = 200
                elif who in self.SIGNED_OUT:
                    want = 401
                elif who == "machine":
                    want = 403
                else:
                    want = 200 if routes.role_allows(self.ROLES[who], ep.role) else 403
                if ep.name in OWN_SIGN_IN and want == 200:   # these users have no sign-in: test_dashboard_account
                    continue
                r = self.call(who, ep)
                self.assertEqual(r.status_code, 404 if want == 200 and ep.name in NO_SUCH_ITEM else want,
                                 (ep.name, who, r.text))

    def test_me_shows_the_highest_role_and_nobody_for_a_revoked_or_unknown_user(self):
        for who, role in self.ROLES.items():
            user = self.get(who, "/api/v1/me").json()["user"]
            self.assertEqual(user, {"id": self.users[who], "role": role, "name": "u", "time_zone_set": True,
                                    "time_zone_moves_run_hours": False}, who)
        for who in self.SIGNED_OUT:
            r = self.get(who, "/api/v1/me")
            self.assertIsNone(r.json()["user"], who)
            self.assertIn("set-cookie", r.headers, who)          # a fresh pre-session replaces the dead one

    def test_visible_projects(self):
        both = {"all_projects": False, "ids": [self.a, self.b]}
        every, only_a = {"all_projects": True, "ids": []}, {"all_projects": False, "ids": [self.a]}
        want = {"owner": every, "group owner": every, "manager": only_a, "editor": only_a, "viewer": only_a,
                "two projects": both, "no grant": {"all_projects": False, "ids": []}}
        for who, seen in want.items():
            self.assertEqual(self.get(who, "/api/v1/t/visible").json(), seen, who)

    def test_the_hook_alone_gives_nothing_to_a_machine_revoked_or_unknown_user(self):
        import asyncio
        hook = Access(self.db)
        for who in ("machine", "revoked", "unknown"):
            uid = self.users[who]
            seen = asyncio.run(hook.visible_projects(Principal(uid, role="owner")))     # a stale principal
            self.assertEqual(seen, routes.Visibility(all_projects=False), who)
        self.assertEqual(asyncio.run(hook.principal(self.users["machine"])), Principal(self.users["machine"], "machine"))
        self.assertIsNone(asyncio.run(hook.principal(self.users["revoked"])))
        self.assertIsNone(asyncio.run(hook.principal(self.users["unknown"])))

    def test_a_grant_change_takes_effect_on_the_next_request(self):
        c, uid = self.client("viewer"), self.users["viewer"]

        def grant(action, **params):
            actions.perform(self.conn, action, {"user_id": uid, "scope": "project", "project": "alpha", **params},
                            actor="cli", via="cli")
        self.assertEqual(c.get("/api/v1/t/viewer").status_code, 200)
        self.assertEqual(c.get("/api/v1/t/editor").status_code, 403)
        grant("grant.set", level="editor")
        self.assertEqual(c.get("/api/v1/t/editor").status_code, 200)
        grant("grant.remove")
        self.assertEqual(c.get("/api/v1/t/viewer").status_code, 403)
        self.assertEqual(c.get("/api/v1/t/visible").json(), {"all_projects": False, "ids": []})
        self.assertIsNone(c.get("/api/v1/me").json()["user"]["role"])

    def test_revoking_the_user_takes_effect_on_the_next_request(self):
        c = self.client("editor")
        self.assertEqual(c.get("/api/v1/t/editor").status_code, 200)
        store.revoke_user_row(self.conn, self.users["editor"])
        self.conn.commit()
        self.assertEqual(c.get("/api/v1/t/signed_in").status_code, 401)

    def test_a_database_error_is_503_never_no_roles(self):
        errors = (sqlite3.OperationalError("database is locked"), store.DBUnavailable("database locked: x", "locked"),
                  sqlite3.DatabaseError("database disk image is malformed"))
        for reader in ("get_auth_session", "get_user", "list_grants"):
            for error in errors:
                for path in ("/api/v1/me", "/api/v1/t/signed_in", "/api/v1/t/viewer"):
                    with self.subTest(reader=reader, error=str(error), path=path), \
                            mock.patch.object(store, reader, side_effect=error), self.assertLogs("afclaude.web", "ERROR"):
                        r = self.get("viewer", path)
                        self.assertEqual((r.status_code, r.json()["error"]["code"]), (503, "unavailable"), r.text)

    def test_a_database_error_in_the_visibility_read_is_503(self):
        real, calls = store.list_grants, []

        def second_fails(*a, **kw):
            calls.append(1)
            if len(calls) > 1:
                raise sqlite3.OperationalError("disk I/O error")
            return real(*a, **kw)
        with mock.patch.object(store, "list_grants", second_fails), self.assertLogs("afclaude.web", "ERROR"):
            self.assertEqual(self.get("viewer", "/api/v1/t/visible").status_code, 503)

    def test_a_missing_database_is_503(self):
        app = create_app(PUBLIC, _dist(self), sessions.SessionStore(os.path.join(self.tmp, "gone.db"), pre_key=KEY),
                         db_path=self.db, endpoints=self.ENDPOINTS_UNDER_TEST)
        c = TestClient(app, base_url=PUBLIC, raise_server_exceptions=False)
        c.cookies.set(sessions.COOKIE, self.raws["owner"])
        with self.assertLogs("afclaude.web", "ERROR"):
            self.assertEqual(c.get("/api/v1/t/signed_in").status_code, 503)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "gone.db")))

    def test_a_grant_row_of_unknown_shape_gives_no_access(self):
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("UPDATE grants SET level='admin' WHERE user_id=?", (self.users["viewer"],))
        self.conn.commit()
        for path in ("/api/v1/t/signed_in", "/api/v1/t/viewer"):
            with self.assertLogs("afclaude.web", "ERROR"):
                self.assertEqual(self.get("viewer", path).status_code, 500, path)


    def app_with(self, *endpoints):
        self.app = create_app(PUBLIC, _dist(self), self.db_store, db_path=self.db, endpoints=ENDPOINTS + endpoints)

    def post_project(self, who, path, project):
        return self.client(who).post(path, content=json.dumps({"project": project}), headers={
            "Content-Type": "application/json", "Origin": PUBLIC,
            "X-CSRF-Token": sessions.csrf_token(self.raws[who])})

    def test_the_declared_project_is_checked_before_the_handler(self):
        """Every project endpoint x person x project, "viewer on A, manager on B" included: 404 without
        a grant there, 403 below the role, and a refused write never reaches its handler (before
        actions.perform's own check)."""
        self.app_with(*SCOPED)
        a, b = self.a, self.b
        on = {"manager": {a: "manager"}, "editor": {a: "editor"}, "viewer": {a: "viewer"},
              "two projects": {a: "viewer", b: "manager"}, "no grant": {}}
        for ep in SCOPED:
            for who in ("owner", "group owner", *on):
                for project in (a, b, 12345):
                    role = "owner" if "owner" in who else on[who].get(project)
                    if not routes.role_allows(self.ROLES[who], ep.role):
                        want = 403                      # no project at all gives the role: the gate
                    elif role is None:
                        want = 404
                    else:
                        want = 200 if routes.role_allows(role, ep.role) else 403
                    WRITES.clear()
                    if ep.method == "GET":
                        r = self.get(who, ep.path.replace("{project}", str(project)))
                    else:
                        r = self.post_project(who, ep.path, project)
                    self.assertEqual(r.status_code, want, (ep.name, who, project, r.text))
                    self.assertEqual(WRITES, [project] if ep.method == "POST" and want == 200 else [],
                                     (ep.name, who, project))

    def test_a_resolved_project_and_an_item_without_one(self):
        """An item addressed by id: the endpoint resolves its project; no project = owners only."""
        async def of_item(call):
            return {1: self.a, 2: None}[call.typed_params(InProject).project]
        self.app_with(Endpoint("item", "GET", "/api/v1/t/item/{project}", "session", None, Ok, _ok, "x",
                               role="viewer", params=InProject, project=of_item))
        for who, item, want in (("viewer", 1, 200), ("viewer", 2, 404), ("owner", 2, 200)):
            self.assertEqual(self.get(who, f"/api/v1/t/item/{item}").status_code, want, (who, item))

    def test_a_read_that_checks_no_project_is_a_500(self):
        async def filtered(call):
            await call.visible_projects()
            return Reply(Ok(ok=True))

        async def too_low(call):
            await call.require_project(self.a, "viewer")
            return Reply(Ok(ok=True))

        async def checked(call):
            await call.require_project(self.a, "manager")
            return Reply(Ok(ok=True))
        cases = [(r, _ok, 500) for r in ("viewer", "editor", "manager")]
        cases += [("viewer", filtered, 200), ("editor", filtered, 500), ("manager", filtered, 500),
                  ("manager", too_low, 500), ("viewer", too_low, 200), ("manager", checked, 200)]
        for role, handler, want in cases:
            self.app_with(Endpoint("g", "GET", "/api/v1/t/g", "session", None, Ok, handler, "x", role=role))
            if want == 500:
                with self.assertLogs("afclaude.web", "ERROR") as logs:
                    self.assertEqual(self.get("manager", "/api/v1/t/g").status_code, 500, (role, handler))
                self.assertIn("without checking", str(logs.records[0].exc_info[1]))
            else:
                self.assertEqual(self.get("manager", "/api/v1/t/g").status_code, want, (role, handler))

    def test_the_table_refuses_an_undeclared_or_wrong_project(self):
        class Text(Params):
            project: str

        class Optional(Model):
            project: int = 1

        def ep(method="GET", request=None, role="editor", **kw):
            return Endpoint("x", method, "/api/v1/t/x", "session", request, Ok, _ok, "x", role=role, **kw)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for role in ("viewer", "editor", "manager"):
                with self.assertRaisesRegex(ValueError, "declares `project`"):
                    ep(method, role=role)
        ep("POST", no_project_data=True)
        ep("DELETE", role="owner")
        for bad in ({"project": "project"}, {"project": "project", "params": Text},
                    {"method": "POST", "request": Optional, "project": "project"},
                    {"method": "POST", "request": ProjectBody, "params": InProject, "project": "project"},
                    {"method": "POST", "request": ProjectBody, "project": "other"},
                    {"params": InProject, "project": "project", "no_project_data": True},
                    {"params": InProject, "project": "project", "role": "owner"},
                    {"no_project_data": True, "role": "signed_in"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ep(**bad)

    def test_an_endpoint_needs_the_owner_unless_it_says_otherwise(self):
        self.assertEqual(Endpoint("x", "GET", "/api/v1/t/x", "session", None, Ok, _ok, "x").role, "owner")

    def test_an_owner_grant_with_a_project_makes_no_owner(self):
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("UPDATE grants SET scope='owner' WHERE user_id=?", (self.users["viewer"],))
        self.conn.commit()
        for path in ("/api/v1/me", "/api/v1/t/owner"):
            with self.assertLogs("afclaude.web", "ERROR"):
                self.assertEqual(self.get("viewer", path).status_code, 500, path)

    def test_visibility_reads_the_grants_not_the_principal(self):
        import asyncio
        seen = asyncio.run(Access(self.db).visible_projects(Principal(self.users["editor"], role="owner")))
        self.assertEqual(seen, routes.Visibility(False, frozenset({self.a}), {self.a: "editor"}))
        two = asyncio.run(Access(self.db).visible_projects(Principal(self.users["two projects"])))
        self.assertEqual((two.role_on(self.a), two.role_on(self.b), two.role_on(None)), ("viewer", "manager", None))

    def test_a_hook_answering_for_another_user_is_a_500(self):
        async def other(user_id):
            return Principal(user_id + 1, role="owner")
        self.db_store = sessions.SessionStore(self.db, other, KEY)
        self.app_with(*EXTRA)
        with self.assertLogs("afclaude.web", "ERROR"):
            self.assertEqual(self.get("viewer", "/api/v1/t/owner").status_code, 500)

    def test_an_unknown_user_kind_is_an_error_not_signed_out(self):
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("UPDATE users SET kind='robot' WHERE id=?", (self.users["editor"],))
        self.conn.commit()
        for path in ("/api/v1/me", "/api/v1/t/signed_in"):
            with self.assertLogs("afclaude.web", "ERROR"):
                self.assertEqual(self.get("editor", path).status_code, 500, path)

    def test_a_query_of_ours_that_fails_is_a_500_with_a_traceback(self):
        errors = (sqlite3.IntegrityError("CHECK constraint failed: grants"),
                  sqlite3.ProgrammingError("Incorrect number of bindings supplied"),
                  sqlite3.OperationalError("no such column: foo"),
                  store.DBUnavailable("database error: no such table: x", "error"))
        for error in errors:
            with self.subTest(error=str(error)), mock.patch.object(store, "list_grants", side_effect=error), \
                    self.assertLogs("afclaude.web", "ERROR") as logs:
                r = self.get("viewer", "/api/v1/t/signed_in")
                self.assertEqual((r.status_code, r.json()["error"]["code"]), (500, "internal"), r.text)
            self.assertIsNotNone(logs.records[0].exc_info)


if __name__ == "__main__":
    unittest.main()
