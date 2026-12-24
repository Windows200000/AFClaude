#!/usr/bin/env python3
"""Tests for the setup and reset links (phase 6a S7, docs/phase6a_plan.md §3.5; D-293, D-172, D-183, D-439): the
setup_codes table and the setup.mint_code / setup.claim_code actions run under any python3; the links
(dashboard/setup.py), the setup/* endpoints (dashboard/registration.py) and `afclaude admin` need the venv:
    .venv/bin/python -m unittest test_dashboard_setup
"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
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
import identity  # noqa: E402
import store  # noqa: E402

_MISSING = [m for m in ("starlette", "pydantic", "jsonschema", "cryptography", "segno") if importlib.util.find_spec(m) is None]
SKIP = (f"needs Python 3.12 with {', '.join(_MISSING) or 'the web stack'} (not {sys.executable}): "
        "run with .venv/bin/python -m unittest test_dashboard_setup") if _MISSING or sys.version_info < (3, 12) else ""


def h(n):
    return hashlib.sha256(f"id-{n}".encode()).hexdigest()


class Clock:
    def __init__(self):
        self.t = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-setup-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "t.db")
        self.clock = Clock()
        saved = store._utcnow
        store._utcnow = self.clock
        self.addCleanup(setattr, store, "_utcnow", saved)
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)

    def act(self, name, params, actor="cli", via="cli"):
        return actions.perform(self.conn, name, params, actor=actor, via=via)

    def mint(self, kind="first_owner", user_id=None, code_hash=None, ttl_hours=24):
        return self.act("setup.mint_code", {"kind": kind, "user_id": user_id,
                                            "code_hash": code_hash or h("code"), "ttl_hours": ttl_hours})

    def row(self, row_id):
        return store.get_setup_code_by_id(self.conn, row_id)

    def audits(self, action):
        return [a for a in store.audit_log(self.conn, 200) if a["action"] == action]


class MintAndClaim(DbCase):
    def test_mint_stores_only_the_hash_and_is_audited(self):
        res = self.mint(code_hash=h("abc"))
        row = self.row(res["id"])
        self.assertEqual(row["code_hash"], h("abc"))
        self.assertIsNone(row["used_at"])
        self.assertEqual(row["kind"], "first_owner")
        self.assertIsNone(row["user_id"])
        audit = self.audits("setup.mint_code")
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["after"]["kind"], "first_owner")

    def test_mint_rejects_bad_params(self):
        with self.assertRaises(ValueError):
            self.mint(kind="bogus")
        with self.assertRaises(ValueError):
            self.mint(ttl_hours=0)
        with self.assertRaises(ValueError):
            self.mint(ttl_hours=-1)
        with self.assertRaises(ValueError):
            self.mint(kind="first_owner", user_id=7)   # first_owner takes no user_id
        with self.assertRaises(ValueError):
            self.mint(kind="reset", user_id=None)      # reset needs one

    def test_mint_supersedes_the_previous_open_code_of_the_same_kind_and_user(self):
        first = self.mint(code_hash=h("1"))
        second = self.mint(code_hash=h("2"))
        self.assertIsNotNone(self.row(first["id"])["used_at"])
        self.assertIsNone(self.row(second["id"])["used_at"])
        # a different user's open code is untouched
        third = self.mint(kind="reset", user_id=9, code_hash=h("3"))
        self.mint(code_hash=h("4"))   # another first_owner mint
        self.assertIsNone(self.row(third["id"])["used_at"])

    def test_claim_is_single_use_and_audited(self):
        m = self.mint(code_hash=h("x"))
        res = self.act("setup.claim_code", {"id": m["id"], "kind": "first_owner"}, actor="setup", via="dashboard")
        self.assertEqual(res["id"], m["id"])
        self.assertIsNotNone(self.row(m["id"])["used_at"])
        with self.assertRaisesRegex(store.InvalidTransition, "already been used"):
            self.act("setup.claim_code", {"id": m["id"], "kind": "first_owner"}, actor="setup", via="dashboard")
        self.assertEqual(len(self.audits("setup.claim_code")), 1)

    def test_claim_expires(self):
        m = self.mint(code_hash=h("x"), ttl_hours=1)
        self.clock.advance(hours=1, seconds=1)
        with self.assertRaisesRegex(store.InvalidTransition, "expired"):
            self.act("setup.claim_code", {"id": m["id"], "kind": "first_owner"}, actor="setup", via="dashboard")
        self.assertIsNone(self.row(m["id"])["used_at"])   # an expired code is refused, not silently spent

    def test_claim_checks_kind_and_user_match_the_row(self):
        m = self.mint(kind="reset", user_id=5, code_hash=h("x"))
        with self.assertRaises(store.NotFound):
            self.act("setup.claim_code", {"id": m["id"], "kind": "first_owner"}, actor="setup", via="dashboard")
        with self.assertRaises(store.NotFound):
            self.act("setup.claim_code", {"id": m["id"], "kind": "reset", "user_id": 6}, actor="setup", via="dashboard")
        with self.assertRaises(store.NotFound):
            self.act("setup.claim_code", {"id": 999999, "kind": "reset", "user_id": 5}, actor="setup", via="dashboard")

    def test_two_racing_claims_at_the_actions_level_one_winner(self):
        """The guard store.claim_setup_code relies on (UPDATE ... WHERE used_at IS NULL): each
        connection opens its own transaction, as two browser tabs each with their own connection
        would, and SQLite's writer lock serialises them."""
        m = self.mint(code_hash=h("race"))
        results = []

        def attempt():
            conn = store.connect(self.db)
            try:
                results.append(("ok", actions.perform(conn, "setup.claim_code",
                                                       {"id": m["id"], "kind": "first_owner"},
                                                       actor="setup", via="dashboard")))
            except store.InvalidTransition as e:
                results.append(("refused", str(e)))
            finally:
                conn.close()
        threads = [threading.Thread(target=attempt) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for kind, _ in results if kind == "ok"), 1)
        self.assertEqual(sum(1 for kind, _ in results if kind == "refused"), 4)


