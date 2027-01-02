"""The one way a page's press is written (dashboard/writes.py, docs/phase7_plan.md §3.1), over the three writes
that exist and two made-up endpoints. Names and texts are made up."""
from __future__ import annotations

import inspect
import json
import re
import sqlite3
import typing
import unittest
import uuid
from unittest import mock

from test_dashboard import PUBLIC, SKIP
import test_dashboard_page_projects as projects_page
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import actions
    import runner
    import store
    from dashboard import read_views, routes, sessions, writes
    from dashboard.api_types import Model
    from dashboard.app import create_app
    from dashboard.security import WRITE_METHODS

# the writes that don't go through writes.perform, each group with why
OUTSIDE = {
    "signing in, out and again": (
        "auth_login", "auth_factor", "auth_logout", "auth_oidc_begin", "auth_passkey_login_begin",
        "auth_passkey_login_finish", "auth_passkey_factor_begin", "auth_passkey_factor_finish",
        "auth_stepup_factor", "auth_stepup_passkey_begin", "auth_stepup_passkey_finish", "auth_stepup_oidc_begin"),
    "the first account and a computer's registration, before anyone is signed in": (
        "setup_check", "setup_begin", "setup_confirm", "setup_passkey_begin", "setup_passkey_finish",
        "setup_passkey_confirm", "machines_register"),
    "one's own ways to sign in and sessions: they give the browser another session (6a, 6b)": (
        "auth_passkey_register_begin", "auth_passkey_register_finish", "auth_passkey_confirm",
        "account_passkey_rename", "account_passkey_remove", "account_time_zone", "account_provider_link",
        "account_provider_unlink", "account_password", "account_app_begin", "account_app_confirm",
        "account_recovery_codes_begin", "account_recovery_codes_confirm", "account_session_end",
        "account_sessions_end_others", "account_device_forget", "account_devices_forget_all"),
    "the sign-in provider's settings, which ask the provider first (6b)": (
        "auth_oidc_settings_save", "auth_oidc_test"),
}
# what a sentence a person reads never holds: a command, a path, SQL or a traceback
NOT_PLAIN = re.compile(r"tasks\.py|Traceback|\bSELECT\b|\bINSERT\b|\bUPDATE\b|sqlite|\.py\b|(^|\s)/\w|#\d")

if not SKIP:
    class EditRequest(Model):
        project: int
        name: str | None
        version: int | None

    class Done(Model):
        id: int

    async def edit(call):
        body = call.json_body(EditRequest)
        fields = {} if body.name is None else {"name": body.name}
        await writes.perform(call, "project.edit", {"project": body.project, "version": body.version, **fields},
                             wake=True)
        return routes.Reply(Done(id=body.project))

    async def broken(call):
        raise ValueError("a bug in the handler")

    def endpoint(name, handler, role):
        return routes.Endpoint(name, "POST", "/api/v1/" + name.replace("_", "-"), "session", EditRequest, Done,
                               handler, "test", role=role, project="project", idempotent=True)


