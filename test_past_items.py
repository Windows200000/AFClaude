#!/usr/bin/env python3
"""Tests for the dashboard's past items (D-365; inbox.past, store.past_*, the inbox API route and the page): the
answered questions, the dismissed message threads and the owner's decisions, newest first, capped; a thread that
came back or a question that has its thread is listed once; the page's section collapsed by default, plain text.
Synthetic data only.

    python3 -m unittest test_past_items
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import testenv  # noqa: F401  (hermetic DB/config; before any AFClaude module)
import actions
import inbox
import inbox_api
import store
from testenv import SID

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")
KEY = "k"


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-past-")
        self.conn = store.connect(os.path.join(self.tmp, "afclaude.db"), create=True)
        self.n = 0

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, True)

    def decision(self, did, date, author="owner", words="Said so.", summary=None, state="active"):
        store.add_decision_entry(self.conn, {"id": did, "title": f"Title {did}", "state": state, "author": author,
                                             "type": author, "date": date, "words": words, "summary": summary,
                                             "body": "x"}, "cli")
        self.conn.commit()

    def question(self, text="Which way?", answer=None, title=None):
        q = store.ask_question(self.conn, text, None, None, title)
        if answer is not None:
            q = store.answer_task(self.conn, q["id"], answer)
        self.conn.commit()
        return q

    def thread(self, text="Is it done?", reply="Yes.", dismiss=True, **kw):
        m = store.add_inbox(self.conn, text, SID, "owner", **kw)
        if reply is not None:
            store.update_inbox(self.conn, m["id"], ("pending",), status="answered", answer=reply,
                               answered_at=store.now_iso())
        if dismiss:
            store.update_inbox(self.conn, m["id"], ("answered",), dismissed_at=store.now_iso())
        self.conn.commit()
        return store.get_inbox(self.conn, m["id"])

    def set(self, table, row_id, **fields):     # back-date a row: the order tests need distinct times
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*fields.values(), row_id))
        self.conn.commit()

    def items(self):
        return inbox.past(self.conn)["items"]


def stamp(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Selection(Env):
    def test_nothing_yet(self):
        self.assertEqual(inbox.past(self.conn), {"items": [], "shown": inbox.PAST_SHOWN})

    def test_only_the_owners_decisions(self):
        self.decision("D-001", "2026-10-02 10:46, 10:50")
        self.decision("D-002", "2026-10-03", author="task-manager")
        self.decision("D-003", "2026-10-04 09:00", state="proposed")
        self.assertEqual([(i["kind"], i["ref"]) for i in self.items()], [("decision", "D-001")])

    def test_a_decision_shows_the_owners_words_else_the_summary_and_its_own_date(self):
        self.decision("D-001", "2026-10-02 10:46, 10:50", words="Exactly this.")
        self.decision("D-002", "2026-10-02", words=None, summary="Only a summary.")
        a, b = self.items()                                   # the one with a time is later than the one with a date alone
        self.assertEqual((a["ref"], a["at_berlin"], a["parts"]), ("D-001", "02.10.2026 10:46",
                                                                  [{"who": "decision", "text": "Exactly this."}]))
        self.assertEqual((b["ref"], b["at_berlin"], b["parts"]), ("D-002", "02.10.2026", [{"who": "decision",
                                                                                          "text": "Only a summary."}]))

    def test_a_decision_without_words_or_summary_has_no_text(self):
        self.decision("D-001", "2026-10-02 10:46", words=None)
        self.assertEqual(self.items()[0]["parts"], [])

    def test_an_unreadable_date_sorts_last_and_is_shown_as_written(self):
        self.decision("D-001", "sometime")
        self.decision("D-002", "2026-10-02 10:46")
        self.assertEqual([(i["ref"], i["at_berlin"]) for i in self.items()], [("D-002", "02.10.2026 10:46"),
                                                                              ("D-001", "sometime")])

    def test_answered_questions_with_their_answer_not_open_or_closed_ones(self):
        self.question("Open one?")
        done = self.question("Which way?\nLeft or right.", "Left.", "The way")
        gone = self.question("Never mind?")
        store.cancel_task(self.conn, gone["id"], "moot")
        self.conn.commit()
        (i,) = self.items()
        self.assertEqual((i["kind"], i["ref"], i["title"]), ("question", f"question #{done['id']}", "The way"))
        self.assertEqual(i["parts"], [{"who": "question", "text": "Which way?\nLeft or right."},
                                      {"who": "you", "text": "Left."}])

    def test_dismissed_threads_with_every_message_and_reply(self):
        root = self.thread("First?", "One.")
        f = store.add_inbox(self.conn, "More?", SID, "owner", parent_id=root["id"])
        store.update_inbox(self.conn, f["id"], ("pending",), status="answered", answer="Two.", answered_at=store.now_iso())
        self.set("inbox_messages", root["id"], dismissed_at=stamp(-1))        # dismissed after the follow-up
        self.thread("Live one?", "Still here.", dismiss=False)
        self.thread("No reply", None, dismiss=False)
        (i,) = self.items()
        self.assertEqual((i["kind"], i["ref"], i["title"]), ("thread", f"inbox #{root['id']}", "First?"))
        self.assertEqual([(p["who"], p["text"]) for p in i["parts"]],
                         [("you", "First?"), ("task-manager", "One."), ("you", "More?"), ("task-manager", "Two.")])

    def test_a_thread_that_came_back_is_not_past(self):
        root = self.thread("First?", "One.")
        self.set("inbox_messages", root["id"], dismissed_at=stamp(1))
        store.add_inbox(self.conn, "Again?", SID, "owner", parent_id=root["id"])    # after the dismissal: it shows again
        self.assertEqual(self.items(), [])

    def test_a_question_answered_in_the_box_is_listed_once_through_its_thread(self):
        q = self.question("Which way?", "Left.", "The way")
        m = self.thread("Left.", "Noted, going left.", dismiss=False, question_id=q["id"])
        self.assertEqual(self.items(), [])                    # the live thread carries it until the owner dismisses it
        store.update_inbox(self.conn, m["id"], ("answered",), dismissed_at=store.now_iso())
        (i,) = self.items()
        self.assertEqual((i["kind"], i["title"]), ("thread", "The way"))
        self.assertEqual([(p["who"], p["text"]) for p in i["parts"]],
                         [("question", "Which way?"), ("you", "Left."), ("task-manager", "Noted, going left.")])

    def test_proposal_notices_are_not_the_owners(self):
        m = self.thread("Agent proposal", "ok")
        self.conn.execute("UPDATE inbox_messages SET origin=? WHERE id=?", (store.PROPOSAL_ORIGIN, m["id"]))
        self.conn.commit()
        self.assertEqual(self.items(), [])


class Order(Env):
    def test_newest_first_across_the_kinds_and_the_cap(self):
        self.decision("D-001", "2026-10-02 10:00")
        q = self.question("Q?", "A.")
        self.set("tasks", q["id"], answered_at="2026-10-03T08:00:00.000Z")
        t = self.thread("T?", "R.")
        self.set("inbox_messages", t["id"], dismissed_at="2026-10-04T08:00:00.000Z")
        self.decision("D-002", "2026-10-05 12:00")                    # Berlin time: 10:00 UTC, still the newest
        self.assertEqual([i["ref"] for i in self.items()], ["D-002", f"inbox #{t['id']}", f"question #{q['id']}", "D-001"])

    def test_the_cap(self):
        for n in range(1, 8):
            self.decision(f"D-{n:03d}", f"2026-10-{n:02d} 10:00")
        with mock.patch.object(inbox, "PAST_MAX", 3):
            self.assertEqual([i["ref"] for i in self.items()], ["D-007", "D-006", "D-005"])
        self.assertEqual(len(self.items()), 7)
        self.assertEqual(inbox.past(self.conn)["shown"], inbox.PAST_SHOWN)
        self.assertLessEqual(inbox.PAST_SHOWN, inbox.PAST_MAX)

    def test_the_cap_applies_after_merging_the_kinds(self):
        for n in range(1, 4):
            self.decision(f"D-{n:03d}", f"2026-10-{n:02d} 10:00")
            q = self.question(f"Q{n}?", "A.")
            self.set("tasks", q["id"], answered_at=f"2026-11-{n:02d}T08:00:00.000Z")
        with mock.patch.object(inbox, "PAST_MAX", 4):
            refs = [i["ref"] for i in self.items()]
        self.assertEqual(len(refs), 4)
        self.assertTrue(all(r.startswith("question") for r in refs[:3]) and refs[3] == "D-003")


class Api(Env):
    def route(self, method="GET"):
        return inbox_api.route(self.conn, method, "/afclaude/api/inbox/past", {}, None, mock.Mock())

    def test_texts_are_served_as_stored(self):      # the page escapes them (Page below), the server does not alter them
        self.thread("<b>hi</b> & more", "<script>x</script>")
        (i,) = self.route()[1]["items"]
        self.assertEqual([p["text"] for p in i["parts"]], ["<b>hi</b> & more", "<script>x</script>"])

    def test_the_route_serves_the_list_to_a_get_only(self):
        self.decision("D-001", "2026-10-02 10:00")
        status, body = self.route()
        self.assertEqual((status, [i["ref"] for i in body["items"]]), (200, ["D-001"]))
        with self.assertRaises(inbox_api.HTTPError) as e:
            self.route("POST")
        self.assertEqual(e.exception.status, 405)


class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PAGE) as fh:
            cls.page = fh.read()

    def test_the_section_is_the_last_one_and_collapsed_by_default(self):
        page = self.page
        box = page.index('<details id="past-box">')
        self.assertNotIn("open", page[box:page.index(">", box)])
        self.assertGreater(box, page.index('id="prompts"'))                 # below every other section
        self.assertNotIn("<section", page[box:page.index("<script")])
        self.assertIn(">Past items<", page)

    def test_it_loads_only_when_opened_and_shows_plain_text(self):
        js = self.page[self.page.index("function pastHtml"):self.page.index("function load()")]
        self.assertIn('api("/past")', js)
        self.assertIn('addEventListener("toggle"', js)
        self.assertNotIn("md(", js)                # no markdown: every text through esc(), or linkify() (D-428)
        self.assertNotIn("innerHTML = " + "i.", js)
        for field in ("i.ref", "i.at_berlin", "i.title", "p.who"):
            self.assertRegex(js, r"esc\(([^()]|\([^()]*\))*" + field.replace(".", r"\."))
        self.assertIn("rich(p.text, linkify)", js)  # escapes all but its own web links and boxes (test_pictures.PageLinks)
        self.assertIn("white-space: pre-wrap", self.page[self.page.index("#past .pt"):][:80])
        self.assertIn("Show more", js)


if __name__ == "__main__":
    unittest.main()