class ClaudePlanSetting(DbCase):
    def test_default_is_unset_not_a_guessed_plan(self):
        """D-229: AFClaude asks for the plan at first startup, so the code default must not look
        like an answered choice -- "unset" is in CLAUDE_PLANS only so the default passes its own
        check (test_actions.SettingActions.test_registry_metadata), never a real plan."""
        s = actions.settings(self.conn)
        self.assertEqual(s["claude_plan"]["value"], "unset")
        self.assertEqual(actions.CLAUDE_PLAN_UNSET, "unset")
        self.assertEqual(s["claude_plan"]["section"], "host")
        self.assertIn("team", s["claude_plan"]["choices"])

    def test_choices(self):
        with self.assertRaises(ValueError):
            self.act("setting.set", {"key": "claude_plan", "value": "bogus"})
        self.act("setting.set", {"key": "claude_plan", "value": "team"})
        self.assertEqual(actions.get_setting(self.conn, "claude_plan"), "team")


if not SKIP:
    import masterkey
    import setup_steps
    import test_actions
    import test_dashboard_login as base
    from dashboard import credentials, login, registration, setup
    from dashboard.auth import totp
    from tools import afclaude_admin

    PUBLIC, PW, PW2 = base.PUBLIC, base.PW, base.PW2
    CLAUDE_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "AFCLAUDE_AGENT_ID", "CLAUDE_GUARD_DISABLE")
    WRITES = ("setup.claim_code", "user.create_person", "auth.set_password", "auth.set_totp",
              "auth.set_recovery_codes", "grant.set")


