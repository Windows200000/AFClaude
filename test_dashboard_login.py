#!/usr/bin/env python3
"""Tests for signing in (phase 6a S6, docs/phase6a_plan.md §3.4; D-150, D-162, D-179): auth/login, auth/factor and
auth/logout against the app with real rows: the steps and their cookies, equal answers for unknown names, the limit
and its alert, the two hash places, the client address behind a proxy, remembered devices, and that a half login and
a pre-session outlive a restart.

Needs the venv: .venv/bin/python -m unittest test_dashboard_login
"""
import importlib.util
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (temp DB first)
import actions  # noqa: E402
import store  # noqa: E402

_MISSING = [m for m in ("cryptography", "starlette", "pydantic") if importlib.util.find_spec(m) is None]
SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'the web stack'} (not {sys.executable}): "
        "run with .venv/bin/python -m unittest test_dashboard_login") if _MISSING or sys.version_info < (3, 12) else ""
if not SKIP:
    from starlette.testclient import TestClient

    import masterkey
    from dashboard import credentials, login, routes, sessions
    from dashboard.app import create_app
    from dashboard.auth import passwords, totp

PUBLIC = "https://afc.example.test"
PW = "correct horse battery staple"
PW2 = "another long passphrase here"
HOME = "192.0.2.10"                  # documentation addresses (RFC 5737)
OTHER = "198.51.100.7"
SESSION = "__Host-afc_session"
DEVICE = "__Host-afc_device"


