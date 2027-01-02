"""Answers, messages, notices and conversations (dashboard/pages/talk.py, docs/phase7_plan.md §3.4) per role, and
what the reads then show: the states, the names, a conversation put away for oneself. Names and texts are made up."""
from __future__ import annotations

import json
import sqlite3
import unittest
import uuid
from datetime import timedelta
from unittest import mock

import testenv
from test_dashboard import PUBLIC, SKIP
import test_dashboard_page_projects as projects_page
from test_dashboard_page_pictures import PNG
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist
from test_dashboard_writes import NOT_PLAIN

if not SKIP:
    from starlette.testclient import TestClient

    import actions
    import inbox
    import owner_words
    import runner
    import store
    from dashboard import sessions
    from dashboard.app import create_app

WRITER = "viewer a, manager b"


@unittest.skipIf(bool(SKIP), SKIP)
class Talk(Data):
    client = projects_page.Endpoints.client

    def setUp(self):
        super().setUp()
        testenv.no_decision_gate(self)
        for number, project in enumerate((self.own, self.a, self.b)):
            self.row("UPDATE projects SET manager_session=? WHERE id=?",
                     f"00000000-0000-4000-8000-00000000000{number}", project)
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.clients, self.users = {}, {}
        for name, grants in {"owner": [("owner", None, None)], "editor a": [("project", self.a, "editor")],
                             WRITER: [("project", self.a, "viewer"), ("project", self.b, "manager")],
                             "no role": []}.items():
            self.clients[name] = self.client(*grants)
            self.users[name] = self.conn.execute("SELECT MAX(id) FROM users").fetchone()[0]
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        patch = mock.patch.object(runner, "wake")
        self.wake = patch.start()
        self.addCleanup(patch.stop)

    def press(self, who, path, body, key=None):
        client = self.clients[who]
        headers = {"Origin": PUBLIC, "Content-Type": "application/json", "Idempotency-Key": key or str(uuid.uuid4())}
        cookie = client.cookies.get(sessions.COOKIE)
        if cookie:
            headers["X-CSRF-Token"] = sessions.csrf_token(cookie)
        return client.post("/api/v1/" + path, content=json.dumps(body), headers=headers)

    def sent(self, who, path, body, **more):
        response = self.press(who, path, body, **more)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["id"]

    def refused(self, response, status, words=None):
        self.assertEqual(response.status_code, status, response.text)
        message = response.json()["error"]["message"]
        self.assertIsNone(NOT_PLAIN.search(message), message)
        if words is not None:
            self.assertIn(words, message)

    def read(self, who, path):
        response = self.clients[who].get("/api/v1/" + path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def threads(self, who, project=None):
        return self.read(who, f"projects/{project or self.a}/threads")["threads"]

    def count(self, table="inbox_messages"):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def stored(self, number):
        return store.get_inbox(self.conn, number)

    def reply(self, number, text="Done.", **more):
        actions.perform(self.conn, "inbox.reply", {"message_id": number, "answer": text, **more}, actor="cli",
                        via="cli")

    def write(self, who="owner", text="How wide is it?"):
        return self.sent(who, f"projects/{self.a}/messages", {"text": text})

    def ask(self, project=None, options=("A) Red", "B) Blue")):
        return self.question(project or self.a, options=json.dumps(list(options)))

    # ---- who may -------------------------------------------------------------------------------

    def test_every_press_by_someone_who_only_reads_is_403_and_writes_nothing(self):
        question, message = self.ask(), self.write()
        self.reply(message, needs_input=True, options=["Yes, sow it"])
        notice = self.notice(self.a)
        before = (self.count(), self.count("inbox_put_away"), self.wake.call_count)
        presses = [(f"questions/{question}/answer", {"text": "x", "option": None}),
                   (f"questions/{question}/decide", {"accept": False, "version": 1}),
                   (f"projects/{self.a}/messages", {"text": "x"}), (f"messages/{message}/replies", {"text": "x"}),
                   (f"notices/{notice}/replies", {"text": "x"}),
                   (f"messages/{message}/retry", {})]
        for path, body in presses:
            with self.subTest(path):
                self.refused(self.press(WRITER, path, body), 403)
                self.assertIn(self.press("no role", path, body).status_code, (403, 404))
                self.assertIn(self.press("nobody", path, body).status_code, (401, 403))
        self.assertEqual((self.count(), self.count("inbox_put_away"), self.wake.call_count), before)
        self.assertEqual(store.get_task(self.conn, question)["status"], "blocked")

    def test_a_manager_of_one_project_writes_there_and_an_editor_nowhere_else(self):
        self.sent(WRITER, f"projects/{self.b}/messages", {"text": "x"})
        self.refused(self.press("editor a", f"projects/{self.b}/messages", {"text": "x"}), 404)
        self.refused(self.press("editor a", f"questions/{self.ask(self.b)}/answer", {"text": "x", "option": None}),
                     404)
        self.refused(self.press("owner", "projects/999999/messages", {"text": "x"}), 404)

    def test_a_project_without_a_chat_keeps_the_message_for_its_first_start(self):
        self.row("UPDATE projects SET manager_session=NULL WHERE id=?", self.a)
        number = self.sent("editor a", f"projects/{self.a}/messages", {"text": "x"})
        self.assertEqual(self.stored(number)["status"], "noted")
        self.assertTrue(self.threads("editor a")[0]["messages"][0]["noted"])
        self.assertEqual(self.threads("owner", self.b), [])
        self.assertEqual(self.threads(WRITER)[0]["id"], number)          # a's viewer reads it
        self.assertIn(self.clients["no role"].get(f"/api/v1/projects/{self.a}/threads").status_code, (403, 404))
        self.sent("owner", f"questions/{self.ask()}/answer", {"text": "x", "option": None})

    def test_the_hourly_cap_is_each_persons_and_refuses_in_words(self):
        question, message, notice = self.ask(), self.write(), self.notice(self.a)
        self.reply(message)
        key = str(uuid.uuid4())
        with mock.patch.object(inbox, "RATE_MAX", 1):
            number = self.sent("editor a", f"projects/{self.a}/messages", {"text": "x"}, key=key)
            self.assertEqual(self.sent("editor a", f"projects/{self.a}/messages", {"text": "x"}, key=key), number)
            before = self.count()
            for path, body in ((f"projects/{self.a}/messages", {"text": "y"}),
                               (f"messages/{message}/replies", {"text": "y"}),
                               (f"notices/{notice}/replies", {"text": "y"}),
                               (f"questions/{question}/answer", {"text": "y", "option": None})):
                with self.subTest(path):
                    response = self.press("editor a", path, body)
                    self.refused(response, 429, "Nothing was sent")
                    self.assertEqual(response.json()["error"]["code"], "rate_limited")
            self.assertEqual(self.count(), before)
            self.assertEqual(store.get_task(self.conn, question)["status"], "blocked")
            self.sent(WRITER, f"projects/{self.b}/messages", {"text": "y"})     # another's hour is their own

    def test_a_viewer_puts_a_conversation_away_for_themselves(self):
        message = self.write()
        self.reply(message)
        self.assertIn(self.press("no role", f"messages/{message}/dismiss", {"seen_at": self.later()}).status_code,
                      (403, 404))
        self.sent(WRITER, f"messages/{message}/dismiss", {"seen_at": self.later()})
        self.assertEqual((self.threads(WRITER), len(self.threads("owner"))), ([], 1))
        self.assertEqual(self.count("inbox_put_away"), 1)

    def test_a_chat_of_several_projects_is_read_only_by_who_sees_all_of_them(self):
        self.row("UPDATE projects SET manager_session=(SELECT manager_session FROM projects WHERE id=?) WHERE id=?",
                 self.a, self.b)
        message = self.write()
        self.reply(message)
        picture = store.add_pictures(self.conn, [{"mime": "image/png", "data": PNG, "sha256": "0" * 64,
                                                  "caption": None}], "test", inbox_id=message)[0]["id"]
        self.conn.commit()
        self.assertEqual(self.threads("editor a"), [])
        self.assertEqual(self.clients["editor a"].get(f"/api/v1/pictures/{picture}").status_code, 404)
        self.assertEqual(self.clients[WRITER].get(f"/api/v1/pictures/{picture}").status_code, 200)
        self.refused(self.press("editor a", f"messages/{message}/dismiss", {"seen_at": self.later()}), 404)
        self.assertEqual([t["id"] for t in self.threads(WRITER)], [message])    # both projects: viewer a, manager b
        self.refused(self.press(WRITER, f"messages/{message}/replies", {"text": "x"}), 403)

    def test_a_broken_database_is_503(self):
        question, message = self.ask(), self.write()
        self.reply(message)
        with mock.patch.object(actions, "perform", side_effect=sqlite3.OperationalError("database is locked")):
            for path, body in ((f"questions/{question}/answer", {"text": "x", "option": None}),
                               (f"projects/{self.a}/messages", {"text": "x"}),
                               (f"messages/{message}/replies", {"text": "x"}),
                               (f"messages/{message}/dismiss", {"seen_at": self.later()})):
                with self.subTest(path):
                    self.refused(self.press("owner", path, body), 503)

    # ---- questions and proposals ---------------------------------------------------------------

    def test_typed_words_are_the_persons_and_a_clicked_option_is_not(self):
        typed, clicked = self.ask(), self.ask()
        self.sent("editor a", f"questions/{typed}/answer", {"text": "Green", "option": None})
        self.sent("owner", f"questions/{clicked}/answer", {"text": None, "option": 1})
        rows = self.conn.execute("SELECT question_id, text, origin, created_by FROM inbox_messages ORDER BY id")
        self.assertEqual([tuple(r) for r in rows], [
            (typed, "Green", "typed", f"user:{self.users['editor a']}"),
            (clicked, "B) Blue", "option", f"user:{self.users['owner']}")])
        self.assertEqual(self.wake.call_count, 2)
        self.assertEqual(self.read("owner", "home/questions")["items"], [])

    def test_a_double_press_and_a_retry_answer_once(self):
        question, key = self.ask(), str(uuid.uuid4())
        body = {"text": "Green", "option": None}
        for again in (key, key, None):              # the same press, and a second one with the same words
            self.sent("owner", f"questions/{question}/answer", body, key=again)
        self.assertEqual(self.count(), 1)
        self.refused(self.press("owner", f"questions/{question}/answer", {"text": "Red", "option": None}), 409,
                     "already answered")
        self.refused(self.press("owner", "questions/999999/answer", body), 404)
        self.refused(self.press("owner", f"questions/{self.ask()}/answer", {"text": None, "option": None}), 422)
        self.refused(self.press("owner", f"questions/{self.ask()}/answer", {"text": "x", "option": 1}), 422)

    def test_an_answered_question_shows_with_the_answer_and_the_reply(self):
        question = self.ask()
        self.sent("owner", f"questions/{question}/answer", {"text": "Green", "option": None})
        message = self.conn.execute("SELECT id FROM inbox_messages").fetchone()[0]
        self.reply(message, "Green it is.")
        shown = self.threads("owner")[0]
        self.assertEqual([(m["mine"], m["text"]) for m in shown["messages"]],
                         [(False, "Which?"), (True, "Green"), (False, "Green it is.")])
        self.assertEqual(shown["seen"], 1)

    def proposal(self, project="none"):
        def add(**params):
            return actions.perform(self.conn, "decision.add", {"project": project, "topics": ["lists"], **params},
                                   actor="cli", via="cli")

        words = "keep the titles short, always"
        old = add(title="Short titles", author="owner", words=words, summary="Titles stay short.")["id"]
        new = add(title="Reworded", author="task-manager", summary="A rewording.", supersedes=[old])
        return new["id"], store.open_decision_question(self.conn, new["id"])["id"]

    def test_a_changed_decision_of_a_project_is_for_who_writes_there(self):
        name = store.get_project(self.conn, self.b)["name"]
        _, question = self.proposal(name)
        path, body = f"questions/{question}/decide", {"accept": False, "version": 1}
        shown = self.read(WRITER, "home/questions")["items"]
        self.assertEqual([(q["project"], q["proposal"]) for q in shown], [(self.b, True)])
        self.refused(self.press("editor a", path, body), 404)
        body["version"] = shown[0]["version"]
        self.sent(WRITER, path, body)                       # manager there, viewer elsewhere (D-735)

    def test_a_manager_may_say_yes_in_their_project(self):
        did, question = self.proposal(store.get_project(self.conn, self.b)["name"])
        version = store.get_decision_entry(self.conn, did)["version"]
        self.sent(WRITER, f"questions/{question}/decide", {"accept": True, "version": version})
        self.assertEqual(store.get_decision_entry(self.conn, did)["state"], "active")

    def test_a_changed_decision_of_all_projects_is_the_owners(self):
        _, question = self.proposal()
        self.assertEqual(self.read(WRITER, "home/questions")["items"], [])
        self.refused(self.press(WRITER, f"questions/{question}/decide", {"accept": False, "version": 1}), 404)

    def test_a_proposal_takes_an_owner_the_version_shown_and_a_fresh_sign_in_for_yes(self):
        did, question = self.proposal()
        shown = self.read("owner", "home/questions")["items"][0]
        version = shown["version"]
        self.assertEqual((shown["proposal"], version), (True, store.get_decision_entry(self.conn, did)["version"]))
        path = f"questions/{question}/decide"
        self.refused(self.press("editor a", path, {"accept": True, "version": version}), 404)
        self.refused(self.press("owner", path, {"accept": True, "version": version - 1}), 409, "changed")
        self.row("UPDATE auth_sessions SET authenticated_at=?",
                 store.iso_ms(self.now - timedelta(days=30)))
        stale = self.press("owner", path, {"accept": True, "version": version})
        self.assertEqual((stale.status_code, stale.json()["error"]["code"]), (403, "step_up_required"))
        self.assertEqual(store.get_decision_entry(self.conn, did)["state"], "proposed")
        self.sent("owner", path, {"accept": False, "version": version})          # keeping needs no new sign-in
        self.assertIsNone(store.get_decision_entry(self.conn, did))
        self.refused(self.press("owner", path, {"accept": False, "version": version}), 409)

    def test_yes_with_a_fresh_sign_in_confirms(self):
        did, question = self.proposal()
        version = store.get_decision_entry(self.conn, did)["version"]
        self.sent("owner", f"questions/{question}/decide", {"accept": True, "version": version})
        self.assertEqual(store.get_decision_entry(self.conn, did)["state"], "active")

    # ---- messages ------------------------------------------------------------------------------

    def test_a_message_shows_as_it_goes_and_a_retry_sends_it_once(self):
        key = str(uuid.uuid4())
        number = self.sent("editor a", f"projects/{self.a}/messages", {"text": "Dig it"}, key=key)
        self.assertEqual(self.sent("editor a", f"projects/{self.a}/messages", {"text": "Dig it"}, key=key), number)
        self.assertEqual((self.count(), self.wake.call_count), (1, 1))
        shown = self.threads("editor a")[0]["messages"][0]
        self.assertEqual((shown["text"], shown["sorting"], shown["by"], shown["mine"]), ("Dig it", True, None, True))
        self.assertEqual(self.threads("owner")[0]["messages"][0]["by"], "u")      # another's carries their name
        self.row("UPDATE inbox_messages SET verdict='note', status='noted'")
        self.assertTrue(self.threads("editor a")[0]["messages"][0]["noted"])
        self.row("UPDATE inbox_messages SET status='included'")                   # D-248: gone once it went along
        self.assertEqual(self.threads("editor a"), [])

    def test_a_writer_is_named_as_the_task_manager_gets_them(self):
        self.row("UPDATE users SET label=? WHERE id=?", 'Ann "A"\n[x]', self.users["editor a"])
        number = self.sent("editor a", f"projects/{self.a}/messages", {"text": "x"})
        name = owner_words.message_writer(self.conn, self.stored(number)).name
        self.assertEqual(self.threads("owner")[0]["messages"][0]["by"], name)
        self.sent("owner", f"messages/{number}/replies", {"text": "y"})
        self.assertEqual([m["by"] for m in self.threads("editor a")[0]["messages"]], [None, "The owner"])

    def test_too_long_or_empty_is_refused(self):
        for text in ("", "x" * (store.INBOX_TEXT_MAX + 1)):
            self.refused(self.press("owner", f"projects/{self.a}/messages", {"text": text}), 422)
        self.assertEqual(self.count(), 0)

    def test_a_suggested_answer_is_a_click_and_refused_once_a_newer_reply_came(self):
        message = self.write()
        self.reply(message, "Shall I?", needs_input=True, options=["Yes, sow it"])
        self.assertEqual(self.threads("owner")[0]["messages"][-1]["suggestions"], ["Yes, sow it"])
        path, body = f"messages/{message}/replies", {"text": "Yes, sow it", "option": True, "seen": 1}
        self.reply(message, "Or the other bed?", needs_input=True, options=["Yes, sow it"])
        self.refused(self.press("owner", path, body), 409, "newer reply")
        number = self.sent("owner", path, {**body, "seen": 2})
        self.assertEqual(self.stored(number)["origin"], "option")
        typed = self.sent("owner", path, {"text": "Yes, sow it"})
        self.assertEqual(self.stored(typed)["origin"], "typed")

    def test_retry_sends_a_failed_message_again_once(self):
        message = self.write()
        actions.perform(self.conn, "inbox.fail", {"message_id": message, "error": "boom"}, actor="runner", via="cli")
        self.assertTrue(self.threads("owner")[0]["messages"][0]["failed"])
        self.refused(self.press("owner", f"messages/{message}/replies", {"text": "x"}), 409, "Try again")
        key = str(uuid.uuid4())
        for _ in range(2):
            self.sent("editor a", f"messages/{message}/retry", {}, key=key)
        self.assertEqual(self.stored(message)["status"], "pending")
        self.refused(self.press("owner", "messages/999999/retry", {}), 404)

    # ---- conversations put away -----------------------------------------------------------------

    def test_put_away_for_oneself_and_brought_back_by_a_reply_of_someone_else(self):
        message = self.write()
        self.refused(self.press("owner", f"messages/{message}/dismiss", {"seen_at": self.later()}), 409)
        self.reply(message)
        seen = self.threads("editor a")[0]["messages"][-1]["at"]
        key = str(uuid.uuid4())
        for _ in range(2):
            self.sent("editor a", f"messages/{message}/dismiss", {"seen_at": seen}, key=key)
        self.assertEqual(self.threads("editor a"), [])
        rows = self.conn.execute("SELECT actor FROM audit_log WHERE action='inbox.put_away'").fetchall()
        self.assertEqual([r[0] for r in rows], [f"user:{self.users['editor a']}"])           # one for one press
        self.assertEqual(len(self.threads("owner")), 1)
        self.assertIsNone(self.stored(message)["dismissed_at"])
        past = [p["id"] for p in self.read("editor a", "past")["items"]]
        self.assertIn(f"t{message}", past)
        self.assertNotIn(f"t{message}", [p["id"] for p in self.read("owner", "past")["items"]])
        self.sent("owner", f"messages/{message}/replies", {"text": "And the shed?"})
        self.row("UPDATE inbox_messages SET created_at=? WHERE parent_id IS NOT NULL", self.later())    # a second on
        self.assertEqual(len(self.threads("editor a")), 1)
        self.assertNotIn(f"t{message}", [p["id"] for p in self.read("editor a", "past")["items"]])

    def test_ones_own_reply_brings_nothing_back_and_the_count_leaves_it_out(self):
        message = self.write()
        self.reply(message, "Which one?", needs_input=True)
        waiting = self.read("owner", "topbar")["for_you"]
        self.sent("owner", f"messages/{message}/dismiss", {"seen_at": self.later()})
        self.assertEqual(self.read("owner", "topbar")["for_you"], waiting - 1)
        self.assertEqual(self.read("editor a", "topbar")["for_you"], 1)

    # ---- notices -------------------------------------------------------------------------------

    def test_replying_to_a_notice_and_pressing_its_suggestion(self):
        notice = self.notice(self.a)
        self.refused(self.press("owner", f"notices/{notice}/replies", {"text": "Yes", "option": True, "seen": 0}),
                     409)
        first = self.sent("editor a", f"notices/{notice}/replies", {"text": "Do it"})
        self.reply(first, "Sure?", needs_input=True, options=["Yes, dig the bed"])
        shown = self.read("owner", "home/notices")["items"][0]
        self.assertEqual((shown["thread"], shown["seen"]), (first, 1))
        number = self.sent("owner", f"notices/{notice}/replies", {"text": "Yes, dig the bed", "option": True, "seen": 1})
        self.assertEqual((self.stored(number)["origin"], self.stored(number)["parent_id"]), ("option", first))
        self.row("UPDATE notices SET dismissed_at=? WHERE id=?", store.now_iso(), notice)
        self.refused(self.press("owner", f"notices/{notice}/replies", {"text": "x"}), 409, "taken down")
        self.refused(self.press("owner", "notices/999999/replies", {"text": "x"}), 404)

    def test_a_notice_of_no_project_is_the_owners(self):
        notice = self.notice(None)
        self.refused(self.press("editor a", f"notices/{notice}/replies", {"text": "x"}), 404)
        self.sent("owner", f"notices/{notice}/replies", {"text": "x"})


if __name__ == "__main__":
    unittest.main()
