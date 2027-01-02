#!/usr/bin/env python3
"""Who wrote a message (phase 7 X1, docs/phase7_plan.md section 3.3): with only the owner's messages nothing that
reaches the task-manager changes; an editor's, a manager's and a role-less person's message say whose it is and what
it covers, go in when their role allows, and prove a decision of their own project only."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import testenv  # noqa: F401  (hermetic DB/config; before any AFClaude module)
import actions
import inbox
import inbox_worker
import store
from testenv import SID

AT = "2026-10-21T08:00:00.000Z"


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = os.path.join(d.name, "t.db")
        self.conn = store.connect(self.path, create=True)
        self.addCleanup(self.conn.close)
        p = mock.patch.object(store, "now_iso", return_value=AT)
        p.start()
        self.addCleanup(p.stop)
        self.pid = store.add_project(self.conn, "Recipes")["id"]
        store.update_project(self.conn, "Recipes", manager_session=SID)

    def post(self, text, actor="owner", via="dashboard", **params):
        return actions.perform(self.conn, "inbox.post", {"text": text, **params}, actor=actor, via=via)

    def row(self, m):
        return store.get_inbox(self.conn, m["id"])

    def note(self, m):
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": "note", "reason": "r"},
                        actor="runner:inbox", via="runner")

    def now(self, m):
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": "now", "reason": "r"},
                        actor="runner:inbox", via="runner")

    def owner_texts(self, actor="owner"):
        """Every kind of delivery text for messages written by `actor`."""
        out = {}
        plain = self.post('Say "hi"\nplease', actor)
        out["now"] = inbox.now_message(self.row(plain), None, inbox.question_about(self.conn, self.row(plain)))
        self.note(plain)
        follow = self.post("and one more", actor, parent=plain["id"])
        out["follow"] = inbox.question_about(self.conn, self.row(follow))
        out["follow_triage"] = inbox_worker.triage_text(self.conn, self.row(follow))
        actions.perform(self.conn, "inbox.reply", {"message_id": plain["id"], "answer": "ok?", "needs_input": True,
                                                   "options": ["Yes, remove the switch"]},
                        actor=f"task-manager:{SID}", via="cli")
        click = self.post("Yes, remove the switch", actor, parent=plain["id"], option=True, seen=1)
        out["click"] = inbox.question_about(self.conn, self.row(click))
        out["click_triage"] = inbox_worker.triage_text(self.conn, self.row(click))
        q = store.ask_question(self.conn, "Which one?", "Recipes", SID, "Pick", ["One", "Two"])
        a = actions.perform(self.conn, "question.answer", {"task_id": q["id"], "option": 1}, actor=actor,
                            via="dashboard")
        m = store.get_inbox(self.conn, a["inbox"])
        out["option"] = inbox.question_about(self.conn, m)
        self.note(m)
        out["notes"] = inbox.notes_insert(self.conn, SID)[0]
        self.now(self.post("urgent", actor))
        self.now(click)
        out["held"] = inbox.held_insert(self.conn, SID)[0]
        return out


class OwnerUnchanged(Base):
    def test_owner(self):
        got = self.owner_texts()
        self.assertEqual(got, GOLDEN)


# captured from the code before X1
GOLDEN: dict[str, str] = {
    'now': '[AFClaude inbox #1] The owner wrote this on the dashboard (21.10. 10:00) and wants a direct response: "Say "hi" ⏎ please" Answer with `python3 tasks.py inbox reply 1 "<your answer>"` (the owner reads it on the dashboard) and act on it if it asks for something. Add --needs-input to the reply only when it asks the owner something or waits for their decision: it then shows under "Needs your input" until they answer in its card (--option "Yes, remove the switch" adds an answer button, for an ok above all: say with a verb what it approves); leave it off for a plain answer.',
    'follow': "follow-up to the owner's own message inbox #1, which you have not answered yet (python3 tasks.py inbox show 1)",
    'follow_triage': "(the owner's follow-up to their own earlier message on inbox #1, not answered yet)\nand one more",
    'click': 'follow-up to your reply on inbox #1 (python3 tasks.py inbox show 1); the owner clicked one of your suggested answers',
    'click_triage': "(the owner's follow-up to the task-manager's reply on inbox #1, which asked the owner something or waited for their decision)\nYes, remove the switch",
    'option': 'answer to your question #1 Pick (the owner chose option 2: Two)',
    'notes': 'The owner\'s messages noted in the AFClaude inbox since this session last heard from it (verbatim, oldest first; answer one only if it needs it, with `python3 tasks.py inbox reply <id> "<answer>"`, plus --needs-input if it asks the owner something or waits for their decision): #4 (21.10. 10:00, answer to your question #1 Pick (the owner chose option 2: Two)): "Two"',
    'held': 'The owner\'s messages from the AFClaude inbox that need a direct response; they could not be typed in earlier (the session was held, busy or at a usage limit), so they come with this start (verbatim, oldest first): [AFClaude inbox #3] (21.10. 10:00, follow-up to your reply on inbox #1 (python3 tasks.py inbox show 1); the owner clicked one of your suggested answers): "Yes, remove the switch" [AFClaude inbox #5] (21.10. 10:00): "urgent" Answer each one with `python3 tasks.py inbox reply <id> "<your answer>"` (the owner reads it on the dashboard) and act on it if it asks for something. Add --needs-input to the reply only when it asks the owner something or waits for their decision: it then shows under "Needs your input" until they answer in its card (--option "Yes, remove the switch" adds an answer button, for an ok above all: say with a verb what it approves); leave it off for a plain answer.',
}

if __name__ == "__main__":
    unittest.main()