class Clock:
    def __init__(self):
        self.t = datetime.now(timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@unittest.skipIf(bool(SKIP), SKIP)
class Case(unittest.TestCase):
    """A temp data dir with its master key, the app over it and one person (ann) with password, authenticator
    and recovery codes. Alerts are collected, not sent."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-login-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.patch(mock.patch.dict(os.environ))
        os.environ.pop("AFCLAUDE_MASTER_KEY", None)
        self.clock = Clock()
        self.patch(mock.patch.object(store, "_utcnow", self.clock))
        self.alerts = []
        self.patch(mock.patch.object(login, "send_alert", lambda subject, body: self.alerts.append((subject, body))))
        data = os.path.join(self.tmp, "data")
        os.makedirs(data)
        self.db = os.path.join(data, "afclaude.db")
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)
        masterkey.ensure(data, self.conn)
        self.addCleanup(masterkey.forget)
        self.dist = os.path.join(self.tmp, "dist")
        os.makedirs(os.path.join(self.dist, "assets"))
        with open(os.path.join(self.dist, "index.html"), "w") as fh:
            fh.write("<!doctype html><title>AFClaude</title>")
        self.seed = totp.new_seed()
        self.ann = self.person("ann")
        credentials.replace_totp(self.conn, self.ann, self.seed, self.code(-3600), now=time.time() - 3600)
        self.recovery = credentials.new_recovery_codes(self.conn, self.ann)
        self.app = self.new_app()

    def patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def person(self, username, password=PW):
        uid = actions.perform(self.conn, "user.create_person", {"label": username, "username": username},
                              actor="cli", via="cli")["user_id"]
        credentials.set_password(self.conn, uid, password)
        return uid

    def set(self, key, value):
        actions.perform(self.conn, "setting.set", {"key": key, "value": value}, actor="cli", via="cli")

    def new_app(self):
        return create_app(PUBLIC, self.dist, sessions.SessionStore(self.db), db_path=self.db)

    def code(self, offset=0):
        """The code `offset` seconds from now. The server reads the real clock (not self.clock): the previous
        step's code (-30) is refused once a step edge passes before it arrives, as it can during a password check."""
        return totp.code_at(self.seed, totp.step_at(time.time() + offset))

    def browser(self, address=HOME, app=None):
        return TestClient(app or self.app, base_url=PUBLIC, client=(address, 4000), raise_server_exceptions=False)

    def me(self, c):
        r = c.get("/api/v1/me", headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def post(self, c, path, body, token=None, **headers):
        return c.post(f"/api/v1/{path}", json=body, headers={
            "Origin": PUBLIC, "X-CSRF-Token": token or self.me(c)["csrf_token"], **headers})

    def sign_in(self, c, name="ann", password=PW, **headers):
        return self.post(c, "auth/login", {"username": name, "password": password}, **headers)

    def factor(self, c, token, kind="totp", code=None, **more):
        return self.post(c, "auth/factor", {"kind": kind, "code": code or self.code(), **more}, token)

    def signed_in(self, c, kind="recovery_code", code=None, **more):
        """Both steps; -> the second one's answer."""
        first = self.sign_in(c)
        self.assertEqual(first.status_code, 200, first.text)
        if kind == "recovery_code":
            code = code or self.recovery.pop()
        r = self.factor(c, first.json()["csrf_token"], kind, code, **more)
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.json()["error"]["code"], code, response.text)
        return response.json()["error"]

    def failures(self, key):
        return len(credentials.failure_times(self.conn, key))


class Steps(Case):
    def test_password_then_code_then_sign_out(self):
        c = self.browser()
        self.me(c)
        seen = [c.cookies[SESSION]]
        first = self.sign_in(c)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual((first.json()["signed_in"], first.json()["second_factors"], first.json()["remember_days"]),
                         (False, ["totp", "recovery_code"], 7))
        seen.append(c.cookies[SESSION])
        # a half login is nobody: no user, no session endpoint
        self.assertIsNone(self.me(c)["user"])
        self.error(c.get(self.schema_path()), 401, "unauthenticated")
        self.error(self.post(c, "auth/logout", {}, first.json()["csrf_token"]), 401, "unauthenticated")
        r = self.factor(c, first.json()["csrf_token"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["signed_in"], r.json()["second_factors"]), (True, []))
        seen.append(c.cookies[SESSION])
        self.assertEqual(len(set(seen)), 3)                      # a new session id at every step
        self.assertEqual(self.me(c)["user"]["id"], self.ann)
        rows = self.conn.execute("SELECT factors FROM auth_sessions WHERE ended_at IS NULL AND kind = 'full'").fetchall()
        self.assertEqual([x["factors"] for x in rows], ['["password", "totp"]'])
        self.assertNotIn(DEVICE, c.cookies)                      # not asked for
        out = self.post(c, "auth/logout", {}, r.json()["csrf_token"])
        self.assertEqual(out.status_code, 200, out.text)
        self.assertNotIn(SESSION, c.cookies)
        replay = self.browser()
        replay.cookies.set(SESSION, seen[-1], domain="afc.example.test", path="/")
        self.assertIsNone(self.me(replay)["user"])

    def schema_path(self):
        return next(e.path for e in routes.ENDPOINTS if e.name == "api_schema")

    def test_the_code_step_needs_a_live_half_login(self):
        c = self.browser()
        self.error(self.factor(c, self.me(c)["csrf_token"]), 401, "unauthenticated")      # a pre-session
        token = self.sign_in(c).json()["csrf_token"]
        self.error(self.factor(c, "wrong"), 403, "forbidden")
        self.clock.advance(days=40)
        stale = c.post("/api/v1/auth/factor", json={"kind": "totp", "code": self.code()},
                       headers={"Origin": PUBLIC, "X-CSRF-Token": token})
        self.assertIn(stale.status_code, (401, 403), stale.text)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM auth_sessions").fetchone()[0], 0)

    def test_a_half_login_lives_at_most_15_minutes(self):
        self.set("auth_idle_timeout_min", 120)
        c = self.browser()
        first = self.sign_in(c)
        self.assertIn("Max-Age=900", first.headers["set-cookie"])
        self.clock.advance(minutes=16)
        stale = c.post("/api/v1/auth/factor", json={"kind": "totp", "code": self.code()},
                       headers={"Origin": PUBLIC, "X-CSRF-Token": first.json()["csrf_token"]})
        self.assertIn(stale.status_code, (401, 403), stale.text)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM auth_sessions").fetchone()[0], 0)

    def test_a_code_works_once_and_a_wrong_one_is_refused(self):
        code = self.code()
        a, b = self.browser(), self.browser()
        token = self.sign_in(a).json()["csrf_token"]
        self.assertEqual(self.error(self.factor(a, token, code="000000" if code != "000000" else "111111"),
                                    422, "validation")["message"], "that code is wrong")
        self.assertEqual(self.factor(a, token, code=code).status_code, 200)
        other = self.sign_in(b).json()["csrf_token"]
        self.error(self.factor(b, other, code=code), 422, "validation")
        one = self.recovery[0]
        self.assertEqual(self.factor(b, other, "recovery_code", one).status_code, 200)
        c = self.browser()
        self.error(self.factor(c, self.sign_in(c).json()["csrf_token"], "recovery_code", one), 422, "validation")

    def test_a_password_change_or_revocation_ends_a_half_login_without_using_the_code(self):
        c = self.browser()
        token = self.sign_in(c).json()["csrf_token"]
        credentials.set_password(self.conn, self.ann, PW2)
        self.error(self.factor(c, token, "recovery_code", self.recovery[0]), 401, "unauthenticated")
        token = self.sign_in(c, password=PW2).json()["csrf_token"]
        self.assertEqual(self.factor(c, token, "recovery_code", self.recovery[0]).status_code, 200)
        other = self.browser()
        token = self.sign_in(other, password=PW2).json()["csrf_token"]
        actions.perform(self.conn, "user.revoke", {"user_id": self.ann}, actor="cli", via="cli")
        self.error(self.factor(other, token, "recovery_code", self.recovery[1]), 401, "unauthenticated")

    def test_no_second_factor_no_sign_in(self):
        self.person("bo")
        c = self.browser()
        self.error(self.sign_in(c, "bo"), 403, "forbidden")
        self.error(self.sign_in(c, "bo", PW2), 422, "validation")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM auth_sessions").fetchone()[0], 0)

    def test_signing_in_again_ends_the_session_the_browser_had(self):
        c = self.browser()
        token = self.signed_in(c).json()["csrf_token"]
        old = c.cookies[SESSION]
        r = self.post(c, "auth/login", {"username": "ann", "password": PW}, token)
        self.assertEqual((r.status_code, r.json()["signed_in"]), (200, False), r.text)
        self.assertEqual([x[0] for x in self.conn.execute("SELECT end_reason FROM auth_sessions")], ["logout"])
        replay = self.browser()
        replay.cookies.set(SESSION, old, domain="afc.example.test", path="/")
        self.assertIsNone(self.me(replay)["user"])

    def test_a_wrong_password_leaves_the_session_alone(self):
        c = self.browser()
        token = self.signed_in(c).json()["csrf_token"]
        self.error(self.post(c, "auth/login", {"username": "ann", "password": PW2}, token), 422, "validation")
        self.assertEqual(self.me(c)["user"]["id"], self.ann)

    def test_signing_out_of_a_session_that_just_ended_is_no_error(self):
        c = self.browser()
        token = self.signed_in(c).json()["csrf_token"]
        real = sessions.SessionStore.logout

        async def late(store_, session):
            conn = store_._connect()            # the server's thread: a connection of its own
            conn.execute("UPDATE auth_sessions SET ended_at = created_at, end_reason = 'revoked'")
            conn.close()
            return await real(store_, session)
        with mock.patch.object(sessions.SessionStore, "logout", late):
            r = self.post(c, "auth/logout", {}, token)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(SESSION, c.cookies)

    def test_pre_session_and_half_login_survive_a_restart(self):
        c = self.browser()
        token = self.me(c)["csrf_token"]
        after = self.browser(app=self.new_app())
        after.cookies = c.cookies
        first = self.sign_in_with(after, token)
        self.assertEqual(first.status_code, 200, first.text)
        again = self.browser(app=self.new_app())
        again.cookies = after.cookies
        self.assertEqual(self.factor(again, first.json()["csrf_token"]).status_code, 200)

    def sign_in_with(self, c, token):
        return self.post(c, "auth/login", {"username": "ANN", "password": PW}, token)


class TimeZone(Case):
    """`me` names the person and their display zone; account/time-zone sets it (D-148, plan §S8)."""

    def zone(self, c, zone):
        return self.post(c, "account/time-zone", {"time_zone": zone}, self.me(c)["csrf_token"])

    def window_tz(self):
        return actions.effective_setting(self.conn, "window_tz")[0]

    def test_me_before_and_after_choosing(self):
        c = self.browser()
        self.signed_in(c)
        body = self.me(c)
        self.assertEqual((body["user"]["name"], body["user"]["time_zone_set"], body["time_zone"]),
                         ("ann", False, "Europe/Berlin"))
        r = self.zone(c, "Pacific/Auckland")
        self.assertEqual((r.status_code, r.json()), (200, {"time_zone": "Pacific/Auckland"}), r.text)
        body = self.me(c)
        self.assertEqual((body["user"]["time_zone_set"], body["time_zone"]), (True, "Pacific/Auckland"))
        self.assertEqual(self.window_tz(), "Europe/Berlin", "not an owner: the run windows stay")

    def owner(self, user_id):
        actions.perform(self.conn, "grant.set", {"user_id": user_id, "scope": "owner"}, actor="cli", via="cli")

    def signed_in_as(self, name):
        """A second person with all factors, signed in on a browser of their own; -> (id, browser)."""
        uid = self.person(name)
        seed = totp.new_seed()
        credentials.replace_totp(self.conn, uid, seed, totp.code_at(seed, totp.step_at(time.time() - 3600)),
                                 now=time.time() - 3600)
        code = credentials.new_recovery_codes(self.conn, uid)[0]
        c = self.browser()
        first = self.sign_in(c, name)
        self.assertEqual(self.factor(c, first.json()["csrf_token"], "recovery_code", code).status_code, 200)
        return uid, c

    def moves(self, c):
        return self.me(c)["user"]["time_zone_moves_run_hours"]

    def test_the_first_owners_first_choice_moves_the_run_windows(self):
        self.owner(self.ann)
        c = self.browser()
        self.signed_in(c)
        self.assertTrue(self.moves(c))
        self.assertEqual(self.zone(c, "Pacific/Auckland").status_code, 200)
        self.assertEqual(self.window_tz(), "Pacific/Auckland")
        anonymous = self.browser()
        self.assertEqual(self.me(anonymous)["time_zone"], "Pacific/Auckland")
        actors = [r["actor"] for r in self.conn.execute(
            "SELECT actor FROM audit_log WHERE action IN ('user.set_display_tz', 'setting.set')")]
        self.assertEqual(actors, [f"user:{self.ann}"] * 2)
        # any later change is the display only, the first owner's too
        self.assertFalse(self.moves(c))
        self.assertEqual(self.zone(c, "America/Lima").status_code, 200)
        self.assertEqual((self.window_tz(), self.me(c)["time_zone"]), ("Pacific/Auckland", "America/Lima"))

    def test_a_later_owners_choice_is_their_display_only(self):
        self.owner(self.ann)
        bob, c = self.signed_in_as("bob")
        self.owner(bob)
        self.assertFalse(self.moves(c), "even before the first owner chose")
        self.assertEqual(self.zone(c, "Pacific/Auckland").status_code, 200)
        self.assertEqual((self.window_tz(), self.me(c)["time_zone"]), ("Europe/Berlin", "Pacific/Auckland"))

    def test_a_revoked_first_owner_keeps_the_place(self):
        self.owner(self.ann)
        bob, c = self.signed_in_as("bob")
        self.owner(bob)
        actions.perform(self.conn, "user.revoke", {"user_id": self.ann}, actor="cli", via="cli")
        self.assertFalse(self.moves(c))
        self.assertEqual(self.zone(c, "Pacific/Auckland").status_code, 200)
        self.assertEqual(self.window_tz(), "Europe/Berlin")

    def test_nobody_moves_up_when_the_first_owners_role_is_taken_away(self):
        """D-446: neither the next owner nor a third one, and the first owner is the first again with the role back."""
        self.owner(self.ann)
        bob, c = self.signed_in_as("bob")
        cleo, d = self.signed_in_as("cleo")
        self.owner(bob)
        self.owner(cleo)
        actions.perform(self.conn, "grant.remove", {"user_id": self.ann, "scope": "owner"}, actor="cli", via="cli")
        for browser in (c, d):
            self.assertFalse(self.moves(browser))
            self.assertEqual(self.zone(browser, "Pacific/Auckland").status_code, 200)
        self.assertEqual(self.window_tz(), "Europe/Berlin")
        a = self.browser()
        self.signed_in(a)
        self.assertFalse(self.moves(a), "no owner now")
        self.owner(self.ann)
        self.assertTrue(self.moves(a))

    def test_a_former_first_owner_can_still_set_their_display(self):
        self.owner(self.ann)
        bob, _ = self.signed_in_as("bob")
        self.owner(bob)
        actions.perform(self.conn, "grant.remove", {"user_id": self.ann, "scope": "owner"}, actor="cli", via="cli")
        c = self.browser()
        self.signed_in(c)
        self.assertEqual(self.zone(c, "Pacific/Auckland").status_code, 200)
        self.assertEqual((self.window_tz(), self.me(c)["time_zone"]), ("Europe/Berlin", "Pacific/Auckland"))

    def test_an_owner_whose_sign_in_came_later_is_not_the_first(self):
        early = actions.perform(self.conn, "user.create_person", {"label": "x", "username": "x"}, actor="cli",
                                via="cli")["user_id"]
        with store.transaction(self.conn):
            login = store.get_person_login(self.conn, early)
            self.conn.execute("DELETE FROM person_logins WHERE user_id=?", (early,))
        self.owner(early)                                       # an owner without a sign-in of their own
        self.owner(self.ann)
        self.assertEqual(store.first_person_owner(self.conn), self.ann)
        self.clock.advance(seconds=1)
        store.add_person_login(self.conn, early, login["username"], None)
        self.assertEqual(store.first_person_owner(self.conn), self.ann)

    def test_an_owner_by_a_group_counts_as_the_first_too(self):
        group = [{"group": "admins", "grant": "owner"}]

        def sync(groups):
            actions.perform(self.conn, "grant.sync_groups", {"user_id": self.ann, "groups": groups, "provider": "idp",
                                                             "group_map": group}, actor=f"user:{self.ann}",
                            via="dashboard")
        sync(["admins"])
        bob, _ = self.signed_in_as("bob")
        self.owner(bob)
        sync([])
        self.assertEqual(store.first_person_owner(self.conn), self.ann)

    def test_unknown_zones_and_signed_out_browsers_change_nothing(self):
        anonymous = self.browser()
        self.error(self.zone(anonymous, "UTC"), 401, "unauthenticated")
        c = self.browser()
        self.signed_in(c)
        for zone in ("Mars/Olympus", "", "../etc/passwd"):
            self.error(self.zone(c, zone), 422, "validation")
        self.assertFalse(self.me(c)["user"]["time_zone_set"])


class Guessing(Case):
    def test_unknown_revoked_and_wrong_password_answer_alike(self):
        gone = self.person("gone")
        actions.perform(self.conn, "user.revoke", {"user_id": gone}, actor="cli", via="cli")
        answers, took = [], {}
        for name, password in (("ann", PW2), ("nobody", PW2), ("gone", PW), ("no such name!", PW2)):
            c = self.browser()
            token = self.me(c)["csrf_token"]
            with mock.patch.object(passwords, "verify_password", wraps=passwords.verify_password) as verify:
                start = time.perf_counter()
                r = self.post(c, "auth/login", {"username": name, "password": password}, token)
                took[name] = time.perf_counter() - start
            self.assertEqual(verify.call_count, 1, name)         # the same hashing work for each
            answers.append((r.status_code, r.json()["error"]["code"], r.json()["error"]["message"],
                            "set-cookie" in r.headers))
        self.assertEqual(set(answers), {(422, "validation", "name or password is wrong", False)})
        self.assertLess(max(took.values()), 4 * min(took.values()) + 0.1, took)

    def test_the_limit_backs_off_and_alerts_once(self):
        c = self.browser()
        for _ in range(5):
            self.error(self.sign_in(c, password=PW2), 422, "validation")
        r = self.sign_in(c)                                      # the right password waits too
        self.assertEqual(self.error(r, 429, "rate_limited")["details"], {"retry_after_s": 60})
        self.assertEqual(r.headers["retry-after"], "60")
        self.error(self.sign_in(self.browser(OTHER)), 429, "rate_limited")        # the account's, from anywhere
        self.assertEqual(self.failures(credentials.account_key("ann")), 5)        # a refused try isn't counted
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("ann", self.alerts[0][1])
        self.clock.advance(seconds=61)
        self.error(self.sign_in(c, password=PW2), 422, "validation")
        self.assertEqual(self.error(self.sign_in(c), 429, "rate_limited")["details"], {"retry_after_s": 120})
        self.assertEqual(len(self.alerts), 1)
        self.clock.advance(seconds=121)
        self.assertEqual(self.sign_in(c).status_code, 200)

    def test_wrong_codes_count_against_the_account(self):
        self.set("auth_login_rate", {"account_failures": 3, "ip_failures": 20, "window_min": 15})
        c = self.browser()
        token = self.sign_in(c).json()["csrf_token"]
        wrong = "000000" if self.code() != "000000" else "111111"
        for _ in range(3):
            self.error(self.factor(c, token, code=wrong), 422, "validation")
        self.error(self.factor(c, token), 429, "rate_limited")
        self.error(self.sign_in(self.browser(OTHER)), 429, "rate_limited")
        self.assertEqual(len(self.alerts), 1)

    def test_the_address_limit_covers_every_name_and_never_names_what_was_typed(self):
        self.set("auth_login_rate", {"account_failures": 5, "ip_failures": 3, "window_min": 15})
        c = self.browser()
        for name in ("secret-guess-1", "secret-guess-2", "secret-guess-3"):
            self.error(self.sign_in(c, name), 422, "validation")
        self.error(self.sign_in(c), 429, "rate_limited")
        self.assertEqual(self.sign_in(self.browser(OTHER)).status_code, 200)
        self.assertEqual(len(self.alerts), 1)
        self.assertNotIn("secret-guess", "".join(self.alerts[0]))

    def test_parallel_guesses_cannot_overtake_the_count(self):
        browsers = [(b, self.me(b)["csrf_token"]) for b in (self.browser() for _ in range(9))]
        real, checked, codes = passwords.verify_password, [], []

        def slow(*a):
            checked.append(1)
            time.sleep(0.1)
            return real(*a)

        def guess(c, token):
            codes.append(self.post(c, "auth/login", {"username": "ann", "password": PW2}, token).status_code)
        with mock.patch.object(passwords, "verify_password", slow):
            threads = [threading.Thread(target=guess, args=b) for b in browsers]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        # one already recorded but not yet given back counts twice: fewer than 5 may get through, never more
        self.assertEqual(set(codes), {422, 429}, codes)
        self.assertEqual(len(codes), 9)
        self.assertLessEqual(codes.count(422), 5)
        self.assertEqual(len(checked), codes.count(422))

    def test_at_most_two_hashes_at_once(self):
        browsers = [(b, self.me(b)["csrf_token"]) for b in (self.browser() for _ in range(3))]
        lock, running, peak, codes = threading.Lock(), [0], [0], []

        def slow(*a):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.3)
            with lock:
                running[0] -= 1
            return False

        def guess(c, token, n):
            codes.append(self.post(c, "auth/login", {"username": f"name{n}", "password": PW2}, token).status_code)
        with mock.patch.object(passwords, "verify_password", slow):
            threads = [threading.Thread(target=guess, args=(*b, n)) for n, b in enumerate(browsers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        self.assertEqual((codes, peak[0]), ([422] * 3, 2))

    def test_no_free_hash_place_is_a_503_and_counts_nothing(self):
        c = self.browser()
        token = self.me(c)["csrf_token"]
        self.assertTrue(login._slots.acquire(blocking=False) and login._slots.acquire(blocking=False))
        try:
            with mock.patch.object(login, "HASH_WAIT_S", 0.1):
                r = self.post(c, "auth/login", {"username": "ann", "password": PW2}, token)
        finally:
            login._slots.release()
            login._slots.release()
        self.error(r, 503, "unavailable")
        self.assertEqual(r.headers["retry-after"], "5")
        self.assertEqual(self.failures(credentials.account_key("ann")), 0)
        self.assertEqual(self.sign_in(c).status_code, 200)       # the in-flight count was given back


class Hashing(Case):
    def test_parallel_password_checks_work(self):
        # without passwords' lock these fail or hang (lanes=4): daemon threads, so a hang fails the test
        phc = passwords.hash_password(PW)
        results = []
        threads = [threading.Thread(target=lambda: results.extend(passwords.verify_password(PW, phc)
                                                                  for _ in range(3)), daemon=True)
                   for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(results, [True] * 9)


    def test_the_first_unknown_name_after_a_start_costs_one_hash(self):
        passwords._dummy_hash.cache_clear()
        with mock.patch.object(passwords, "_one_argon2", wraps=passwords._one_argon2) as hashes:
            self.assertFalse(passwords.verify_dummy(PW))
        self.assertEqual(hashes.call_count, 1)

    def test_a_hash_that_hangs_shows_and_the_places_come_back(self):
        c = self.browser()
        token = self.me(c)["csrf_token"]
        with mock.patch.object(passwords, "ARGON2_WAIT_S", 0.05), passwords._ARGON2:
            for _ in range(3):
                r = self.post(c, "auth/login", {"username": "ann", "password": PW}, token)
                self.error(r, 500, "internal")
        self.assertEqual(self.failures(credentials.account_key("ann")), 0)
        self.assertEqual(self.sign_in(c).status_code, 200)


class Address(Case):
    def test_a_forwarded_address_is_ignored_without_a_trusted_proxy(self):
        self.sign_in(self.browser(), password=PW2, **{"X-Forwarded-For": OTHER})
        self.assertEqual(self.failures(credentials.address_key(HOME)), 1)
        self.assertEqual(self.failures(credentials.address_key(OTHER)), 0)

    def test_behind_a_trusted_proxy_the_last_untrusted_hop_counts(self):
        self.set("auth_trusted_proxies", ["192.0.2.0/24"])
        self.sign_in(self.browser(), password=PW2, **{"X-Forwarded-For": f"203.0.113.99, {OTHER}, 192.0.2.3"})
        self.assertEqual(self.failures(credentials.address_key(OTHER)), 1)
        self.assertEqual(self.failures(credentials.address_key("203.0.113.99")), 0)    # the client's own text
        self.sign_in(self.browser(OTHER), "bo", **{"X-Forwarded-For": "203.0.113.99"})  # not from the proxy
        self.assertEqual(self.failures(credentials.address_key(OTHER)), 2)
        r = self.sign_in(self.browser(), **{"X-Forwarded-For": "not an address"})
        self.assertEqual(r.status_code, 500, r.text)

    def test_the_setting_takes_address_ranges_only(self):
        for bad in (["0.0.0.0/0"], ["::/0"], ["0.0.0.0/1"], ["2000::/3"], ["192.0.2.1/24"],
                    ["::ffff:192.0.2.1"], ["fe80::1%eth0"], ["proxy"], [1], "192.0.2.0/24"):
            with self.assertRaises(ValueError, msg=bad):
                self.set("auth_trusted_proxies", bad)
        self.set("auth_trusted_proxies", ["10.0.0.0/8", "fc00::/7", "2001:db8::1", "192.0.2.1"])
        self.assertEqual(actions.effective_setting(self.conn, "auth_trusted_proxies")[0],
                         ["10.0.0.0/8", "fc00::/7", "2001:db8::1/128", "192.0.2.1/32"])


class KnownAddress(Case):
    """6a S7c: failures on someone's name elsewhere don't lock them out where they signed in lately."""
    def lock_from_elsewhere(self, address=OTHER):
        c = self.browser(address)
        for _ in range(5):
            self.sign_in(c, password=PW2)
        self.error(self.sign_in(c), 429, "rate_limited")

    def places(self):
        return [r[0] for r in self.conn.execute("SELECT address_key FROM auth_known_addresses WHERE user_id=?",
                                                (self.ann,))]

    def test_both_steps_still_work_from_a_known_address(self):
        self.signed_in(self.browser())
        self.assertEqual(self.places(), [credentials.address_key(HOME)])
        self.lock_from_elsewhere()
        self.signed_in(self.browser())
        self.error(self.sign_in(self.browser("203.0.113.5")), 429, "rate_limited")    # an unknown one stays locked

    def test_step_up_and_password_change_too(self):
        c = self.browser()
        token = self.signed_in(c).json()["csrf_token"]
        self.lock_from_elsewhere()
        r = self.post(c, "auth/stepup/factor", {"password": PW, "kind": "recovery_code",
                                                 "code": self.recovery.pop()}, token)
        self.assertEqual(r.status_code, 200, r.text)
        r = self.post(c, "account/password", {"current_password": PW, "new_password": PW2}, r.json()["csrf_token"])
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_known_address_has_its_own_full_limit(self):
        self.signed_in(self.browser())
        c = self.browser()
        for _ in range(5):
            self.error(self.sign_in(c, "ANN", password=PW2), 422, "validation")       # any case: one counter
        self.assertEqual(self.error(self.sign_in(c), 429, "rate_limited")["details"], {"retry_after_s": 60})
        self.assertEqual(self.failures(credentials.account_key("ann")), 0)
        self.assertEqual(self.failures(credentials.address_key(HOME)), 5)
        self.assertEqual(self.sign_in(self.browser(OTHER)).status_code, 200)
        self.assertIn("ann", self.alerts[0][1])

    def test_wrong_codes_and_wrong_current_passwords_count_there_as_well(self):
        c = self.browser()
        token = self.signed_in(c).json()["csrf_token"]
        key = credentials.sign_in_key(self.conn, self.ann, "ann", HOME)
        self.assertNotEqual(key, credentials.account_key("ann"))
        d = self.browser()
        half = self.sign_in(d).json()["csrf_token"]
        self.error(self.factor(d, half, "recovery_code", "aaaaa-aaaaa"), 422, "validation")
        self.post(c, "account/password", {"current_password": PW2, "new_password": PW2}, token)
        self.post(c, "auth/stepup/factor", {"password": PW2, "kind": "totp", "code": "123456"}, token)
        self.assertEqual((self.failures(key), self.failures(credentials.account_key("ann"))), (3, 0))

    def test_after_30_days_without_a_sign_in_it_is_unknown_again(self):
        self.signed_in(self.browser())
        self.clock.advance(days=29)
        self.lock_from_elsewhere()
        self.assertEqual(self.sign_in(self.browser()).status_code, 200)
        self.clock.advance(days=2)
        self.lock_from_elsewhere()
        self.error(self.sign_in(self.browser()), 429, "rate_limited")
        self.clock.advance(days=1)
        self.signed_in(self.browser("203.0.113.5"))                          # any full sign-in prunes the old ones
        self.assertEqual(self.places(), [credentials.address_key("203.0.113.5")])

    def test_it_survives_the_pruning_of_old_sessions(self):
        self.signed_in(self.browser())
        self.clock.advance(days=25)
        self.signed_in(self.browser(OTHER))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0], 1)
        self.assertIn(credentials.address_key(HOME), self.places())

    def test_only_a_complete_sign_in_counts_not_the_password_alone_or_a_remembered_device(self):
        c = self.browser()
        r = self.signed_in(c, remember_device=True)
        self.post(c, "auth/logout", {}, r.json()["csrf_token"])
        self.assertEqual(self.sign_in(self.browser("203.0.113.5")).status_code, 200)        # half way
        moved = self.browser(OTHER)
        moved.cookies.set(DEVICE, c.cookies[DEVICE], domain="afc.example.test", path="/")
        self.assertEqual(self.sign_in(moved).json()["signed_in"], True)
        self.assertEqual(self.places(), [credentials.address_key(HOME)])

    def test_an_ipv6_client_is_its_64(self):
        self.signed_in(self.browser("2001:db8:1:2::1"))
        self.lock_from_elsewhere()
        self.error(self.sign_in(self.browser("2001:db8:1:3::1")), 429, "rate_limited")
        self.assertEqual(self.sign_in(self.browser("2001:db8:1:2:ffff::9")).status_code, 200)

    def test_behind_a_proxy_the_clients_address_is_what_is_known(self):
        self.set("auth_trusted_proxies", ["192.0.2.0/24"])
        c = self.browser()
        c.headers["X-Forwarded-For"] = "203.0.113.5"
        self.signed_in(c)
        self.assertEqual(self.places(), [credentials.address_key("203.0.113.5")])

    def test_resetting_or_revoking_clears_it(self):
        self.signed_in(self.browser())
        actions.perform(self.conn, "auth.clear_factors", {"user_id": self.ann}, actor="cli", via="cli")
        self.assertEqual(self.places(), [])
        bo = self.person("bo")
        store.put_known_address(self.conn, bo, credentials.address_key(HOME))
        actions.perform(self.conn, "user.revoke", {"user_id": bo}, actor="cli", via="cli")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM auth_known_addresses").fetchone()[0], 0)

    def test_the_persons_own_changes_keep_it(self):
        """A known address opens nothing, it only keeps others' failures from locking the person out: forgetting it
        when they change something (an attack is when they do) would hand the lock-out back."""
        c = self.browser()
        token = self.signed_in(c, remember_device=True).json()["csrf_token"]
        for path, body in (("account/sessions/end-others", {}), ("account/devices/forget-all", {}),
                           ("account/password", {"current_password": PW, "new_password": PW + "!"})):
            self.assertEqual(self.post(c, path, body, token).status_code, 200, path)
            self.assertEqual(self.places(), [credentials.address_key(HOME)], path)
        self.lock_from_elsewhere()
        self.assertEqual(self.sign_in(self.browser(), password=PW + "!").status_code, 200)

    def test_no_plain_address_in_the_database_the_audit_log_or_the_log(self):
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("dashboard").debug("start")
            self.signed_in(self.browser())
            self.lock_from_elsewhere()
        dump = "\n".join(self.conn.iterdump())
        for address in (HOME, OTHER):
            self.assertNotIn(address, dump)
            self.assertNotIn(address, "\n".join(x for x in logs.output if "httpx" not in x))
        audit = str([tuple(r) for r in self.conn.execute("SELECT * FROM audit_log")])
        self.assertNotIn(credentials.address_key(HOME), audit)

    def test_an_older_database_gains_the_table_and_keeps_its_rows(self):
        self.signed_in(self.browser())
        self.conn.execute("DROP TABLE auth_known_addresses")          # as before S7c
        sessions_before = self.conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0]
        conn = store.connect(self.db)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0], sessions_before)
        self.assertEqual(int(store.get_meta(conn, "schema_version")), store.SCHEMA_VERSION)
        self.signed_in(self.browser())
        self.assertEqual(self.places(), [credentials.address_key(HOME)])


