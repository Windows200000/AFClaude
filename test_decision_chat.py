"""Decisions by chat and Undo (phase 7 X3, D-545, D-578, D-735): the message about a decision and what the
task-manager reads of it, the change it asks for (decision.edit --from), decision.undo, the three POSTs of the
Decisions page per role, and a message without a decision reaching the task-manager as before. Made-up texts."""
import json
import sqlite3
import unittest
import uuid
from unittest import mock

from test_dashboard import PUBLIC, SKIP
from test_dashboard_read_views import Data
from test_dashboard_sessions import KEY, _dist

import actions
import decision_near
import inbox
import store

if not SKIP:
    from starlette.testclient import TestClient

    import runner
    from dashboard import read_views, sessions, writes
    from dashboard.app import create_app
    from dashboard.routes import Visibility

SID = {"own": "11111111-1111-4111-8111-111111111111", "a": "22222222-2222-4222-8222-222222222222",
       "b": "33333333-3333-4333-8333-333333333333"}
NEW = "Use metric units on every page."


@unittest.skipIf(bool(SKIP), SKIP)
class Chat(Data):
    def setUp(self):
        super().setUp()
        for key, project in (("own", self.own), ("a", self.a), ("b", self.b)):
            self.conn.execute("UPDATE projects SET manager_session=? WHERE id=?", (SID[key], project))
        self.conn.commit()
        self.app = create_app(PUBLIC, _dist(self), sessions.SessionStore(self.db, pre_key=KEY), db_path=self.db)
        self.clients, self.users = {}, {}
        for name, grants in {"owner": [("owner", None, None)],
                             "editor a": [("project", self.a, "editor")],
                             "viewer a, manager b": [("project", self.a, "viewer"), ("project", self.b, "manager")],
                             "no role": []}.items():
            self.users[name], self.clients[name] = self.client(name, grants)
        patch = mock.patch.object(runner, "wake")
        self.wake = patch.start()
        self.addCleanup(patch.stop)
        near = mock.patch.object(decision_near, "nearest", return_value=[])     # judging has its own test below
        self.near = near.start()
        self.addCleanup(near.stop)
        self.entry = self.add("Units", self.a)
        self.everywhere = self.add("Language", None)

    def client(self, name, grants):
        uid = store.add_user(self.conn, "person", name.title(), "test")["id"]
        for scope, project, level in grants:
            store.add_grant(self.conn, uid, scope, project, level, "manual", "test")
        raw = sessions.new_id()
        store.add_auth_session(self.conn, sessions.id_sha256(raw), uid, sessions.csrf_sha256(raw),
                               factors=["password", "totp"], user_agent=None, authenticated_at=store.now_iso())
        self.conn.commit()
        client = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        client.cookies.set(sessions.COOKIE, raw)
        return uid, client

    def add(self, title, project):
        did = store.next_decision_id(self.conn)
        words = f"Old words about {title.lower()} here."
        store.add_decision_entry(self.conn, {
            "id": did, "title": title, "project_id": project, "state": "active", "author": "owner",
            "type": "owner", "date": "2027-01-01 10:00", "words": words, "source": "first message", "status": "active", "keywords": ["old"],
            "topics": ["ui"], "body": f"### {did} {title}\n- **Owner's words:** \"{words}\""}, "test")
        self.conn.commit()
        return did

    def press(self, who, path, body, key=None):
        client = self.clients[who]
        headers = {"Origin": PUBLIC, "Content-Type": "application/json", "Idempotency-Key": key or str(uuid.uuid4())}
        cookie = client.cookies.get(sessions.COOKIE)
        if cookie:
            headers["X-CSRF-Token"] = sessions.csrf_token(cookie)
        return client.post("/api/v1/" + path, content=json.dumps(body), headers=headers)

    def say(self, who, did, text=NEW):
        r = self.press(who, f"decisions/{did}/messages", {"text": text})
        self.assertEqual(r.status_code, 200, r.text)
        return store.inbox_row(self.conn, r.json()["id"])

    def edit(self, did, ref, sid=SID["a"], **params):
        return actions.perform(self.conn, "decision.edit",
                               {"decision": did, "ref": f"inbox:{ref}", "session": sid, **params},
                               actor=f"task-manager:{sid}", via="cli", autonomous=True)

    def view(self, did):
        return actions._decision_view(store.get_decision_entry(self.conn, did))

    def read(self, who, did):
        r = self.clients[who].get(f"/api/v1/decisions/{did}")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def undo(self, who, did, version=None, key=None):
        version = version or self.view(did)["version"]
        return self.press(who, f"decisions/{did}/undo", {"version": version}, key)

    # ---- the message --------------------------------------------------------------------------

    def test_a_message_goes_to_the_projects_task_manager_and_names_the_decision(self):
        m = self.say("editor a", self.entry, "delete this")
        self.assertEqual((m["session_id"], m["decision_id"], m["created_by"]),
                         (SID["a"], self.entry, f"user:{self.users['editor a']}"))
        about = inbox.question_about(self.conn, m)
        self.assertIn(f'about decision {self.entry} "Units"', about)
        self.assertIn(f"means {self.entry} and no other entry", about)
        self.assertIn(f"decision edit {self.entry} --from inbox:{m['id']}", about)
        self.assertIn('the editor "Editor A"', about)
        message = inbox.now_message(m, None, about, inbox.writer_of(self.conn, m))
        self.assertIn('"delete this"', message)
        again = self.say("editor a", self.entry, "and now?")
        self.assertEqual((again["parent_id"], again["decision_id"]), (m["id"], self.entry))
        self.wake.assert_called()

    def test_a_follow_up_stays_about_the_decision_and_needs_the_same_right(self):
        m = self.say("owner", self.entry)
        f = actions.perform(self.conn, "inbox.post", {"text": "yes", "parent": m["id"]}, actor="owner", via="cli")
        self.assertEqual(f["decision_id"], self.entry)
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "inbox.post", {"text": "yes", "parent": m["id"]},
                            actor=f"user:{self.users['viewer a, manager b']}", via="dashboard")

    def test_a_new_decision_for_a_project_and_for_all(self):
        r = self.press("editor a", "decisions/messages", {"project": self.a, "text": NEW})
        self.assertEqual(r.status_code, 200, r.text)
        m = store.inbox_row(self.conn, r.json()["id"])
        self.assertEqual((m["session_id"], m["decision_id"]), (SID["a"], f"new:{self.a}"))
        self.assertIn('--project "alpha"', inbox.question_about(self.conn, m))
        r = self.press("owner", "decisions/messages", {"project": None, "text": NEW})
        m = store.inbox_row(self.conn, r.json()["id"])
        self.assertEqual((m["session_id"], m["decision_id"]), (SID["own"], "new:all"))
        self.assertIn("--project none", inbox.question_about(self.conn, m))

    def test_who_may_say_something(self):
        for who, did, status in (("editor a", self.everywhere, 403), ("viewer a, manager b", self.entry, 403),
                                 ("no role", self.entry, 403), ("editor a", "D-999", 404),
                                 ("viewer a, manager b", self.everywhere, 403), ("owner", self.everywhere, 200)):
            r = self.press(who, f"decisions/{did}/messages", {"text": NEW})
            self.assertEqual(r.status_code, status, (who, did, r.text))
        for who, project, status in (("editor a", None, 403), ("editor a", self.b, 404),
                                     ("viewer a, manager b", self.a, 403), ("viewer a, manager b", self.b, 200),
                                     ("owner", 999999, 404)):
            r = self.press(who, "decisions/messages", {"project": project, "text": NEW})
            self.assertEqual(r.status_code, status, (who, project, r.text))
        self.clients["nobody"] = TestClient(self.app, base_url=PUBLIC, raise_server_exceptions=False)
        self.assertIn(self.press("nobody", f"decisions/{self.entry}/messages", {"text": NEW}).status_code,
                      (401, 403))

    def test_errors_and_a_retry(self):
        path = f"decisions/{self.entry}/messages"
        self.assertEqual(self.press("owner", path, {"text": "  "}).status_code, 422)
        self.assertEqual(self.press("owner", path, {"text": "x" * 4001}).status_code, 422)
        with mock.patch.object(inbox, "rate_ok", return_value=False):
            self.assertEqual(self.press("owner", path, {"text": NEW}).status_code, 429)
        with mock.patch.object(actions, "perform", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(self.press("owner", path, {"text": NEW}).status_code, 503)
        key = str(uuid.uuid4())
        first, second = self.press("owner", path, {"text": NEW}, key), self.press("owner", path, {"text": NEW}, key)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(len(store.decision_messages(self.conn, self.entry)), 1)

    def test_a_message_without_a_decision_reads_as_before(self):
        m = actions.perform(self.conn, "inbox.post", {"text": "delete this", "project": "alpha"}, actor="owner",
                            via="dashboard")
        m = store.inbox_row(self.conn, m["id"])
        self.assertIsNone(inbox.question_about(self.conn, m))
        at = inbox.berlin(m["created_at"])
        self.assertEqual(inbox.now_message(m, None, None, inbox.writer_of(self.conn, m)), " ".join(
            inbox.prompt("inbox_now").format(id=m["id"], at=at, text="delete this", notes="", writer="The owner",
                                             reader="the owner").split()))
        audit = self.conn.execute("SELECT after FROM audit_log WHERE action='inbox.post'").fetchone()[0]
        self.assertNotIn("decision_id", audit)

    def test_the_conversation_shows_under_the_entry_and_only_to_who_sees_the_chat(self):
        m = self.say("editor a", self.entry)
        actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "Done."}, actor="owner",
                        via="cli")
        talk = self.read("viewer a, manager b", self.entry)["talk"]
        self.assertEqual([(x["mine"], x["text"]) for x in talk], [(True, NEW), (False, "Done.")])
        self.assertEqual(talk[0]["by"], "Editor A")
        self.say("owner", self.everywhere)
        self.assertEqual(self.read("editor a", self.everywhere)["talk"], [])     # AFClaude's own chat
        self.assertEqual(len(self.read("owner", self.everywhere)["talk"]), 1)

    def test_the_message_cap_is_per_person_and_a_retry_is_not_counted(self):
        path = f"decisions/{self.entry}/messages"
        key = str(uuid.uuid4())
        with mock.patch.object(inbox, "RATE_MAX", 1):
            first = self.press("owner", path, {"text": NEW}, key)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(self.press("owner", path, {"text": NEW}, key).json(), first.json())
            for where, body in ((path, {"text": NEW}), ("decisions/messages", {"project": self.a, "text": NEW})):
                r = self.press("owner", where, body)
                self.assertEqual((r.status_code, r.json()["error"]["message"]), (429, writes.TOO_MANY))
            self.assertEqual(self.press("editor a", path, {"text": NEW}).status_code, 200)    # their own count
        self.assertEqual(len(store.decision_messages(self.conn, self.entry)), 2)

    def test_a_chat_that_runs_several_projects_shows_its_thread_to_who_sees_them_all(self):
        self.conn.execute("UPDATE projects SET manager_session=? WHERE id=?", (SID["a"], self.b))
        self.conn.commit()
        m = self.say("editor a", self.entry)
        self.assertEqual(read_views.message_projects(self.conn, m["id"]), (self.a, self.b))
        self.assertEqual(self.read("editor a", self.entry)["talk"], [])
        self.assertEqual([x["by"] for x in self.read("viewer a, manager b", self.entry)["talk"]], ["Editor A"])
        self.assertEqual(len(self.read("owner", self.entry)["talk"]), 1)

    def test_ones_own_message_is_not_signed_and_a_chat_of_no_project_is_the_owners(self):
        m = self.say("editor a", self.entry)
        self.assertEqual([x["by"] for x in self.read("editor a", self.entry)["talk"]], [None])
        self.conn.execute("UPDATE projects SET manager_session=? WHERE id=?", (str(uuid.uuid4()), self.a))
        self.conn.commit()
        self.assertEqual(read_views.message_projects(self.conn, m["id"]), (None,))
        self.assertEqual(self.read("editor a", self.entry)["talk"], [])
        self.assertEqual(len(self.read("owner", self.entry)["talk"]), 1)

    def test_a_card_offers_to_write_on_only_where_the_press_works(self):
        def offered(who_may):
            return [t.can_write for t in read_views.threads(self.conn, who_may)]
        owner = Visibility(True)
        own = Visibility(False, frozenset({self.own}), {self.own: "editor"})
        a = Visibility(False, frozenset({self.a}), {self.a: "editor"})
        self.say("owner", self.everywhere)          # goes to AFClaude's own chat, but only an owner decides it
        self.assertEqual((offered(owner), offered(own)), ([True], [False]))
        actions.perform(self.conn, "inbox.post", {"text": NEW, "decision": "new", "project": self.a}, actor="owner",
                        via="cli")
        self.assertEqual(offered(a), [True])
        self.say("owner", self.entry)
        self.assertEqual(offered(a), [True, True])
        store.delete_decision_entry(self.conn, self.entry)
        self.assertEqual(offered(a), [True, False])

    # ---- the change and its undo --------------------------------------------------------------

    def test_a_change_counts_at_once_and_undo_brings_the_old_back(self):
        before = self.view(self.entry)
        m = self.say("editor a", self.entry)
        self.edit(self.entry, m["id"], words=NEW, title="Metric units", keywords=["metric"])
        after = self.view(self.entry)
        self.assertEqual((after["words"], after["title"], after["keywords"], after["type"], after["state"]),
                         (NEW, "Metric units", ["metric"], 'editor "Editor A"', "active"))
        self.assertIn(f"inbox #{m['id']}", after["source"])
        shown = self.read("editor a", self.entry)
        self.assertEqual(shown["undo"], before["words"])
        self.assertIsNone(self.read("viewer a, manager b", self.entry)["undo"])
        self.assertEqual(self.undo("viewer a, manager b", self.entry).status_code, 403)
        self.assertEqual(self.undo("editor a", self.entry, version=1).status_code, 409)
        key = str(uuid.uuid4())
        version = after["version"]
        self.assertEqual(self.undo("editor a", self.entry, version, key).status_code, 200)
        self.assertEqual(self.undo("editor a", self.entry, version, key).status_code, 200)      # a retry
        back = self.view(self.entry)
        for field in ("title", "words", "summary", "keywords", "body", "type", "author", "source", "date"):
            self.assertEqual(back[field], before[field], field)
        self.assertIsNone(self.read("editor a", self.entry)["undo"])
        self.assertEqual(self.undo("editor a", self.entry).status_code, 409)
        log = [r["action"] for r in self.conn.execute(
            "SELECT action FROM audit_log WHERE target_type='decision' AND target_id=? ORDER BY id", (self.entry,))]
        self.assertEqual(log, ["decision.edit", "decision.undo"])
        post = self.clients["owner"].get("/api/v1/postbox").json()["items"]
        self.assertEqual([p["what"] for p in post], ["undone", "changed"])

    def test_only_the_last_change_and_only_while_it_stands(self):
        first = self.say("owner", self.entry)
        self.edit(self.entry, first["id"], words=NEW)
        second = self.say("owner", self.entry, "Use imperial units instead.")
        self.edit(self.entry, second["id"], words="Use imperial units instead.")
        self.assertEqual(self.undo("owner", self.entry).status_code, 200)
        self.assertEqual(self.view(self.entry)["words"], NEW)
        self.assertEqual(self.undo("owner", self.entry).status_code, 409)       # not the one before it
        third = self.say("owner", self.entry, "Use no units at all.")
        self.edit(self.entry, third["id"], words="Use no units at all.")
        actions.perform(self.conn, "decision.keywords",
                        {"decision": self.entry, "op": "add", "keywords": ["later"]}, actor="owner", via="cli")
        r = self.undo("owner", self.entry)
        self.assertEqual((r.status_code, "changed again" in r.json()["error"]["message"]), (409, True))
        store.set_decision_project(self.conn, self.entry, self.b, "test")
        self.conn.commit()
        self.assertIn("another project", self.undo("owner", self.entry).json()["error"]["message"])
        store.delete_decision_entry(self.conn, self.entry)
        self.conn.commit()
        self.assertEqual(self.undo("owner", self.entry, version=5).status_code, 404)

    def test_a_message_changes_its_own_decision_only(self):
        other = self.add("Colours", self.a)
        m = self.say("owner", self.entry, "delete this")
        with self.assertRaises(actions.Forbidden):
            self.edit(other, m["id"], words="delete this")
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "decision.expire",
                            {"decision": other, "words": "delete this", "ref": f"inbox:{m['id']}",
                             "session": SID["a"]}, actor=f"task-manager:{SID['a']}", via="cli", autonomous=True)
        self.assertEqual(self.view(other)["words"], "Old words about colours here.")

    def test_the_words_have_to_be_the_persons_and_a_clash_is_not_saved(self):
        m = self.say("owner", self.entry)
        with self.assertRaises(actions.Forbidden):
            self.edit(self.entry, m["id"], words="Something nobody wrote at all.")
        with self.assertRaises(ValueError):
            self.edit(self.entry, m["id"])
        with self.assertRaises(ValueError):
            self.edit(self.entry, m["id"], words=NEW, scope="elsewhere")
        other = self.add("Pages", self.a)
        self.near.return_value = [store.get_decision_entry(self.conn, other)]
        with self.assertRaisesRegex(ValueError, "Judge each"):
            self.edit(self.entry, m["id"], words=NEW)
        with self.assertRaisesRegex(actions.Forbidden, "NOT SAVED"):
            self.edit(self.entry, m["id"], words=NEW, judged={other: "conflicts"})
        self.assertEqual(self.view(self.entry)["words"], "Old words about units here.")
        self.edit(self.entry, m["id"], words=NEW, judged={other: "refines"})
        self.assertTrue(store.get_decision_entry(self.conn, self.entry)["links"])
        self.assertEqual(self.undo("owner", self.entry).status_code, 200)
        self.assertFalse(store.get_decision_entry(self.conn, self.entry)["links"])

    def test_an_editor_cannot_change_what_holds_for_all(self):
        m = store.add_inbox(self.conn, NEW, SID["own"], f"user:{self.users['editor a']}",
                            decision_id=self.everywhere)
        self.conn.commit()
        with self.assertRaises(actions.Forbidden):
            self.edit(self.everywhere, m["id"], sid=SID["own"], words=NEW)


    # ---- keeping what still holds (D-104, D-710) ----------------------------------------------

    def test_a_change_keeps_the_rest_and_names_what_it_drops_and_who_said_what(self):
        self.conn.execute("UPDATE decisions SET words=? WHERE id=?",
                          ('Keep the units plain. Round to 5 grams.', self.entry))
        self.conn.commit()
        before = self.view(self.entry)
        m = self.say("editor a", self.entry, "Make it round to 10 grams.")
        out = self.edit(self.entry, m["id"], words=["Keep the units plain.", "round to 10 grams."])
        self.assertEqual(out["dropped"], ["Round to 5 grams."])
        after = self.view(self.entry)
        self.assertEqual(after["words"], 'Keep the units plain." ... "round to 10 grams.')
        self.assertEqual(after["type"], 'editor "Editor A" and the owner')
        self.assertIn('**Words of the editor "Editor A" and the owner:**', after["body"])
        self.assertTrue(after["source"].startswith(f"inbox #{m['id']} "), after["source"])
        self.assertTrue(after["source"].endswith("; earlier: first message"), after["source"])
        shown = self.read("owner", self.entry)
        self.assertEqual((shown["by"], shown["you"]), ("Editor A and Owner", False))
        self.assertEqual(self.undo("editor a", self.entry).status_code, 200)
        back = self.view(self.entry)
        for field in ("title", "words", "keywords", "body", "type", "source", "date"):
            self.assertEqual(back[field], before[field], field)

    def test_a_piece_from_nowhere_is_refused_and_so_is_a_change_without_a_new_piece(self):
        before = self.view(self.entry)
        m = self.say("editor a", self.entry)
        for words, said in ((["Old words about units here.", "Never use inches anywhere.", NEW], "Never use inches"),
                            (["Old words about uni", NEW], "Old words about uni"),
                            (["Old words about units here."], "no piece is quoted")):
            with self.assertRaises(actions.Forbidden) as caught:
                self.edit(self.entry, m["id"], words=words)
            self.assertIn(said, str(caught.exception))
        self.assertEqual(self.view(self.entry), before)

    def test_a_wording_said_all_anew_is_the_writers_alone(self):
        m = self.say("editor a", self.entry)
        out = self.edit(self.entry, m["id"], words=[NEW])
        self.assertEqual(out["dropped"], ["Old words about units here."])
        after = self.view(self.entry)
        self.assertEqual((after["words"], after["type"]), (NEW, 'editor "Editor A"'))
        self.assertTrue(after["source"].startswith(f"inbox #{m['id']} "))
        self.assertNotIn("earlier", after["source"])

    def test_the_instruction_is_a_prompt_with_the_commands(self):
        m = self.say("editor a", self.entry)
        text = inbox.question_about(self.conn, m)
        self.assertIn("keep every piece of the present words that still holds", text)
        self.assertIn(f"decision edit {self.entry} --from inbox:{m['id']}", text)
        self.assertNotIn("\n", text)
        new = self.press("owner", "decisions/messages", {"project": None, "text": "Write dates in full."})
        text = inbox.question_about(self.conn, store.inbox_row(self.conn, new.json()["id"]))
        self.assertIn("decision add --author owner --project none --from inbox:", text)


if __name__ == "__main__":
    unittest.main()