@unittest.skipIf(bool(SKIP), SKIP)
class Links(base.Case if not SKIP else unittest.TestCase):
    """The app of the sign-in tests: ann has a password and factors but no role, so the setup is open."""
    def setUp(self):
        super().setUp()
        for name in CLAUDE_VARS:
            os.environ.pop(name, None)

    def token(self, link):
        self.assertTrue(link.startswith(PUBLIC + "/setup#"), link)
        return link.split("#", 1)[1]

    def link(self):
        return self.token(setup.mint_first_owner_link(self.conn, PUBLIC, env={}))

    def reset(self, user_id):
        return self.token(setup.reset_auth(self.conn, user_id, PUBLIC, env={})[1])

    def check(self, c, token):
        r = self.post(c, "setup/check", {"token": token})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def begin(self, c, token, username="owner", password=PW2, **body):
        return self.post(c, "setup/begin", {"token": token, "username": username, "password": password, **body})

    def now_code(self, seed, steps=0):
        return totp.code_at(seed, totp.step_at(self.clock().timestamp()) + steps)

    def begun(self, c, token, **kw):
        r = self.begin(c, token, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return base64.b32decode(r.json()["seed_base32"])

    def confirm(self, c, code):
        return self.post(c, "setup/confirm", {"code": code})

    def status(self, c):
        return c.get("/api/v1/setup/status").json()["status"]

    def rows(self, sql, *args):
        return [tuple(r) for r in self.conn.execute(sql, args).fetchall()]

    def owners(self):
        return self.rows("SELECT user_id FROM grants WHERE scope='owner'")

    def written(self, name="owner"):
        """What a registration would leave behind."""
        return (self.rows("SELECT 1 FROM person_logins WHERE username=?", name), self.owners(),
                self.rows("SELECT count(*) FROM users")[0][0], self.rows("SELECT count(*) FROM credentials")[0][0])

    def log_in(self, c, name, password, seed):
        first = self.sign_in(c, name, password)
        self.assertEqual(first.status_code, 200, first.text)
        r = self.factor(c, first.json()["csrf_token"], "totp",       # the sign-in goes by time.time(); the next step:
                        totp.code_at(seed, totp.step_at(time.time()) + 1))   # the confirmation's code is used
        self.assertEqual(r.status_code, 200, r.text)
        return self.me(c)["user"]

    # ------------------------------------------------ first owner

    def test_link_to_registration_to_sign_in(self):
        c, token = self.browser(), self.link()
        self.assertEqual(self.status(c), "open")
        self.assertEqual(self.check(c, token), {"state": "open", "kind": "first_owner", "username": None})
        before = self.written()
        r = self.begin(c, token)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual((body["username"], body["kind"]), ("owner", "first_owner"))
        self.assertTrue(body["qr_svg"].startswith("data:image/svg+xml"), body["qr_svg"][:40])
        self.assertIn(body["seed_base32"], body["provisioning_uri"])
        seed = base64.b32decode(body["seed_base32"])
        self.assertEqual(self.written(), before)                       # nothing until the code
        self.error(self.confirm(c, "000000" if self.now_code(seed) != "000000" else "111111"), 422, "validation")
        done = self.confirm(c, self.now_code(seed))
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual((done.json()["username"], len(done.json()["recovery_codes"])), ("owner", 10))
        uid = self.rows("SELECT user_id FROM person_logins WHERE username='owner'")[0][0]
        self.assertEqual(self.owners(), [(uid,)])
        self.assertEqual(self.status(c), "done")
        self.assertEqual(self.check(c, token), {"state": "unknown", "kind": None, "username": None})
        self.assertEqual(self.log_in(c, "owner", PW2, seed), {"id": uid, "role": "owner", "name": "owner", "time_zone_set": False,
                                                                "time_zone_moves_run_hours": True})
        other = self.browser()
        first = self.sign_in(other, "owner", PW2)
        r = self.factor(other, first.json()["csrf_token"], "recovery_code", done.json()["recovery_codes"][0])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(any("owner" in (s + b).lower() for s, b in self.alerts), self.alerts)   # the new owner is told

    def test_on_a_copy_of_a_migrated_database(self):
        data = os.path.join(self.tmp, "migrated")
        os.makedirs(data)
        old = os.path.join(data, "v3.db")
        test_actions.MigrationV4("counts").make_v3(old)
        store.migrate(old)
        self.db = os.path.join(data, "copy.db")
        shutil.copy(old, self.db)
        self.conn = store.connect(self.db)
        self.addCleanup(self.conn.close)
        masterkey.forget()
        masterkey.ensure(data, self.conn)
        self.app = self.new_app()
        c, token = self.browser(), self.link()
        seed = self.begun(c, token)
        self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 200)
        self.assertEqual(self.log_in(c, "owner", PW2, seed)["role"], "owner")

    def test_used_replaced_and_made_up_tokens_give_one_answer(self):
        c = self.browser()
        first, second = self.link(), self.link()                       # the new one ends the old one
        seed = self.begun(c, second)
        self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 200)
        answers = [self.check(c, t) for t in (first, second, "A" * 43, "not a token")]
        self.assertEqual(answers, [{"state": "unknown", "kind": None, "username": None}] * 4)
        a, b = self.begin(c, second, "again"), self.begin(c, "A" * 43, "again")
        self.assertEqual(self.error(a, 404, "not_found"), self.error(b, 404, "not_found"))

    def test_the_link_expires_after_24_hours(self):
        c, token = self.browser(), self.link()
        self.clock.advance(hours=23, minutes=59)
        seed = self.begun(c, token)
        self.clock.advance(minutes=2)                                  # expired between begin and confirm
        before = self.written()
        self.error(self.confirm(c, self.now_code(seed)), 404, "not_found")
        self.assertEqual(self.written(), before)
        self.assertEqual(self.check(c, token), {"state": "expired", "kind": "first_owner", "username": None})
        self.assertIn("expired", self.error(self.begin(c, token), 404, "not_found")["message"])

    def test_an_unfinished_registration_runs_out(self):
        c, token = self.browser(), self.link()
        seed = self.begun(c, token)
        self.clock.advance(minutes=11)
        self.error(self.confirm(c, self.now_code(seed)), 409, "conflict")

    def test_only_the_hash_is_stored_and_the_token_is_in_no_log_or_audit_row(self):
        lines = []

        class Keep(logging.Handler):
            def emit(self, record):
                lines.append(self.format(record))
        handler, root = Keep(), logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, level)
        self.addCleanup(root.removeHandler, handler)
        c, token = self.browser(), self.link()
        self.assertEqual(self.rows("SELECT code_hash FROM setup_codes"), [(setup.hash_token(token),)])
        seed = self.begun(c, token)
        self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 200)
        self.assertNotIn(token, "\n".join(self.conn.iterdump()))
        self.assertNotIn(token, "\n".join(lines))

    def test_two_browsers_racing_one_wins(self):
        token = self.link()
        a, b = self.browser(), self.browser(base.OTHER)
        seeds = [self.begun(a, token, username="first"), self.begun(b, token, username="second")]
        tokens = [self.me(a)["csrf_token"], self.me(b)["csrf_token"]]
        answers = [None, None]

        def go(i, c):
            answers[i] = self.post(c, "setup/confirm", {"code": self.now_code(seeds[i])}, tokens[i])
        threads = [threading.Thread(target=go, args=(i, c)) for i, c in enumerate((a, b))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(r.status_code for r in answers), [200, 404], [r.text for r in answers])
        self.assertEqual(len(self.owners()), 1)
        self.assertEqual(len(self.rows("SELECT 1 FROM person_logins WHERE username IN ('first','second')")), 1)

    def test_a_failure_at_any_point_leaves_nothing_and_the_link_usable(self):
        c, token = self.browser(), self.link()
        seed = self.begun(c, token)
        before = self.written()
        real = actions.perform
        for failing in WRITES:
            def perform(conn, name, *a, **kw):
                result = real(conn, name, *a, **kw)
                if name == failing:                      # after its write: the worst moment
                    raise RuntimeError("boom")
                return result
            with mock.patch.object(actions, "perform", perform):
                self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 500, failing)
            self.assertEqual(self.written(), before, failing)
            self.assertEqual(self.check(c, token)["state"], "open", failing)
        self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 200)

    def test_a_person_owner_closes_the_setup_a_machine_or_revoked_one_does_not(self):
        with store.transaction(self.conn):
            machine = store.add_user(self.conn, "machine", "laptop", "cli")["id"]
        self.act_cli("grant.set", user_id=machine, scope="owner")
        gone = self.person("gone")
        self.act_cli("grant.set", user_id=gone, scope="owner")
        with store.transaction(self.conn):
            self.conn.execute("UPDATE users SET revoked_at=? WHERE id=?", (store.now_iso(), gone))
        c, token = self.browser(), self.link()
        self.assertEqual((self.status(c), self.check(c, token)["state"]), ("open", "open"))
        self.act_cli("grant.set", user_id=self.ann, scope="owner")
        self.assertEqual((self.status(c), self.check(c, token)["state"]), ("done", "unknown"))
        self.error(self.begin(c, token), 404, "not_found")
        with self.assertRaises(store.InvalidTransition):
            self.link()

    def act_cli(self, name, **params):
        return actions.perform(self.conn, name, params, actor="cli", via="cli")

    def test_a_restore_closes_links_and_does_not_offer_setup_again(self):
        c = self.browser()
        self.act_cli("grant.set", user_id=self.ann, scope="owner")
        token = self.reset(self.ann)
        self.act_cli("install.restored", source={"install_id": store.get_meta(self.conn, "install_id"), "install_epoch": 1, "created_at": store.now_iso(),
                                                 "app_version": "x", "schema_version": store.SCHEMA_VERSION,
                                                 "bundle_sha256": "0" * 64, "kind": "daily"})
        self.assertEqual((self.status(c), self.check(c, token)["state"]), ("done", "unknown"))

    def test_bad_names_and_passwords_spend_nothing(self):
        c, token = self.browser(), self.link()
        for name in (None, "", "-x", "a b", "ü"):
            self.error(self.begin(c, token, username=name), 422, "validation")
        self.error(self.begin(c, token, username="ANN"), 409, "conflict")
        self.error(self.begin(c, token, password="short"), 422, "validation")
        self.assertEqual(self.error(self.begin(c, token, password="abcd" * 32 + "x"), 422, "validation")["message"],
                         "The password can have at most 128 characters.")
        self.assertEqual(self.check(c, token)["state"], "open")

    def test_a_signed_in_browser_is_told_to_sign_out(self):
        c, token = self.browser(), self.link()
        self.signed_in(c)
        self.error(self.begin(c, token), 409, "conflict")

    def test_a_lost_answer_to_the_confirmation_is_given_again_to_the_same_browser(self):
        c, token = self.browser(), self.link()
        seed = self.begun(c, token)
        code = self.now_code(seed)
        first = self.confirm(c, code)                          # written; say this never arrived
        after = self.written(), self.rows("SELECT COUNT(*) FROM audit_log")
        again = self.confirm(c, code)
        self.assertEqual((again.status_code, again.json()), (200, first.json()), again.text)
        self.clock.advance(seconds=90)                         # a newer code of the same app does it too
        self.assertEqual(self.confirm(c, self.now_code(seed)).json(), first.json())
        self.assertEqual((self.written(), self.rows("SELECT COUNT(*) FROM audit_log")), after, "nothing is written")
        self.assertNotIn(first.json()["recovery_codes"][0], "\n".join(self.conn.iterdump()))
        self.error(self.confirm(self.browser(), self.now_code(seed)), 409, "conflict")      # another browser
        self.clock.advance(seconds=registration.PENDING_TTL_S)
        self.error(self.confirm(c, self.now_code(seed)), 409, "conflict")

    def test_the_repeated_answer_ends_with_wrong_codes_and_with_the_sign_in(self):
        c = self.browser()
        seed = self.begun(c, self.link())
        done = self.confirm(c, self.now_code(seed)).json()
        wrong = "000000" if self.now_code(seed) != "000000" else "111111"
        for _ in range(registration.REPEAT_MISSES - 1):
            self.error(self.confirm(c, wrong), 422, "validation")
        self.assertEqual(self.confirm(c, self.now_code(seed)).json(), done)
        self.error(self.confirm(c, wrong), 422, "validation")
        self.error(self.confirm(c, self.now_code(seed)), 409, "conflict")

        self.act_cli("grant.set", user_id=self.ann, scope="owner")
        seed = self.begun(c, self.reset(self.ann), username=None)
        self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 200)
        self.log_in(c, "ann", PW2, seed)
        self.error(self.confirm(c, self.now_code(seed)), 409, "conflict")

    def test_the_password_hash_takes_a_hash_slot(self):
        c, token = self.browser(), self.link()
        with mock.patch.object(login, "HASH_WAIT_S", 0.1), mock.patch.object(login, "_slots", threading.Semaphore(0)):
            self.error(self.begin(c, token), 503, "unavailable")

    def test_guessed_tokens_are_rate_limited_per_address(self):
        c = self.browser()
        codes = [self.post(c, "setup/check", {"token": "A" * 43}).status_code for _ in range(40)]
        self.assertIn(429, codes)
        self.assertEqual(set(codes), {200, 429})
        self.error(self.begin(c, "B" * 43), 429, "rate_limited")
        self.assertEqual(self.check(self.browser(base.OTHER), "A" * 43)["state"], "unknown")

    def test_junk_from_the_same_address_never_blocks_a_real_link(self):
        c, link = self.browser(), self.link()
        for _ in range(21):
            r = self.post(c, "setup/check", {"token": "A" * 43})
        self.error(r, 429, "rate_limited")
        before = self.rows("SELECT COUNT(*) FROM auth_failures")
        self.assertEqual(self.check(c, link)["state"], "open")
        self.assertEqual(self.confirm(c, self.now_code(self.begun(c, link))).status_code, 200)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM auth_failures"), before)

    def test_reaching_the_limit_with_junk_links_tells_the_owner_once(self):
        c = self.browser()
        for _ in range(19):
            self.check(c, "A" * 43)
        self.assertEqual(self.alerts, [])
        for _ in range(6):
            self.post(c, "setup/check", {"token": "short"})
        self.assertEqual([subject for subject, _ in self.alerts], ["Many invalid setup links on the dashboard"])
        self.assertNotIn(base.HOME, self.alerts[0][1])
        self.error(self.sign_in(c), 429, "rate_limited")       # what the alert is about

    def test_setup_writes_need_the_pre_session_and_say_why_they_are_refused(self):
        c = self.browser()
        body = {"token": "A" * 43}
        r = c.post("/api/v1/setup/check", json=body, headers={"Origin": PUBLIC})
        self.assertEqual(self.error(r, 403, "forbidden")["details"], {"reason": "no_session"})
        self.me(c)
        r = self.post(c, "setup/check", body, "wrong")
        self.assertEqual(self.error(r, 403, "forbidden")["details"], {"reason": "csrf_token"})

    def test_no_second_factor_is_told_apart(self):
        self.person("bare")
        r = self.sign_in(self.browser(), "bare")
        self.assertEqual(self.error(r, 403, "forbidden")["details"], {"reason": "no_second_factor"})

    def test_the_setup_actor_writes_only_while_it_spends_the_link(self):
        def setup_act(name, **params):
            return actions.perform(self.conn, name, params, actor="setup", via="dashboard")
        for name, params in (("user.create_person", {"label": "x", "username": "x"}),
                             ("auth.set_password", {"user_id": self.ann, "phc": "x"}),
                             ("grant.set", {"user_id": self.ann, "scope": "owner"})):
            with self.assertRaises(actions.Forbidden, msg=name):
                setup_act(name, **params)
        bob = self.person("bob")
        token = self.reset(self.ann)
        link = setup.find_link(self.conn, setup.hash_token(token))
        with self.assertRaises(actions.Forbidden):              # a reset link: that user's factors and no other write
            with store.transaction(self.conn):
                setup_act("setup.claim_code", id=link.id, kind="reset", user_id=self.ann)
                setup_act("grant.set", user_id=self.ann, scope="owner")
        for name, params in (("user.create_person", {"label": "x", "username": "x"}),
                             ("auth.set_password", {"user_id": bob, "phc": "x", "version": 0})):
            with self.assertRaises(actions.Forbidden, msg=name):
                with store.transaction(self.conn):
                    setup_act("setup.claim_code", id=link.id, kind="reset", user_id=self.ann)
                    setup_act(name, **params)

    # ------------------------------------------------ reset-auth

    def test_reset_signs_out_clears_and_lets_the_user_register_anew(self):
        self.act_cli("grant.set", user_id=self.ann, scope="owner")
        open_browser = self.browser()
        self.signed_in(open_browser, remember_device=True)
        for _ in range(3):
            credentials.record_failure(self.conn, "ann", base.OTHER)
        devices = "SELECT count(*) FROM remembered_devices WHERE revoked_at IS NULL"
        self.assertEqual(self.rows(devices), [(1,)])
        token = self.reset(self.ann)
        self.assertEqual(self.failures(credentials.account_key("ann")), 0)
        self.assertEqual(self.failures(credentials.address_key(base.OTHER)), 3)
        self.assertEqual(self.rows(devices), [(0,)])
        self.assertIsNone(self.me(open_browser)["user"])
        self.assertEqual(self.rows("SELECT count(*) FROM auth_sessions WHERE ended_at IS NULL AND kind<>'pre'"),
                         [(0,)])
        self.assertEqual(self.rows("SELECT count(*) FROM credentials WHERE user_id=?", self.ann), [(0,)])
        c = self.browser()
        self.assertEqual(self.check(c, token), {"state": "open", "kind": "reset", "username": "ann"})
        self.error(self.begin(c, token, username="bob"), 422, "validation")
        seed = self.begun(c, token, username=None)
        self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 200)
        self.assertEqual(self.log_in(c, "ann", PW2, seed), {"id": self.ann, "role": "owner", "name": "ann", "time_zone_set": False,
                                                                "time_zone_moves_run_hours": True})
        self.assertEqual(self.owners(), [(self.ann,)])
        self.assertNotEqual(self.sign_in(self.browser(), "ann", PW).status_code, 200)
        self.assertEqual(self.check(c, token)["state"], "unknown")

    def test_a_reset_unlocks_the_addresses_the_person_signed_in_from_too(self):
        places = [base.HOME, base.OTHER, "203.0.113.5", "203.0.113.6", "203.0.113.7"]
        for place in places:
            self.signed_in(self.browser(place))
        for _ in range(5):
            self.sign_in(self.browser(), password=PW2 + "x")
        self.error(self.sign_in(self.browser()), 429, "rate_limited")
        keys = [credentials.sign_in_key(self.conn, self.ann, "ann", place) for place in places]
        self.assertEqual(self.failures(keys[0]), 5)
        c, token = self.browser(), self.reset(self.ann)
        self.assertEqual([self.failures(key) for key in keys], [0] * 5)
        seed = self.begun(c, token, username=None)
        self.assertEqual(self.confirm(c, self.now_code(seed)).status_code, 200)
        self.assertEqual(self.log_in(c, "ann", PW2, seed)["id"], self.ann)       # known here again
        self.assertEqual(self.sign_in(self.browser(), password=PW2).status_code, 200)

    def test_a_reset_that_is_refused_changes_nothing(self):
        def left():
            return self.rows("SELECT count(*) FROM credentials"), self.rows("SELECT count(*) FROM setup_codes")
        before = left()
        for env in ({"CLAUDECODE": "1"}, {"CLAUDE_CODE_SESSION_ID": "s"}, {"AFCLAUDE_AGENT_ID": "a"},
                    {"CLAUDE_GUARD_DISABLE": "1"}):
            with self.assertRaises(setup.ClaudeRefused, msg=env):
                setup.reset_auth(self.conn, self.ann, PUBLIC, env=env)
            with self.assertRaises(setup.ClaudeRefused, msg=env):
                setup.mint_first_owner_link(self.conn, PUBLIC, env=env)
        with self.assertRaises(ValueError):
            setup.reset_auth(self.conn, self.ann, "http://afc.example.test", env={})
        with self.assertRaises(LookupError):
            setup.reset_auth(self.conn, 999, PUBLIC, env={})
        with mock.patch.object(setup, "_mint", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            setup.reset_auth(self.conn, self.ann, PUBLIC, env={})
        self.assertEqual(left(), before)

    # ------------------------------------------------ the server's commands

    def admin(self, *argv, terminal=True, **env):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"AFCLAUDE_PUBLIC_URL": PUBLIC, **env}), \
                mock.patch.object(identity, "at_terminal", lambda: terminal), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = afclaude_admin.main(["--db", self.db, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_admin_commands(self):
        code, out, _ = self.admin("setup-link")
        self.assertEqual(code, 0)
        self.assertEqual(setup.find_link(self.conn, setup.hash_token(self.token(out.split()[-1]))).state, "open")
        code, out, _ = self.admin("reset-auth", str(self.ann))
        self.assertEqual((code, "ann" in out), (0, True))
        for argv, env in ((("reset-auth", "999"), {}), (("setup-link",), {"CLAUDECODE": "1"}),
                          (("setup-link",), {"AFCLAUDE_PUBLIC_URL": ""})):
            code, out, err = self.admin(*argv, **env)
            self.assertEqual((code, out), (1, ""), (argv, env))
            self.assertTrue(err.startswith("afclaude admin: "), err)

    def test_admin_commands_without_a_terminal_change_nothing(self):
        """D-439: a chat's `docker exec` carries no mark of the chat, but has no terminal either."""
        before = self.rows("SELECT COUNT(*) FROM audit_log"), self.rows("SELECT COUNT(*) FROM credentials")
        for argv in (("setup-link",), ("reset-auth", str(self.ann))):
            code, out, err = self.admin(*argv, terminal=False)
            self.assertEqual((code, out), (1, ""), argv)
            self.assertIn("docker exec -it afclaude-mcp afclaude admin " + " ".join(argv), err)
        self.assertEqual((self.rows("SELECT COUNT(*) FROM audit_log"), self.rows("SELECT COUNT(*) FROM credentials")), before)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM setup_codes")[0][0], 0)

    def test_a_terminal_is_both_ends(self):
        for ends in ((True, True), (True, False), (False, True), (False, False)):
            with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: ends[0])), \
                    mock.patch.object(sys, "stdout", mock.Mock(isatty=lambda: ends[1])):
                self.assertEqual(identity.at_terminal(), all(ends), ends)

    def test_the_setup_ends_with_the_link_where_the_dashboard_is_on(self):
        said = []

        def offer(terminal=True, **environ):
            said.clear()
            setup_steps.offer_owner_link(setup_steps.Env(self.conn, None, "cli", out=said.append, environ=environ,
                                                         at_terminal=lambda: terminal))
            return "\n".join(said)
        self.assertEqual(offer(), "")
        text = offer(AFCLAUDE_PUBLIC_URL=PUBLIC)
        self.assertEqual(setup.find_link(self.conn, setup.hash_token(self.token(text.split()[-1]))).state, "open")
        for refused in (offer(AFCLAUDE_PUBLIC_URL=PUBLIC, CLAUDECODE="1"),
                        offer(terminal=False, AFCLAUDE_PUBLIC_URL=PUBLIC)):      # a logged run keeps no working link
            self.assertNotIn("/setup#", refused)
            self.assertIn("afclaude admin setup-link", refused)
        for url in ("http://dash.example", "https://dash.example/mcp"):          # good enough for MCP only
            self.assertIn("AFCLAUDE_PUBLIC_URL", offer(AFCLAUDE_PUBLIC_URL=url))
        self.act_cli("grant.set", user_id=self.ann, scope="owner")
        self.assertEqual(offer(AFCLAUDE_PUBLIC_URL=PUBLIC), "")


if __name__ == "__main__":
    unittest.main()