class Remembered(Case):
    def test_a_remembered_device_skips_the_code_but_never_the_password(self):
        c = self.browser()
        r = self.signed_in(c, remember_device=True)
        cookie = next(v for v in r.headers.get_list("set-cookie") if v.startswith(DEVICE + "="))
        for flag in ("Path=/", "Max-Age=604800", "Secure", "HttpOnly", "SameSite=Strict"):
            self.assertIn(flag, cookie)
        self.post(c, "auth/logout", {}, r.json()["csrf_token"])
        self.assertIn(DEVICE, c.cookies)                          # signing out keeps the device
        self.error(self.sign_in(c, password=PW2), 422, "validation")
        r = self.sign_in(c)
        self.assertEqual((r.json()["signed_in"], r.json()["second_factors"]), (True, []), r.text)
        self.assertEqual(self.me(c)["user"]["id"], self.ann)
        bo = self.person("bo")
        credentials.new_recovery_codes(self.conn, bo)
        self.assertEqual(self.sign_in(c, "bo").json()["signed_in"], False)      # another account: a code is owed
        credentials.set_password(self.conn, self.ann, PW2)
        self.assertEqual(self.sign_in(c, password=PW2).json()["signed_in"], False)

    def test_a_remembered_device_never_opens_the_reauth_window(self):
        c = self.browser()
        r = self.signed_in(c, remember_device=True)
        self.post(c, "auth/logout", {}, r.json()["csrf_token"])
        self.assertEqual(self.sign_in(c).json()["signed_in"], True)
        rows = self.conn.execute("SELECT factors, authenticated_at FROM auth_sessions ORDER BY id").fetchall()
        self.assertIsNotNone(rows[0]["authenticated_at"])                 # both factors: a full authentication
        self.assertEqual((rows[1]["factors"], rows[1]["authenticated_at"]), ('["password"]', None))

    def test_a_password_changed_while_signing_in_is_a_401(self):
        c = self.browser()
        r = self.signed_in(c, remember_device=True)
        self.post(c, "auth/logout", {}, r.json()["csrf_token"])
        real = credentials.login_password

        def changed(conn, user_id, password):
            checked = real(conn, user_id, password)
            credentials.set_password(conn, user_id, PW2)
            return checked
        with mock.patch.object(credentials, "login_password", changed):
            self.error(self.sign_in(c), 401, "unauthenticated")
        self.assertIsNone(self.me(c)["user"])

    def test_others_failures_do_not_lock_the_remembered_browser_out(self):
        c = self.browser()
        r = self.signed_in(c, remember_device=True)
        self.post(c, "auth/logout", {}, r.json()["csrf_token"])
        stranger = self.browser(OTHER)
        for _ in range(5):
            self.sign_in(stranger, password=PW2)
        self.error(self.sign_in(stranger), 429, "rate_limited")
        self.assertEqual(self.sign_in(c).json()["signed_in"], True)

    def test_zero_days_remembers_nothing_and_a_made_up_cookie_is_ignored(self):
        self.set("auth_remember_device_days", 0)
        c = self.browser()
        r = self.signed_in(c, remember_device=True)
        self.assertEqual(r.json()["remember_days"], 0)
        self.assertNotIn(DEVICE, c.cookies)
        d = self.browser()
        d.cookies.set(DEVICE, "x" * 43, domain="afc.example.test", path="/")
        self.assertEqual(self.sign_in(d).json()["signed_in"], False)


