"""Home and its past items (dashboard/pages/home.py, docs/phase6c_plan.md §3.6, §4.1) with real users, grants and
sessions: who gets which question, notice and past item, what only owners get, the empty store, a failed read,
paging and the response cap."""
import base64
import sqlite3
import unittest
from datetime import timedelta
from unittest import mock

from test_dashboard import PUBLIC, SKIP
import test_dashboard_page_projects as projects_page
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

if not SKIP:
    from starlette.testclient import TestClient

    import claude_auth
    import pictures
    import store
    from dashboard import routes, sessions
    from dashboard.app import create_app
    from dashboard.pages import home

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAADCAIAAAA2iEnWAAAAE0lEQVR4nGP4z8AARwz/GRgYAAB3MAf6"
                       "kE2bGAAAAABJRU5ErkJggg==")
BEFORE, AFTER = "2000-01-01T00:00:00.000Z", "2099-01-01T00:00:00.000Z"


@unittest.skipIf(bool(SKIP), SKIP)
class Endpoints(Data):
    client = projects_page.Endpoints.client

    def setUp(self):
        super().setUp()
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.clients = {name: self.client(*grants) for name, grants in {
            "owner": [("owner", None, None)],
            "viewer a, manager b": [("project", self.a, "viewer"), ("project", self.b, "manager")],
            "editor a": [("project", self.a, "editor")],
            "no grant": []}.items()}
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)

    def get(self, who, path="home", **params):
        return self.clients[who].get("/api/v1/" + path, params=params)

    def items(self, who, path, **params):
        return self.get(who, path, **params).json()["items"]

    def notice_at(self, project, title="t", at=AFTER, dismissed=None):
        return self.row("INSERT INTO notices(created_at, created_by, project_id, title, text, dismissed_at) "
                        "VALUES (?, 'test', ?, ?, 'body', ?)", at, project, title, dismissed)

    def decision(self, did, project, date="2027-01-01 10:00", **more):
        self.row("INSERT INTO decisions(id, ord, date, title, words, body, body_sha256, imported_at, updated_at, "
                 "updated_by, state, type, project_id, origin) VALUES (?, 0, ?, 't', 'w', 'b', 'h', ?, ?, 'test', "
                 "'active', 'owner', ?, 'db')", did, date, AFTER, AFTER, project)

    WHO = ("owner", "viewer a, manager b", "editor a")

    def test_the_endpoints_and_their_roles(self):
        self.assertEqual([(e.name, e.access, e.role) for e in home.ENDPOINTS],
                         [(n, "session", "viewer") for n in ("home", "home_questions", "home_notices", "past")])
        for path in ("home", "home/questions", "home/notices", "past"):
            self.assertEqual((self.get("nobody", path).status_code, self.get("no grant", path).status_code),
                             (401, 403), path)

    def unread(self, body):
        """The parts named as unreadable, without S5's (those tests build no usage sections)."""
        return [part for part in body["unread"] if part not in self.OWNER_PARTS]

    def test_an_empty_store(self):
        body = self.get("owner").json()
        self.assertEqual((body["paused"], body["problems"], self.unread(body)), (None, [], []))
        # no section was ever written: nothing is shown as a value, and each part is named (D-235)
        self.assertEqual(set(body["unread"]), self.OWNER_PARTS)
        for path in ("home/questions", "home/notices", "past"):
            self.assertEqual(self.get("owner", path).json(), {"items": [], "next_before": None}, path)

    def test_the_projects_are_the_readers(self):
        got = {who: [(p["name"], p["can_write"]) for p in self.get(who).json()["projects"]] for who in self.WHO}
        self.assertEqual(got["viewer a, manager b"], [("alpha", False), ("beta", True)])
        self.assertEqual(got["editor a"], [("alpha", True)])
        self.assertEqual([n for n, _ in got["owner"]], ["AFClaude", "alpha", "beta"])

    def test_questions_per_role_and_proposals_for_owners_only(self):
        a = self.question(self.a, options='["A) Red", "Blue"]')
        b = self.question(self.b)
        none = self.question(None)
        proposal = self.question(self.a, decision_id="D-001")
        self.row("INSERT INTO pictures(task_id, mime, bytes, sha256, caption, data, created_at, created_by) "
                 "VALUES (?, 'image/png', 1, 'h', 'A', ?, ?, 'test')", a, PNG, store.now_iso())
        got = {who: [q["id"] for q in self.items(who, "home/questions")] for who in self.WHO}
        self.assertEqual(got, {"owner": [proposal, none, b, a], "viewer a, manager b": [b, a], "editor a": [a]})
        first = self.items("editor a", "home/questions")[0]
        self.assertEqual((first["project"], first["proposal"], first["blocking"]), (self.a, False, False))
        self.assertEqual(first["options"], [{"key": "A", "text": "Red"}, {"key": "B", "text": "Blue"}])
        self.assertEqual([(p["label"], p["width"], p["height"]) for p in first["pictures"]], [("A", 2, 3)])
        top = self.items("owner", "home/questions")[0]
        self.assertEqual((top["proposal"], top["options"]), (True, []))

    def test_questions_page(self):
        ids = [self.question(self.a) for _ in range(3)]
        first = self.get("editor a", "home/questions", limit=2).json()
        rest = self.get("editor a", "home/questions", limit=2, before=first["next_before"]).json()
        self.assertEqual([q["id"] for q in first["items"] + rest["items"]], ids[::-1])
        self.assertEqual(rest["next_before"], None)

    def test_notices_per_role_since_the_first_sign_in(self):
        a, b, none = self.notice_at(self.a), self.notice_at(self.b), self.notice_at(None)
        self.notice_at(self.a, at=BEFORE)
        self.notice_at(self.a, dismissed=AFTER)
        got = {who: [n["id"] for n in self.items(who, "home/notices")] for who in self.WHO}
        self.assertEqual(got, {"owner": [none, b, a], "viewer a, manager b": [b, a], "editor a": [a]})

    def test_replies_under_a_notice_are_signed_for_other_readers(self):
        notice = self.notice_at(self.a)
        self.message(answered=AFTER, notice_id=notice)
        got = {who: [(m["mine"], m["by"]) for m in self.items(who, "home/notices")[0]["replies"]] for who in self.WHO}
        self.assertEqual(got["owner"], [(True, None), (False, None)])
        self.assertEqual(got["viewer a, manager b"], [(True, "The owner"), (False, None)])

    def test_past_per_role(self):
        gone = self.notice_at(self.a, "old news", dismissed=AFTER)
        self.notice_at(self.a, "before", at=BEFORE, dismissed=AFTER)
        self.notice_at(self.b, "beta news", dismissed=AFTER)
        self.task("q a", self.a, "done", "question", blocked_question="Long?", answer="Yes", answered_at=AFTER)
        self.task("q proposal", self.a, "done", "question", blocked_question="Change?", answer="No", answered_at=AFTER,
                  decision_id="D-001")
        self.message(answered=AFTER, dismissed_at=AFTER)
        self.decision("D-001", None)
        self.decision("D-002", self.b)
        seen = {who: {(i["text"], i["outcome"]) for i in self.items(who, "past")} for who in self.WHO}
        self.assertEqual(seen["editor a"], {("old news", "Put away"), ("q a", "Answered: Yes"), ("t", "Decided")})
        self.assertIn(("beta news", "Put away"), seen["viewer a, manager b"])
        self.assertNotIn(("q proposal", "Answered: No"), seen["viewer a, manager b"])
        self.assertIn(("q proposal", "Answered: No"), seen["owner"])
        # AFClaude's project's conversation is not theirs
        self.assertIn(("m", "Put away"), seen["owner"])
        self.assertNotIn(("m", "Put away"), seen["editor a"])
        item = next(i for i in self.items("owner", "past") if i["id"] == f"n{gone}")
        self.assertEqual((item["more"], item["project"]), ("body", self.a))

    def test_past_pages_without_losing_or_repeating_an_item_of_the_same_second(self):
        for n in range(7):
            self.decision(f"D-{n + 1:03d}", None, date="2027-01-01")
        seen, before = [], None
        while True:
            body = self.get("owner", "past", limit=3, **({} if before is None else {"before": before})).json()
            seen += [i["id"] for i in body["items"]]
            before = body["next_before"]
            if before is None:
                break
        self.assertEqual(seen, [f"D-{n:03d}" for n in range(7, 0, -1)])

    def test_a_page_stays_under_the_response_cap(self):
        for _ in range(100):
            self.row("INSERT INTO notices(created_at, created_by, project_id, title, text) VALUES (?, 'test', ?, 't', ?)",
                     AFTER, self.a, "x" * 4000)
        answer = self.get("owner", "home/notices", limit=200)
        self.assertEqual(answer.status_code, 200)
        self.assertLess(len(answer.content), routes.RESPONSE_MAX)
        self.assertIsNotNone(answer.json()["next_before"])

    def login_expired(self):
        self.row("INSERT INTO runner_state(component, path, payload, actor, via, updated_at) "
                 "VALUES (?, '[\"auth\"]', ?, 'test', 'test', ?)",
                 claude_auth.COMPONENT, '{"expired": true, "since": "2027-01-01T00:00:00Z"}', store.now_iso())

    def test_problems_per_role(self):
        self.login_expired()
        self.snapshot("login", {"text": "Paste this:\n```\nclaude auth login\n```"})
        got = {who: self.get(who).json()["problems"] for who in ("owner", "editor a", "viewer a, manager b")}
        self.assertIn("claude auth login", got["owner"][0]["text"])
        for who in ("editor a", "viewer a, manager b"):
            self.assertEqual([(p["kind"], p["text"]) for p in got[who]], [("login", None)], who)

    def test_instructions_that_cannot_be_read_are_said(self):
        self.login_expired()
        self.snapshot("login", error="boom")
        body = self.get("owner").json()
        self.assertEqual((body["problems"][0]["text"], self.unread(body)), (None, ["login"]))
        self.assertEqual(self.unread(self.get("editor a").json()), [])

    def test_a_stop_after_an_error_says_why_in_plain_words(self):
        self.row("INSERT INTO settings(key, value, updated_at, updated_by) VALUES ('automation_paused', 'true', ?, "
                 "'runner:x')", store.now_iso())
        self.assertEqual(self.unread(self.get("owner").json()), ["paused_reason"])
        self.snapshot("runner", {"automation": {"owner": ["Something broke."]}})
        paused = self.get("editor a").json()["paused"]
        self.assertEqual((paused["by_error"], paused["reason"]), (True, "Something broke."))

    def test_a_held_message_says_until_when(self):
        message = self.message(hold="busy", verdict="now")
        notice = self.notice_at(self.a)
        self.row("UPDATE inbox_messages SET notice_id=? WHERE id=?", notice, message)
        self.snapshot("holds", {"held": [{"id": message, "until": AFTER}]})
        replies = self.items("owner", "home/notices")[0]["replies"]
        self.assertEqual(replies[0]["held_until"], AFTER)

    # ---- usage, Holding until, the owner tiles, the plan and the last run (S5) ----------------

    OWNER_PARTS = {"usage", "next_run", "eta", "last_run", "fill", "threshold", "context", "split", "review"}

    def sections(self, kind="window", age=timedelta()):
        """Every section Home reads, as status_snapshot writes them."""
        start, end = store.iso_ms(self.now - timedelta(hours=2)), store.iso_ms(self.now + timedelta(hours=1))
        meter = {"percent": 42.0, "resets_at": AFTER}
        expected = {"at": AFTER, "kind": "window", "label": "l", "reason": "r", "predicted_end": 80.0}
        for name, payload in {
                "usage": {"age_minutes": 2.0, "session": meter, "weekly": dict(meter, percent=61),
                          "budget": {"mode": "night", "go": True, "reason": "r"}},
                "next_run": {"at": AFTER, "kind": kind, "label": "l", "reason": "r", "predicted_end": 70.0,
                             "expected": expected},
                "threshold": {"ratio": {"value": 0.1}, "full_session_cost": {"value": 10.0},
                              "threshold": {"active": 94.0, "dynamic_default": 94.0, "override": None}},
                "fill": {"fill": {"n": 1, "busy_full_min": 120.0, "last": {"start": start, "end": end,
                                  "session_start_pct": 3, "session_end_pct": 96.0}},
                         "fillup": {"planned": True, "at": AFTER}, "expected_start": expected},
                "context": {"live": {"context": 80000, "estimated": False, "threshold": 120000, "break_even": 90000,
                                     "cache_expires_at": AFTER, "reread_cost": 2.1, "reread_weekly": 0.2,
                                     "amber_cost": 1.9, "red_cost": 2.4, "fresh_cost": 0.7, "fresh_weekly": 0.11,
                                     "fresh_estimated": True, "amber_tokens": 95000, "fresh_clears": 4,
                                     "fresh_amber": 0.9, "fresh_red": 1.1}},
                "split": {"split": {"status": "ok", "method": "pacing", "afclaude_pct_week": 23.0,
                                    "owner_pct_week": 38.0, "as_of": None}},
                "review": {"at": AFTER, "which": "monthly", "label": None},
                "eta": {"status": "ok", "reason": None, "text": "t", "sessions_per_day": 1.0,
                        "gate_sessions_per_week": 7.0, "stages": []}}.items():
            self.snapshot(name, payload, age=age)

    def work(self):
        """A run of the last two hours: work done and stuck in alpha, beta and AFClaude; alpha's turn is next."""
        during = store.iso_ms(self.now - timedelta(hours=1))
        for project, name in ((self.a, "alpha"), (self.b, "beta"), (self.own, "own")):
            self.task(f"{name} next", project, seq=2, priority="high" if project == self.a else "low")
            self.task(f"{name} built", project, "done", seq=1, done_at=during, result_summary=f"{name} stands\nmore")
        self.task("alpha stuck", self.a, "blocked", seq=3, blocked_question="Which seeds?", updated_at=during)
        self.task("alpha old", self.a, "done", seq=4, done_at=BEFORE)

    def test_the_status_for_everyone_and_the_tiles_for_owners_only(self):
        self.heartbeat()
        self.sections()
        self.row("INSERT INTO host_checks(name, status, detail, fix, ran_at, since) VALUES "
                 "('disk', 'warn', 'Little room', '', ?, ?), ('e2e', 'skip', '', '', ?, ?), "
                 "('db', 'ok', '', '', ?, ?)", *[AFTER] * 6)
        for who in self.WHO:
            body = self.get(who).json()
            self.assertEqual((body["usage"]["session"]["percent"], body["usage"]["week"]["percent"],
                              body["holding"], body["unread"]), (42, 61, {"kind": "until", "at": AFTER}, []), who)
            self.assertIsNotNone(body["usage"]["read_at"])
            if who != "owner":
                self.assertIsNone(body["owner"], who)
                for hidden in ("break_even", "afclaude_points", "Little room", "week_end", "fresh_session"):
                    self.assertNotIn(hidden, self.get(who).text, who)
        owner = self.get("owner").json()["owner"]
        self.assertEqual((owner["fill"]["to_full_ms"], owner["fill"]["last_run"]["end_pct"], owner["fill"]["top_up_at"]),
                         (7_200_000, 96, AFTER))
        self.assertEqual((owner["forecast"], owner["expected_start"]), ({"week_end": 80, "threshold": 94}, AFTER))
        self.assertEqual((owner["context"]["threshold"], owner["cache"]["reread_amber"],
                          owner["cache"]["fresh_session"], owner["cache"]["fresh_estimated"]), (120000, 1.9, 0.7, True))
        self.assertEqual((owner["context"]["amber"], owner["cache"]["fresh_amber"], owner["cache"]["fresh_red"],
                          owner["cache"]["fresh_clears"], owner["no_chat"]), (95000, 0.9, 1.1, 4, False))
        self.snapshot("context", {"live": None})
        owner = self.get("owner").json()["owner"]
        self.assertEqual((owner["no_chat"], owner["context"], owner["cache"]), (True, None, None))
        self.assertEqual((owner["host"]["total"], [i["name"] for i in owner["host"]["issues"]],
                          owner["host"]["issues"][0]["fix"]), (2, ["disk"], None))
        self.assertEqual((owner["split"], owner["review"]["label"]),
                         ({"afclaude_points": 23, "own_points": 38}, "Monthly usage review"))

    def test_holding_until_says_what_the_runner_does(self):
        self.heartbeat()
        self.sections(kind="now")
        self.assertEqual(self.get("editor a").json()["holding"], {"kind": "now", "at": None})
        self.login_expired()
        self.assertEqual(self.get("editor a").json()["holding"], {"kind": "unknown", "at": None})
        self.row("INSERT INTO settings(key, value, updated_at, updated_by) VALUES ('automation_paused', 'true', ?, "
                 "'u')", store.now_iso())
        self.assertEqual(self.get("editor a").json()["holding"], {"kind": "paused", "at": None})

    def test_old_and_failed_sections_give_no_number_and_are_named(self):
        self.heartbeat()
        self.sections(age=timedelta(days=1))
        body = self.get("owner").json()
        self.assertEqual(set(body["unread"]), self.OWNER_PARTS)
        self.assertEqual((body["usage"], body["holding"]["kind"], body["last_run"]),
                         ({"session": None, "week": None, "read_at": None}, "unknown", None))
        self.assertEqual([k for k, v in body["owner"].items() if v not in (None, False)], [])
        self.sections()
        self.snapshot("usage", error="boom")
        self.snapshot("split", {"split": "nonsense"})
        body = self.get("owner").json()
        self.assertEqual((sorted(body["unread"]), body["usage"]["session"], body["owner"]["split"]),
                         (["split", "usage"], None, None))
        # anyone else hears of what they would have seen, nothing of the owner's parts
        self.assertEqual(self.get("editor a").json()["unread"], ["usage"])

    def test_the_plan_lineup_and_last_run_name_the_readers_projects_only(self):
        self.heartbeat()
        self.sections()
        self.work()
        got = {who: self.get(who).json() for who in self.WHO}
        self.assertEqual([got[w]["plan"]["project"] for w in self.WHO], [self.a] * 3)
        self.assertIn("alpha next", [s["name"] for s in got["editor a"]["plan"]["steps"]])
        self.assertEqual({p["project"] for p in got["editor a"]["lineup"]}, {self.a})
        self.assertEqual({p["project"] for p in got["viewer a, manager b"]["lineup"]}, {self.a, self.b})
        self.assertEqual({p["project"] for p in got["owner"]["lineup"]}, {self.a, self.b, self.own})
        alpha = {"project": self.a, "done": ["alpha stands"], "stuck": "Which seeds?"}
        self.assertEqual(got["editor a"]["last_run"]["projects"], [alpha])
        self.assertEqual([p["project"] for p in got["viewer a, manager b"]["last_run"]["projects"]], [self.a, self.b])
        self.assertEqual([p["project"] for p in got["owner"]["last_run"]["projects"]], [self.own, self.a, self.b])
        for hidden in ("beta", "own"):
            self.assertNotIn(f"{hidden} ", self.get("editor a").text)

    def test_a_plan_the_reader_may_not_see_leaves_no_trace(self):
        self.task("beta secret", self.b)
        body = self.get("editor a").json()
        self.assertEqual((body["plan"], body["lineup"]), (None, []))

    def test_the_status_of_an_empty_store(self):
        body = self.get("owner").json()
        self.assertEqual((body["plan"], body["lineup"], body["last_run"], body["owner"]["host"]), (None, [], None, None))

    def test_a_large_plan_stays_under_the_response_cap(self):
        self.sections()
        for n in range(300):
            self.task(f"Dashboard {n // 10}{'abcdefghij'[n % 10]}: " + "x" * 200, self.a, seq=n)
        answer = self.get("owner")
        self.assertEqual(answer.status_code, 200)
        self.assertLess(len(answer.content), routes.RESPONSE_MAX)

    def test_a_failed_read_is_503(self):
        for n, path in enumerate(("home", "home/questions", "home/notices", "past")):
            with mock.patch.object(home.read_views, "projects", side_effect=sqlite3.OperationalError("disk I/O error")), \
                    mock.patch.object(home.read_views, "sees", side_effect=sqlite3.OperationalError("disk I/O error")):
                self.question(self.a)
                self.notice_at(self.a)
                self.decision(f"D-{n:03d}", self.a)
                answer = self.get("owner", path)
                self.assertEqual((answer.status_code, answer.json()["error"]["code"]), (503, "unavailable"), path)


@unittest.skipIf(bool(SKIP), SKIP)
class Pictures(unittest.TestCase):
    def test_the_size_from_the_header(self):
        self.assertEqual(pictures.dimensions(PNG), (2, 3))
        jpeg = b"\xff\xd8\xff\xc0\x00\x0b\x08\x00\x05\x00\x07\x01\x01\x11\x00\xff\xd9"
        self.assertEqual(pictures.dimensions(jpeg), (7, 5))
        turned = b"\xff\xd8" + pictures._orientation_segment(6) + jpeg[2:]
        self.assertEqual(pictures.dimensions(turned), (5, 7))
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00\x03\x00\x00\x01\x00\x00"
        self.assertEqual(pictures.dimensions(webp), (4, 2))
        self.assertIsNone(pictures.dimensions(b"nothing"))


if __name__ == "__main__":
    unittest.main()