@unittest.skipIf(bool(SKIP), SKIP)
class Helper(Data):
    client = projects_page.Endpoints.client

    def setUp(self):
        super().setUp()
        self.table = routes.ENDPOINTS + (endpoint("t_edit", edit, "manager"), endpoint("t_loose", edit, "viewer"),
                                         endpoint("t_broken", broken, "manager"))
        self.app = self.start()
        self.clients, self.users = {}, {}
        for name, grants in {"owner": [("owner", None, None)], "second": [("owner", None, None)],
                             "viewer a, manager b": [("project", self.a, "viewer"), ("project", self.b, "manager")],
                             "no role": []}.items():
            self.clients[name] = self.client(*grants)
            self.users[name] = self.conn.execute("SELECT MAX(id) FROM users").fetchone()[0]
        patch = mock.patch.object(runner, "wake")
        self.wake = patch.start()
        self.addCleanup(patch.stop)

    def start(self):
        return create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db,
                          endpoints=self.table)

    def press(self, who, body, path="t-edit", key=None):
        client = self.clients[who]
        headers = {"Origin": PUBLIC, "Content-Type": "application/json", "Idempotency-Key": key or str(uuid.uuid4())}
        cookie = client.cookies.get(sessions.COOKIE)
        if cookie:
            headers["X-CSRF-Token"] = sessions.csrf_token(cookie)
        return client.post("/api/v1/" + path, content=json.dumps(body), headers=headers)

    def body(self, name="gamma", project=None, version=None):
        return {"project": project or self.a, "name": name, "version": version}

    def assertRefused(self, response, status, code, words=None):
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (status, code), response.text)
        message = response.json()["error"]["message"]
        self.assertIsNone(NOT_PLAIN.search(message), message)
        if words is not None:
            self.assertEqual(message, words)

    def audited(self):
        return [r["actor"] for r in self.conn.execute("SELECT actor FROM audit_log WHERE action='project.edit'")]

    def test_a_write_is_the_persons_audited_and_wakes_after_the_commit(self):
        seen = []

        def look():
            other = sqlite3.connect(self.db)
            seen.append(other.execute("SELECT name FROM projects WHERE id=?", (self.a,)).fetchone()[0])
            other.close()

        self.wake.side_effect = look
        self.assertEqual(self.press("owner", self.body()).json(), {"id": self.a})
        self.assertEqual(seen, ["gamma"])                       # another connection saw it: committed
        self.assertEqual(self.audited(), [f"user:{self.users['owner']}"])

    def test_each_role(self):
        self.assertRefused(self.press("viewer a, manager b", self.body()), 403, "forbidden")
        self.assertRefused(self.press("no role", self.body()), 403, "forbidden")
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        self.assertIn(self.press("nobody", self.body()).status_code, (401, 403))
        # the action's own refusal, past an endpoint that asked too little
        self.assertRefused(self.press("viewer a, manager b", self.body(), "t-loose"), 403, "forbidden")
        name = self.conn.execute("SELECT name FROM projects WHERE id=?", (self.a,)).fetchone()[0]
        self.assertEqual((name, self.wake.call_count), ("alpha", 0))        # the refusal is on record, no write
        self.assertEqual(self.press("viewer a, manager b", self.body(project=self.b)).status_code, 200)

    def test_the_actions_refusals_in_the_one_error_shape(self):
        self.assertRefused(self.press("owner", self.body(project=999999)), 404, "not_found", "not found")
        self.assertRefused(self.press("owner", self.body(version=999)), 409, "conflict")
        self.assertRefused(self.press("owner", self.body(name="x" * 201)), 422, "validation")
        self.assertEqual(self.wake.call_count, 0)

    def test_a_database_error_is_503_and_a_value_error_outside_the_helper_500(self):
        with mock.patch.object(actions, "perform", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertRefused(self.press("owner", self.body()), 503, "unavailable")
        self.assertRefused(self.press("owner", self.body(), "t-broken"), 500, "internal")

    def test_a_retry_is_one_write_also_after_a_restart(self):
        key = str(uuid.uuid4())
        self.assertEqual(self.press("owner", self.body(), key=key).status_code, 200)
        self.app = self.start()
        client = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        client.cookies.set(sessions.COOKIE, self.clients["owner"].cookies.get(sessions.COOKIE))
        self.clients["owner"] = client
        self.assertEqual(self.press("owner", self.body(), key=key).json(), {"id": self.a})
        self.assertEqual((len(self.audited()), self.wake.call_count), (1, 1))

    def test_a_key_belongs_to_one_person_and_one_press(self):
        key = str(uuid.uuid4())
        self.press("owner", self.body(), key=key)
        self.assertRefused(self.press("second", self.body(), key=key), 409, "conflict", writes.KEY_USED)
        self.assertRefused(self.press("owner", self.body("delta"), key=key), 409, "conflict", writes.KEY_USED)
        self.assertEqual(self.wake.call_count, 1)

    def test_120_writes_a_minute_per_person(self):
        now = [1000.0]
        limit = writes.Limit(lambda: now[0])
        for _ in range(writes.WRITES_PER_MINUTE):
            limit.count(1)
        with self.assertRaises(writes.ApiError) as refused:
            limit.count(1)
        self.assertEqual((refused.exception.status, refused.exception.code, refused.exception.headers),
                         (429, "rate_limited", {"Retry-After": "60"}))
        limit.count(2)                                          # another person
        now[0] += 60
        limit.count(1)

    def test_the_limit_is_the_persons_tabs_together_and_40_quick_writes_pass(self):
        for i in range(40):
            self.assertEqual(self.press("owner", self.body(f"n{i}")).status_code, 200)
        with mock.patch.object(writes, "WRITES_PER_MINUTE", 40):
            self.clients["other tab"] = self.clients["owner"]
            self.assertRefused(self.press("other tab", self.body("more")), 429, "rate_limited")
            self.assertEqual(self.press("second", self.body("more")).status_code, 200)

    def test_the_reader_may_manage_only_where_they_manage(self):
        reader = self.readers()["viewer a, manager b"]
        self.assertEqual({p.id: p.can_manage for p in read_views.projects(self.conn, reader)},
                         {self.a: False, self.b: True})
        cards = self.clients["viewer a, manager b"].get("/api/v1/projects").json()["projects"]
        self.assertEqual({c["id"]: c["can_manage"] for c in cards}, {self.a: False, self.b: True})


@unittest.skipIf(bool(SKIP), SKIP)
class Table(unittest.TestCase):
    def writes(self):
        return [e for e in routes.ENDPOINTS if e.method in WRITE_METHODS]

    def through(self):
        return {e.name for e in self.writes() if "writes.perform(" in inspect.getsource(e.handler)}

    def test_every_write_goes_through_the_helper_or_is_named_with_why(self):
        outside = [name for names in OUTSIDE.values() for name in names]
        self.assertEqual({e.name for e in self.writes()} - self.through(), set(outside))
        self.assertEqual(len(outside), len(set(outside)))

    def test_lengths_are_the_actions_own(self):
        for ep in self.writes():
            if ep.name not in self.through() or ep.request is None:
                continue
            for name, field in ep.request.model_fields.items():
                if str not in (field.annotation, *typing.get_args(field.annotation)):
                    continue
                found = [m.max_length for m in field.metadata if hasattr(m, "max_length")]
                self.assertEqual(len(found), 1, f"{ep.name}.{name} has no max_length")
                if name in writes.LENGTHS:
                    self.assertEqual(found[0], writes.LENGTHS[name], f"{ep.name}.{name}")
        self.assertEqual((writes.LENGTHS["text"], writes.LENGTHS["answer"]), (store.INBOX_TEXT_MAX,) * 2)


if __name__ == "__main__":
    unittest.main()