class Failing(Case):
    def test_a_body_nested_too_deep_is_a_400(self):
        c = self.browser()
        r = c.post("/api/v1/auth/login", content="[" * 60000, headers={
            "Origin": PUBLIC, "Content-Type": "application/json", "X-CSRF-Token": self.me(c)["csrf_token"]})
        self.error(r, 400, "validation")

    def test_a_database_error_is_reported_once_and_a_refusal_is_a_403(self):
        reported = threading.Event()
        seen = []

        def report(e, **kw):
            seen.append(kw["action"])
            reported.set()
        c = self.browser()
        token = self.me(c)["csrf_token"]
        with mock.patch.object(store, "report_db_error", report), \
                mock.patch.object(credentials, "find_login", side_effect=store.DBError("broken", "io")):
            for _ in range(2):
                r = self.post(c, "auth/login", {"username": "ann", "password": PW}, token)
                self.assertGreaterEqual(r.status_code, 500, r.text)
        self.assertTrue(reported.wait(5))
        self.assertEqual(seen, ["dashboard.auth_login"])
        with mock.patch.object(credentials, "find_login", side_effect=actions.Forbidden("not yours")):
            self.error(self.post(c, "auth/login", {"username": "ann", "password": PW}, token), 403, "forbidden")


if __name__ == "__main__":
    unittest.main()
