#!/usr/bin/env python3
"""Offline tests for the owner's message box to the task-manager (D-178, D-186, D-241; inbox.py,
inbox_worker.py, inbox_api.py): the table and its actions (verbatim text, audit rows without the
text, the status transitions), the Haiku verdict parser, the worker's failure paths (a failed
triage is an error + an alert + automation paused and nothing is delivered, D-244; one at the
account's usage limit is held until the limit's reset, then sorted once more), the delivery's
gates (the session lock, the owner holding or typing, a usage limit, an unreadable pane, a failed
send, the transcript check), a hold until the next session-window start (D-244: the start takes
the message along, else an error), the noted messages going along with the next start and the
post-compaction message, the endpoint's key check and limits, the CLI and the quickview. A temp DB, a fake tmux / transcript
(test_compaction.Env), a fake Haiku; no real Claude, no tmux, no live session."""
import html.parser
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import claude_auth  # noqa: E402
import export_quickview  # noqa: E402
import failstop  # noqa: E402
import host  # noqa: E402
import inbox  # noqa: E402
import prompts  # noqa: E402
import inbox_api  # noqa: E402
import web  # noqa: E402
import inbox_worker as iw  # noqa: E402
import keepalive as ka  # noqa: E402
import runner_state  # noqa: E402
import schedule  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402
import test_compaction as tc  # noqa: E402  (its Env: a fake tmux session and transcript)

UTC = timezone.utc
SID = tc.SID
HERE = os.path.dirname(os.path.abspath(__file__))


LIMIT_NOTICE = "You've hit your session limit · resets 2pm (UTC)"


def limit_out(notice=LIMIT_NOTICE):
    """What `claude -p --output-format json` printed for inbox #30 (22.10., exit code 1): no usage."""
    return json.dumps({"duration_api_ms": 0, "stop_reason": "stop_sequence", "total_cost_usd": 0,
                       "usage": {"input_tokens": 0, "output_tokens": 0}, "type": "result", "is_error": True,
                       "result": notice})


def haiku_out(verdict="now", reason="a question", cost=0.0012, raw=None, is_error=False):
    result = raw if raw is not None else json.dumps({"verdict": verdict, "reason": reason})
    return json.dumps({"type": "result", "is_error": is_error, "result": result, "total_cost_usd": cost,
                       "usage": {"input_tokens": 310, "output_tokens": 22}})


class DB(unittest.TestCase):
    """A clean inbox table per test; alerts recorded instead of sent."""
    def setUp(self):
        testenv.clear_settings()
        self.conn = store.connect()
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM inbox_messages")
        self.alerts = []
        self._notify = failstop._notify
        failstop._notify = lambda subject, body: self.alerts.append((subject, body))

    def tearDown(self):
        failstop._notify = self._notify
        self.conn.close()
        testenv.unpause()

    def post(self, text="Is the dashboard login done?", actor="owner", via="dashboard", sid=SID):
        return actions.perform(self.conn, "inbox.post", {"text": text, "session_id": sid}, actor=actor, via=via)

    def run_(self, name, **params):
        actor, via = ("cli", "cli") if name == "inbox.reply" else ("runner:inbox", "runner")    # no runner replies
        return actions.perform(self.conn, name, params, actor=actor, via=via)

    def row(self, mid):
        return store.get_inbox(self.conn, mid)


# ---------------------------------------------------------------- the table and the actions

class Actions(DB):
    def test_post_keeps_the_text_verbatim_and_audits_only_its_digest(self):
        text = "  Two lines:\n  keep   the spacing\n"
        m = self.post(text)
        self.assertEqual((m["text"], m["status"], m["verdict"], m["session_id"]), (text, "pending", None, SID))
        audit = store.audit_log(self.conn, 1, "inbox", m["id"])[0]
        self.assertEqual((audit["action"], audit["actor"], audit["via"]), ("inbox.post", "owner", "dashboard"))
        self.assertNotIn(text, json.dumps(audit))                           # D-241: the row is the only copy
        self.assertEqual(audit["after"]["text"]["chars"], len(text))

    def test_post_defaults_to_the_first_projects_task_manager(self):
        m = actions.perform(self.conn, "inbox.post", {"text": "hi"}, actor="owner", via="dashboard")
        self.assertEqual(m["session_id"], store.manager_sessions(self.conn)[0]["session"])

    def test_post_targets_a_project_s_task_manager(self):
        """3b S3: the target is a project (its task-manager), not a machine setting."""
        sid2 = "00000000-0000-4000-8000-0000000000b2"
        store.add_project(self.conn, "inbox-two")
        store.add_project(self.conn, "inbox-none")
        store.update_project(self.conn, "inbox-two", manager_session=sid2)
        self.conn.commit()
        m = actions.perform(self.conn, "inbox.post", {"text": "to two", "project": "inbox-two"}, actor="owner",
                            via="dashboard")
        self.assertEqual(m["session_id"], sid2)
        for params in ({"project": "nope"}, {"project": "inbox-two", "session_id": sid2}):
            with self.assertRaises(ValueError, msg=str(params)):      # no guess: unknown, both
                actions.perform(self.conn, "inbox.post", {"text": "x", **params}, actor="owner", via="dashboard")
        self.assertEqual([r["text"] for r in store.list_inbox(self.conn)], ["to two"])
        # D-230: no session yet: it waits for the first start, without a triage
        n = actions.perform(self.conn, "inbox.post", {"text": "x", "project": "inbox-none"}, actor="owner",
                            via="dashboard")
        self.assertEqual(n["status"], "noted")

    def test_post_validation(self):
        for bad in ("", "   \n", None, 7, "x" * (store.INBOX_TEXT_MAX + 1), "a\0b"):
            with self.assertRaises(ValueError, msg=repr(bad)[:40]):
                self.post(bad)
        with self.assertRaises(ValueError):
            self.post("hi", sid="not-a-session")
        self.assertEqual(store.list_inbox(self.conn), [])

    def test_triage_note_and_now(self):
        a, b = self.post("note this"), self.post("answer this")
        n = self.run_("inbox.triage", message_id=a["id"], verdict="note", reason="a goal", cost_usd=0.001,
                      usage={"output_tokens": 9})
        self.assertEqual((n["status"], n["verdict"], n["verdict_reason"], n["triage_usage"]),
                         ("noted", "note", "a goal", {"output_tokens": 9}))
        w = self.run_("inbox.triage", message_id=b["id"], verdict="now", reason="a question")
        self.assertEqual((w["status"], w["verdict"]), ("pending", "now"))
        with self.assertRaises(store.InvalidTransition):                      # once only
            self.run_("inbox.triage", message_id=b["id"], verdict="note", reason="x")
        with self.assertRaises(ValueError):
            self.run_("inbox.triage", message_id=a["id"], verdict="later", reason="x")

    def test_runner_steps_are_not_for_mcp(self):
        m = self.post()
        for name, params in (("inbox.triage", {"verdict": "now", "reason": "x"}), ("inbox.hold", {"reason": "x"}),
                             ("inbox.deliver", {"plan": "x"}), ("inbox.fail", {"error": "x"})):
            with self.assertRaises(actions.Forbidden, msg=name):
                actions.perform(self.conn, name, dict(params, message_id=m["id"]), actor="mcp:x", via="mcp")

    def test_hold_deliver_fail_retry_reply(self):
        m = self.post()
        self.run_("inbox.triage", message_id=m["id"], verdict="now", reason="q")
        h = self.run_("inbox.hold", message_id=m["id"], reason="the owner is typing")
        since = h["hold_since"]
        n_audit = len(store.audit_log(self.conn, 100, "inbox", m["id"]))
        self.run_("inbox.hold", message_id=m["id"], reason="the owner is typing")   # same reason: a no-op
        self.assertEqual(len(store.audit_log(self.conn, 100, "inbox", m["id"])), n_audit)
        h2 = self.run_("inbox.hold", message_id=m["id"], reason="a compaction")
        self.assertEqual((h2["hold"], h2["hold_since"]), ("a compaction", since))     # held since the first
        d = self.run_("inbox.deliver", message_id=m["id"], plan="send-keys")
        self.assertEqual((d["status"], d["delivered_via"], d["hold"]), ("delivered", "send-keys", None))
        with self.assertRaises(store.InvalidTransition):
            self.run_("inbox.deliver", message_id=m["id"], plan="send-keys")
        e = self.run_("inbox.fail", message_id=m["id"], error="not in the transcript")
        self.assertEqual((e["status"], e["error"]), ("error", "not in the transcript"))
        r = actions.perform(self.conn, "inbox.retry", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual((r["status"], r["error"], r["verdict"]), ("pending", None, "now"))
        a = actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "Yes, done."},
                            actor="cli", via="cli")
        a = actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "And deployed."},
                            actor="cli", via="cli")
        self.assertEqual((a["status"], a["answer"]), ("answered", "Yes, done.\n\nAnd deployed."))
        with self.assertRaises(store.InvalidTransition):                      # only a failed one is retried
            actions.perform(self.conn, "inbox.retry", {"message_id": m["id"]}, actor="owner", via="dashboard")

    def test_replies_are_separate_entries(self):
        """D-387: each reply is its own entry (its own bubble), `answer` stays all of them joined; a message answered
        before the entries were kept (answer_parts NULL) keeps its one block as the first entry."""
        m = self.post()
        self.assertEqual(inbox.message_view(m)["replies"], [])
        for text in ("First.\n\nWith a blank line.", "Second."):
            actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": text}, actor="cli", via="cli")
        row = store.inbox_row(self.conn, m["id"])
        self.assertEqual([r["text"] for r in store.inbox_replies(row)], ["First.\n\nWith a blank line.", "Second."])
        self.assertEqual(row["answer"], "First.\n\nWith a blank line.\n\nSecond.")
        self.assertEqual([r["text"] for r in inbox.message_view(row)["replies"]], ["First.\n\nWith a blank line.", "Second."])
        old = self.post("older")                                 # a reply from before: only `answer`
        self.conn.execute("UPDATE inbox_messages SET status='answered', answer='Old A.\n\nOld B.', answered_at=? WHERE id=?",
                          (store.now_iso(), old["id"]))
        self.assertEqual([r["text"] for r in store.inbox_replies(store.inbox_row(self.conn, old["id"]))], ["Old A.\n\nOld B."])
        actions.perform(self.conn, "inbox.reply", {"message_id": old["id"], "answer": "New."}, actor="cli", via="cli")
        old = store.inbox_row(self.conn, old["id"])
        self.assertEqual([r["text"] for r in store.inbox_replies(old)], ["Old A.\n\nOld B.", "New."])
        self.assertEqual(old["answer"], "Old A.\n\nOld B.\n\nNew.")
        audit = store.audit_log(self.conn, 5, "inbox", m["id"])[0]          # the audit row names texts by digest only
        self.assertNotIn("Second.", json.dumps(audit["after"]))

    def test_dismiss_answered_thread(self):
        """D-304: the owner dismisses an answered thread (audited); only an answered one, once; a later
        reply brings it back (owner-only: test_actions.Autonomous)."""
        m = self.post()
        with self.assertRaises(store.InvalidTransition):                      # not answered yet
            actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "Yes."}, actor="cli", via="cli")
        d = actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual(d["status"], "answered")
        self.assertIsNotNone(d["dismissed_at"])
        row = store.audit_log(self.conn, 1, "inbox", m["id"])[0]
        self.assertEqual((row["action"], row["actor"], row["before"]["dismissed_at"]), ("inbox.dismiss", "owner", None))
        with self.assertRaises(store.InvalidTransition):                      # already dismissed
            actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        r = actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "More."}, actor="cli", via="cli")
        self.assertIsNone(r["dismissed_at"])

    def test_dismiss_takes_what_the_card_showed(self):
        """D-409: a thread with more replies than the card showed (`seen`, over all its messages) stays; the result
        says `kept` and nothing is audited."""
        dismiss = lambda **kw: actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"], **kw},
                                               actor="owner", via="dashboard")
        m = self.post()
        self.run_("inbox.reply", message_id=m["id"], answer="A.")
        f = actions.perform(self.conn, "inbox.post", {"text": "More?", "parent": m["id"]}, actor="owner", via="dashboard")
        self.run_("inbox.reply", message_id=f["id"], answer="B.")
        for bad in (-1, "2", True, 1.5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                dismiss(seen=bad)
        audits = len(store.audit_log(self.conn, 50, "inbox", m["id"]))
        r = dismiss(seen=1)                                                   # a stale card: B came after it
        self.assertEqual((r["id"], r["kept"], r["dismissed_at"]), (m["id"], True, None))
        self.assertIsNone(self.row(m["id"])["dismissed_at"])
        self.assertEqual(len(store.audit_log(self.conn, 50, "inbox", m["id"])), audits)
        r = dismiss(seen=2)
        self.assertNotIn("kept", r)
        self.assertIsNotNone(self.row(m["id"])["dismissed_at"])
        time.sleep(0.01)
        self.run_("inbox.reply", message_id=f["id"], answer="C.")            # back, with a third reply
        self.assertTrue(dismiss(seen=2)["kept"])
        self.assertNotIn("kept", dismiss())                                  # none given (CLI, old page): not checked
        self.assertEqual(store.inbox_threads(self.conn), [])

    def test_reply_flags_needs_input(self):
        """D-324: a reply carries a needs-input flag, set anew by each reply (a later one without it clears it)."""
        m = self.post()
        r = actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "Which one?", "needs_input": True},
                            actor="cli", via="cli")
        self.assertEqual(r["needs_input"], 1)
        r = actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "Never mind."}, actor="cli", via="cli")
        self.assertEqual(r["needs_input"], 0)
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "x", "needs_input": "yes"},
                            actor="cli", via="cli")

    def test_follow_up_in_a_thread(self):
        """D-324: a follow-up is a message of its own linked to the thread's first one (always the root), for
        the thread's session; its delivery header names the thread; a failed first message is retried first (D-377)."""
        m = self.post(sid="00000000-0000-4000-8000-0000000000aa")
        self.run_("inbox.fail", message_id=m["id"], error="boom")
        with self.assertRaises(store.InvalidTransition):                      # failed: retry it first
            actions.perform(self.conn, "inbox.post", {"text": "more", "parent": m["id"]}, actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.retry", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.run_("inbox.reply", message_id=m["id"], answer="Which one?", needs_input=True)
        f = actions.perform(self.conn, "inbox.post", {"text": "The second.", "parent": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual((f["parent_id"], f["session_id"], f["status"]), (m["id"], "00000000-0000-4000-8000-0000000000aa", "pending"))
        self.run_("inbox.reply", message_id=f["id"], answer="Done.")
        g = actions.perform(self.conn, "inbox.post", {"text": "Thanks, and?", "parent": f["id"]}, actor="owner", via="dashboard")
        self.assertEqual(g["parent_id"], m["id"])                             # a follow-up of a follow-up: the root
        with self.assertRaises(ValueError):
            actions.perform(self.conn, "inbox.post", {"text": "x", "parent": m["id"], "project": "p"}, actor="owner", via="dashboard")
        with self.assertRaises(store.NotFound):
            actions.perform(self.conn, "inbox.post", {"text": "x", "parent": 999}, actor="owner", via="dashboard")
        self.assertIn(f"follow-up to your reply on inbox #{m['id']}", inbox.question_about(self.conn, g))
        for msg in (inbox.now_message(g, None), prompts.text("inbox_held"), prompts.text("inbox_notes")):
            self.assertIn("--needs-input", msg)                               # when the task-manager flags a reply

    def test_dismiss_a_thread_and_its_revival(self):
        """D-324: dismiss takes the thread's first message; a follow-up or a reply to one after it brings the thread back."""
        m = self.post()
        self.run_("inbox.reply", message_id=m["id"], answer="A.")
        f = actions.perform(self.conn, "inbox.post", {"text": "More?", "parent": m["id"]}, actor="owner", via="dashboard")
        with self.assertRaises(store.InvalidTransition):                      # a follow-up is not dismissed on its own
            actions.perform(self.conn, "inbox.dismiss", {"message_id": f["id"]}, actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual(store.inbox_threads(self.conn), [])                  # the follow-up predates the dismissal
        time.sleep(0.01)
        self.run_("inbox.reply", message_id=f["id"], answer="B.")
        self.assertEqual([[x["id"] for x in t] for t in store.inbox_threads(self.conn)], [[m["id"], f["id"]]])
        actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")   # again
        self.assertEqual(store.inbox_threads(self.conn), [])
        time.sleep(0.01)
        g = actions.perform(self.conn, "inbox.post", {"text": "And?", "parent": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual([[x["id"] for x in t] for t in store.inbox_threads(self.conn)], [[m["id"], f["id"], g["id"]]])

    def test_include_only_noted(self):
        a, b = self.post("n1"), self.post("n2")
        for m in (a, b):
            self.run_("inbox.triage", message_id=m["id"], verdict="note", reason="r")
        out = self.run_("inbox.include", message_ids=[a["id"], b["id"]], by="window-start-x")
        self.assertEqual([(m["status"], m["included_by"]) for m in out], [("included", "window-start-x")] * 2)
        self.assertEqual(self.run_("inbox.include", message_ids=[a["id"]], by="again"), [])   # D-393: done already, no error
        self.assertEqual(self.row(a["id"])["included_by"], "window-start-x")
        c = self.post("pending")                                                     # any other state still raises
        with self.assertRaises(store.InvalidTransition):
            self.run_("inbox.include", message_ids=[c["id"]], by="again")

    def test_triage_hold_then_triage_or_fail_or_retry(self):
        """D-244: a triage held at a usage limit: pending, untriaged, retry_after set; the triage
        clears it; a failure and the owner's retry too."""
        a, b = self.post("q1"), self.post("q2")
        h = self.run_("inbox.triage_hold", message_id=a["id"], reason="session limit", retry_after="2026-10-22T14:00:00+00:00")
        self.assertEqual((h["status"], h["verdict"], h["hold"], h["retry_after"]),
                         ("pending", None, "session limit", "2026-10-22T14:00:00Z"))
        self.assertIsNotNone(h["hold_since"])
        t = self.run_("inbox.triage", message_id=a["id"], verdict="now", reason="q")
        self.assertEqual((t["hold"], t["hold_since"], t["retry_after"]), (None, None, None))
        with self.assertRaises(store.InvalidTransition):                      # triaged: no triage hold
            self.run_("inbox.triage_hold", message_id=a["id"], reason="x", retry_after="2026-10-22T14:00:00Z")
        for bad in ("soon", "2026-10-22T14:00:00", None):
            with self.assertRaises(ValueError, msg=bad):
                self.run_("inbox.triage_hold", message_id=b["id"], reason="x", retry_after=bad)
        self.run_("inbox.triage_hold", message_id=b["id"], reason="x", retry_after="2026-10-22T14:00:00Z")
        e = self.run_("inbox.fail", message_id=b["id"], error="limit again")
        self.assertEqual((e["status"], e["hold"], e["retry_after"]), ("error", None, None))
        r = actions.perform(self.conn, "inbox.retry", {"message_id": b["id"]}, actor="owner", via="dashboard")
        self.assertEqual((r["status"], r["verdict"], r["hold_since"], r["retry_after"]), ("pending", None, None, None))
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "inbox.triage_hold", {"message_id": b["id"], "reason": "x",
                            "retry_after": "2026-10-22T14:00:00Z"}, actor="mcp:x", via="mcp")

    def test_retry_of_a_failed_triage_triages_again(self):
        m = self.post()
        self.run_("inbox.fail", message_id=m["id"], error="Haiku timed out")
        r = actions.perform(self.conn, "inbox.retry", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual((r["status"], r["verdict"]), ("pending", None))


# ---------------------------------------------------------------- the verdict parser

class ParseTriage(unittest.TestCase):
    def test_good(self):
        t = inbox.parse_triage(0, haiku_out("note", "a goal for later"))
        self.assertEqual((t["verdict"], t["reason"], t["cost_usd"]), ("note", "a goal for later", 0.0012))
        self.assertEqual(t["usage"]["output_tokens"], 22)

    def test_tolerant_of_prose_and_case(self):
        t = inbox.parse_triage(0, haiku_out(raw='Sure:\n```json\n{"verdict": "NOW", "reason": "asks"}\n```'))
        self.assertEqual(t["verdict"], "now")

    def test_failures(self):
        for rc, out in ((1, ""), (0, "not json"), (0, "[1]"), (0, haiku_out(is_error=True)),
                        (0, haiku_out(raw="I think now.")), (0, haiku_out("soon")),
                        (0, haiku_out(raw='{"verdict": ')), (0, json.dumps({"result": None}))):
            with self.assertRaises(inbox.TriageError, msg=out[:60]):
                inbox.parse_triage(rc, out, "boom")

    def test_prompt(self):
        p = inbox.triage_prompt('Is {this} "done"?')
        self.assertIn('Is {this} "done"?', p)
        self.assertIn('{"verdict": "now|note"', p)


# ---------------------------------------------------------------- the worker: triage

class FakeHaiku(DB):
    """A fake Haiku call (self.answer) and a fake send (self.fired)."""
    def setUp(self):
        super().setUp()
        self.calls = []
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=0, stdout=haiku_out("note", "a goal"),
                                                               stderr="")
        self._roh = host.run_on_host
        host.run_on_host = lambda argv, **kw: (self.calls.append((argv, kw)), self.answer(argv, **kw))[1]
        self.fired = []
        self._fire = ka.fire
        ka.fire = lambda *a, **kw: (self.fired.append(a), (0, "sent-keys", ""))[1]

    def tearDown(self):
        host.run_on_host, ka.fire = self._roh, self._fire
        super().tearDown()


class Triage(FakeHaiku):
    def test_note(self):
        m = self.post("Goal for later: a dark mode.")
        out = iw.process(self.conn, verify=lambda *a: None)
        r = self.row(m["id"])
        self.assertEqual((out, r["status"], r["verdict"], r["triage_cost_usd"]), ({"note": 1}, "noted", "note", 0.0012))
        argv, kw = self.calls[0]
        self.assertEqual(argv, ka.POKE_ARGV)                                  # the bridge-whitelisted Haiku call
        self.assertIn("Goal for later: a dark mode.", kw["input"])
        self.assertEqual(self.fired, [])

    def test_triage_text_tells_haiku_a_follow_up_answers_a_question(self):
        """D-324: a follow-up still goes through the Haiku triage (it may wait, D-237); the text it gets says it follows
        a reply, and whether that reply asked the owner something."""
        asked = self.post("Should the box expand?")
        self.run_("inbox.reply", message_id=asked["id"], answer="A or B?", needs_input=True)
        plain = self.post("Status?")
        self.run_("inbox.reply", message_id=plain["id"], answer="Done.")
        time.sleep(0.01)
        a = actions.perform(self.conn, "inbox.post", {"text": "B please", "parent": asked["id"]}, actor="owner", via="dashboard")
        b = actions.perform(self.conn, "inbox.post", {"text": "And the tests?", "parent": plain["id"]}, actor="owner", via="dashboard")
        iw.process(self.conn, verify=lambda *a: None)
        self.assertEqual(len(self.calls), 2)                                  # both triaged by Haiku
        ta, tb = (c[1]["input"] for c in self.calls)
        self.assertIn(f"follow-up to the task-manager's reply on inbox #{asked['id']}, which asked the owner something", ta)
        self.assertIn("B please", ta)
        self.assertIn(f"follow-up to the task-manager's reply on inbox #{plain['id']})", tb)
        self.assertNotIn("asked the owner", tb)
        self.assertEqual((self.row(a["id"])["verdict"], self.row(b["id"])["verdict"]), ("note", "note"))   # the fake's verdict

    def test_a_follow_up_to_a_message_without_a_reply_is_named_so(self):
        """D-377: a follow-up under a message the task-manager has not answered says so, to Haiku and in the delivery
        header (it must not claim a reply that does not exist)."""
        root = self.post("First thought")
        f = actions.perform(self.conn, "inbox.post", {"text": "Also this", "parent": root["id"]}, actor="owner", via="dashboard")
        self.assertEqual(f["parent_id"], root["id"])
        t = iw.triage_text(self.conn, f)
        self.assertIn(f"follow-up to their own earlier message on inbox #{root['id']}, not answered yet", t)
        self.assertNotIn("reply", t.split("\n")[0])
        self.assertIn(f"follow-up to the owner's own message inbox #{root['id']}, which you have not answered yet",
                      inbox.question_about(self.conn, f))
        self.run_("inbox.reply", message_id=root["id"], answer="Noted both.")
        self.assertIn("follow-up to your reply", inbox.question_about(self.conn, f))   # once answered: the old wording

    def test_a_failed_triage_without_a_passing_cause_is_an_error_and_nothing_is_delivered(self):
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=2, stdout="", stderr="error: unknown option '--x'")
        m = self.post("Stop the run now!")
        out = iw.process(self.conn, verify=lambda *a: None)
        r = self.row(m["id"])
        self.assertEqual((out, r["status"], r["verdict"]), ({"failed": 1}, "error", None))
        self.assertIn("unknown option", r["error"])
        self.assertEqual(self.fired, [])                                      # never delivered silently
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("inbox message triage failed", self.alerts[0][0])
        p = failstop.paused()                                                 # an inbox error stops automation (D-244)
        self.assertTrue(p["paused"])
        self.assertIn("inbox: inbox message triage failed", p["reason"])
        self.assertEqual(iw.process(self.conn, verify=lambda *a: None), {})   # not retried on its own

    def test_an_inbox_error_pauses_only_the_messages_project(self):
        """D-244: the message's session is the task-manager of PA: only PA is paused (its runner
        checks hold), a second project PB and every install-wide check go on."""
        other = "bbbbbbbb-1111-4222-8333-444444444444"
        self.addCleanup(testenv.managed_project("PA", SID))
        self.addCleanup(testenv.managed_project("PB", other))
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=2, stdout="", stderr="error: unknown option '--x'")
        m = self.post("Stop the run now!")
        iw.process(self.conn, verify=lambda *a: None)
        self.assertEqual(self.row(m["id"])["status"], "error")
        p = failstop.paused(session=SID)
        self.assertEqual((p["paused"], p["scope"], p["project"]), (True, "project", "PA"))
        self.assertIn("inbox: inbox message triage failed", p["reason"])
        self.assertFalse(failstop.paused(session=other)["paused"])
        self.assertFalse(failstop.paused()["paused"])
        self.assertEqual([a[0] for a in self.alerts], ["AFClaude STOPPED (PA): inbox message triage failed"])
        self.assertTrue(ka.automation_paused("the start", SID))
        self.assertFalse(ka.automation_paused("the start", other))

    def test_bad_answer_is_an_error(self):
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=0, stdout=haiku_out(raw="hmm"), stderr="")
        m = self.post()
        iw.process(self.conn, verify=lambda *a: None)
        self.assertEqual(self.row(m["id"])["status"], "error")
        self.assertEqual(self.fired, [])

    def test_a_failed_claude_call_is_an_error(self):
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="not logged in")
        m = self.post()
        iw.process(self.conn, verify=lambda *a: None)
        self.assertIn("not logged in", self.row(m["id"])["error"])
        self.assertTrue(failstop.paused()["paused"])                          # at once, no hold (D-235)
        self.assertIsNone(self.row(m["id"])["retry_after"])


# ---------------------------------------------------------------- the worker: triage at a usage limit (D-244)

class TriageAtLimit(FakeHaiku):
    """Inbox #30 (22.10.): the triage call hit the account's session limit and exited 1. Held until
    the limit's reset, no error, no pause; sorted once more after it; failing then is an error."""
    NOW = datetime(2026, 10, 22, 9, 53, tzinfo=UTC)
    RESET = datetime(2026, 10, 22, 14, 0, tzinfo=UTC)

    def limit(self, out=None, rc=1, stderr=""):
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=rc, stdout=limit_out() if out is None else out,
                                                               stderr=stderr)

    def note(self):
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=0, stdout=haiku_out("note", "a goal"), stderr="")

    def held(self, m, reset=None):
        out = iw.process(self.conn, now=self.NOW, verify=lambda *a: None)
        r = self.row(m["id"])
        self.assertEqual((out, r["status"], r["verdict"]), ({"held": 1}, "pending", None))
        self.assertEqual(r["retry_after"], store.iso((reset or self.RESET) + iw.TRIAGE_RETRY_MARGIN))
        self.assertIn("usage limit", r["hold"])
        self.assertEqual((self.alerts, failstop.paused()["paused"]), ([], False))   # no error, no pause
        return r

    def test_held_until_the_reset_and_shown_as_held(self):
        self.limit()
        m = self.post()
        r = self.held(m)
        self.assertIn("session usage limit", r["hold"])
        self.assertEqual(len(self.calls), 1)
        for t in (self.NOW + timedelta(hours=1), self.RESET + iw.TRIAGE_RETRY_MARGIN - timedelta(seconds=1)):
            self.assertEqual(iw.process(self.conn, now=t, verify=lambda *a: None), {"held": 1})
        self.assertEqual(len(self.calls), 1)                                  # no call before the reset
        v = [x for x in inbox.view(self.conn, self.NOW)["messages"] if x["id"] == m["id"]][0]
        until = (self.RESET + iw.TRIAGE_RETRY_MARGIN).astimezone(inbox.BERLIN).strftime(inbox.VIEW_FMT)
        self.assertEqual((v["state"], v["hold_until_berlin"]), ("held", until))
        self.assertTrue(v["tip"].startswith("Held: ") and v["tip"].endswith(f"sorted after {until}"), v["tip"])
        self.assertEqual(self.fired, [])

    def test_sorted_after_the_reset(self):
        self.limit()
        m = self.post()
        self.held(m)
        self.note()
        out = iw.process(self.conn, now=self.RESET + iw.TRIAGE_RETRY_MARGIN, verify=lambda *a: None)
        r = self.row(m["id"])
        self.assertEqual((out, r["status"], r["verdict"], r["hold"], r["retry_after"]), ({"note": 1}, "noted", "note", None, None))
        self.assertEqual((len(self.calls), self.alerts, failstop.paused()["paused"]), (2, [], False))

    def test_the_limit_again_after_the_reset_is_held_again_but_another_failure_is_an_error(self):
        """D-355 (D-244 had: any failure after the reset is an error): the limit still there is waited for
        again; a failure that is none of the passing causes is an error and pauses as before."""
        self.limit()
        m = self.post()
        self.held(m)
        out = iw.process(self.conn, now=self.RESET + timedelta(minutes=5), verify=lambda *a: None)
        r = self.row(m["id"])
        self.assertEqual((out, r["status"], r["triage_attempts"]), ({"held": 1}, "pending", 2))
        self.assertEqual((self.alerts, failstop.paused()["paused"]), ([], False))
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=0, stdout=haiku_out(raw="hmm"), stderr="")
        out = iw.process(self.conn, now=self.RESET + timedelta(days=2), verify=lambda *a: None)
        r = self.row(m["id"])
        self.assertEqual((out, r["status"]), ({"failed": 1}, "error"))
        self.assertEqual([a[0] for a in self.alerts], ["AFClaude STOPPED: inbox message triage failed"])
        self.assertTrue(failstop.paused()["paused"])
        self.assertEqual(self.fired, [])

    def test_weekly_limit_without_a_reset_in_the_notice_waits_for_the_usage_cache_reset(self):
        reset = self.NOW + timedelta(days=2)
        old = ka.usage_cache_checked
        ka.usage_cache_checked = lambda: {"weekly": {"percent": 100.0, "resets_at": reset}}
        self.addCleanup(setattr, ka, "usage_cache_checked", old)
        self.limit(limit_out("You've hit your weekly limit"))
        m = self.post()
        self.assertIn("weekly usage limit", self.held(m, reset)["hold"])

    def test_no_known_reset_waits_the_backoff_and_an_unreadable_cache_is_an_error(self):
        """D-355: a limit whose reset is in neither the notice nor the usage cache (or only a past one) is waited
        for with the backoff; a usage cache that can't be read is an error (D-235)."""
        for cache in (lambda: None, lambda: {"session": {"percent": 100.0, "resets_at": self.NOW - timedelta(minutes=1)}}):
            old = ka.usage_cache_checked
            ka.usage_cache_checked = cache
            try:
                self.limit(limit_out("You've hit your session limit"))
                m = self.post()
                out = iw.process(self.conn, now=self.NOW, verify=lambda *a: None)
            finally:
                ka.usage_cache_checked = old
            r = self.row(m["id"])
            self.assertEqual((out, r["status"], r["retry_after"]),
                             ({"held": 1}, "pending", store.iso(self.NOW + iw.backoff(1))))
            self.assertFalse(failstop.paused()["paused"])
            with store.transaction(self.conn):
                self.conn.execute("DELETE FROM inbox_messages")
        old = ka.usage_cache_checked
        ka.usage_cache_checked = lambda: (_ for _ in ()).throw(OSError("bridge down"))
        try:
            m = self.post()
            out = iw.process(self.conn, now=self.NOW, verify=lambda *a: None)
        finally:
            ka.usage_cache_checked = old
        self.assertEqual((out, self.row(m["id"])["status"]), ({"failed": 1}, "error"))
        self.assertTrue(failstop.paused()["paused"])

    def test_the_notice_on_stderr_counts_too(self):
        self.limit(out="", stderr=LIMIT_NOTICE)
        self.held(self.post())

    def test_other_limits_and_quoted_notices_are_no_hold(self):
        """A spend limit has no reset to wait for (an error at once); a successful call whose answer
        quotes a limit notice is a normal verdict."""
        self.assertIsNone(iw.limit_notice(1, limit_out("You've hit your monthly spend limit · resets Nov 1, 12am (UTC)"), ""))
        self.assertIsNone(iw.limit_notice(0, haiku_out(raw='{"verdict": "now", "reason": "You\'ve hit your session limit?"}'), ""))
        self.assertEqual(iw.limit_notice(1, limit_out("You've hit your limit · resets 2pm (UTC)"), ""),
                         ("", "You've hit your limit · resets 2pm (UTC)"))
        self.assertEqual(iw.limit_notice(0, limit_out(), "")[0], "session")   # is_error with exit code 0
        self.limit(limit_out("You've hit your monthly spend limit"))
        m = self.post()
        self.assertEqual(iw.process(self.conn, now=self.NOW, verify=lambda *a: None), {"failed": 1})
        self.assertEqual(self.row(m["id"])["status"], "error")
        self.assertTrue(failstop.paused()["paused"])


# ---------------------------------------------------------------- the worker: a failed triage is retried (D-355)

LOGIN_OUT = json.dumps({"type": "result", "is_error": True,
                        "result": "Failed to authenticate: OAuth session expired and could not be refreshed"})


class TriageRetry(FakeHaiku):
    """D-355: a triage that failed for a cause that passes by itself (a timeout, an overloaded API, the login, the
    usage limit) is retried once the cause is gone, with a backoff and a cap; it is delivered then as usual. While it
    retries it is held (shown as pending), no error, no alert, no pause."""
    NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.addCleanup(ka.auth_ok, "test")
        ka.auth_ok("test")
        self._deliver = iw.deliver               # the delivery's own gates are tested under Delivery: here it goes out
        iw.deliver = self.send
        self.addCleanup(setattr, iw, "deliver", self._deliver)

    def send(self, conn, m, now, verify=None):
        self.fired.append(m["id"])
        self.run_("inbox.deliver", message_id=m["id"], plan="send-keys")
        return "delivered"

    def fail_with(self, rc=1, out="", err=""):
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)

    def timeout(self):
        def boom(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 120)
        self.answer = boom

    def works(self, verdict="now"):
        self.answer = lambda argv, **kw: types.SimpleNamespace(returncode=0, stdout=haiku_out(verdict, "q"), stderr="")

    def run_pass(self, now):
        return iw.process(self.conn, now=now, verify=lambda *a: None)

    def assert_retrying(self, m, attempts, retry_at):
        r = self.row(m["id"])
        self.assertEqual((r["status"], r["verdict"], r["triage_attempts"], r["error"]), ("pending", None, attempts, None))
        self.assertEqual(r["retry_after"], store.iso(retry_at))
        self.assertTrue(r["hold"])
        self.assertEqual((self.alerts, failstop.paused()["paused"]), ([], False))   # no error, no alert, no pause
        return r

    def test_timeout_is_retried_after_the_backoff_and_then_delivered_once(self):
        self.timeout()
        m = self.post("Is the build green?")
        self.assertEqual(self.run_pass(self.NOW), {"held": 1})
        r = self.assert_retrying(m, 1, self.NOW + iw.backoff(1))
        self.assertIn("timeout", r["hold"])
        v = [x for x in inbox.view(self.conn, self.NOW)["messages"] if x["id"] == m["id"]][0]
        self.assertEqual((v["state"], v["status"]), ("held", "pending"))      # shown as waiting, not failed
        self.assertTrue(v["tip"].startswith("Held: "), v["tip"])
        self.assertEqual(self.run_pass(self.NOW + iw.backoff(1) - timedelta(seconds=1)), {"held": 1})
        self.assertEqual(len(self.calls), 1)                                  # no call before the backoff is over
        self.works("now")
        t = self.NOW + iw.backoff(1)
        self.assertEqual(self.run_pass(t), {"now": 1, "delivered": 1})
        r = self.row(m["id"])
        self.assertEqual((r["status"], r["verdict"], r["hold"], r["retry_after"]), ("delivered", "now", None, None))
        self.assertEqual(len(self.fired), 1)
        self.assertEqual(self.run_pass(t + timedelta(minutes=1)), {})         # no second triage, no second delivery
        self.assertEqual((len(self.fired), len(self.calls), self.alerts), (1, 2, []))

    def test_an_overloaded_api_and_a_rate_limit_are_retried(self):
        for out, rc in ((json.dumps({"type": "result", "is_error": True,
                                     "result": 'API Error: 529 {"type":"error","error":{"type":"overloaded_error"}}'}), 1),
                        ("", 1), (json.dumps({"type": "result", "is_error": True, "result": "API Error: 429 rate limited"}), 0)):
            with store.transaction(self.conn):
                self.conn.execute("DELETE FROM inbox_messages")
            self.fail_with(rc, out, err="Overloaded" if not out else "")
            m = self.post()
            self.assertEqual(self.run_pass(self.NOW), {"held": 1}, out)
            self.assert_retrying(m, 1, self.NOW + iw.backoff(1))
            self.works("note")
            self.assertEqual(self.run_pass(self.NOW + iw.backoff(1)), {"note": 1})
            self.assertEqual(self.row(m["id"])["status"], "noted")

    def test_what_looks_transient_only_counts_on_a_failed_call(self):
        """A successful call whose answer quotes "overloaded", a bad answer, an unknown error: no retry."""
        self.assertIsNone(inbox.transient_cause(0, haiku_out(raw='{"verdict": "now", "reason": "overloaded?"}')))
        self.assertIsNone(inbox.transient_cause(1, "", "error: unknown option"))
        self.assertEqual(inbox.transient_cause(1, "", "Error: socket hang up"), "socket hang up")
        self.answer = lambda argv, **kw: types.SimpleNamespace(
            returncode=0, stdout=haiku_out(raw="the servers are overloaded, hmm"), stderr="")
        m = self.post()
        self.assertEqual(self.run_pass(self.NOW), {"failed": 1})
        self.assertEqual(self.row(m["id"])["status"], "error")

    def test_backoff_grows_and_the_cap_makes_it_an_error(self):
        self.timeout()
        m = self.post()
        t = self.NOW
        waits = []
        for n in range(1, iw.TRIAGE_ATTEMPTS_MAX + 1):
            self.assertEqual(self.run_pass(t), {"held": 1})
            self.assert_retrying(m, n, t + iw.backoff(n))
            waits.append(iw.backoff(n))
            t += iw.backoff(n)
        self.assertEqual(waits[:6], [timedelta(minutes=x) for x in (1, 3, 10, 30, 60, 60)])
        self.assertEqual(max(waits), timedelta(minutes=iw.TRIAGE_BACKOFF[-1]))
        out = self.run_pass(t)                                                # one more failed call: the cap
        r = self.row(m["id"])
        self.assertEqual((out, r["status"], r["retry_after"]), ({"failed": 1}, "error", None))
        self.assertIn(f"{iw.TRIAGE_ATTEMPTS_MAX} times", r["error"])
        self.assertEqual(len(self.alerts), 1)
        self.assertTrue(failstop.paused()["paused"])                          # D-244 as before
        self.assertEqual(self.run_pass(t + timedelta(days=1)), {})            # an error is not retried on its own
        self.assertEqual(self.fired, [])
        r = actions.perform(self.conn, "inbox.retry", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual((r["status"], r["triage_attempts"]), ("pending", 0))  # the owner's retry: a fresh budget

    def test_login_expired_waits_for_the_login_and_goes_at_once_when_it_works(self):
        self.fail_with(1, LOGIN_OUT)
        m = self.post("Pause the run")
        self.assertEqual(self.run_pass(self.NOW), {"held": 1})
        self.assertEqual(self.alerts.pop()[0], claude_auth.SUBJECT)            # told, no pause (D-685)
        r = self.assert_retrying(m, 0, self.NOW + iw.backoff(5))
        self.assertTrue(r["hold"].startswith(iw.HOLD_LOGIN), r["hold"])
        self.assertTrue(claude_auth.is_expired(ka.USAGE_STATE_FILE))          # the dashboard shows it (D-320)
        self.assertEqual(self.run_pass(self.NOW + timedelta(seconds=30)), {"held": 1})
        self.assertEqual(len(self.calls), 1)                                  # login still expired: no call
        ka.auth_ok("another claude call")                                      # the owner logged in again
        self.works("now")
        self.assertEqual(self.run_pass(self.NOW + timedelta(seconds=40)), {"now": 1, "delivered": 1})
        self.assertEqual((self.row(m["id"])["status"], len(self.fired)), ("delivered", 1))
        self.assertEqual((self.alerts, failstop.paused()["paused"]), ([], False))

    def test_an_expired_login_is_waited_for_without_calls_a_cap_or_a_pause(self):
        """D-685: however long it lasts; a message that comes meanwhile waits too, and both go in after the sign-in."""
        self.addCleanup(testenv.managed_project("PA", SID))
        self.fail_with(1, LOGIN_OUT)
        m = self.post()
        for n in range(iw.TRIAGE_ATTEMPTS_MAX + 5):
            self.assertEqual(self.run_pass(self.NOW + timedelta(hours=n)), {"held": 1})
        later = self.post("And this one?")
        self.assertEqual(self.run_pass(self.NOW + timedelta(hours=n)), {"held": 2})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([self.row(x["id"])["status"] for x in (m, later)], ["pending", "pending"])
        self.assertEqual([a[0] for a in self.alerts], [claude_auth.SUBJECT])   # one message for the whole expiry
        self.assertFalse(failstop.paused()["paused"])
        ka.auth_ok("login probe")
        self.works("now")
        self.assertEqual(self.run_pass(self.NOW + timedelta(hours=n, seconds=30)), {"now": 2, "delivered": 2})

    def test_the_limit_waits_for_its_reset_without_counting_calls(self):
        self.fail_with(1, limit_out())
        m = self.post()
        self.assertEqual(self.run_pass(self.NOW), {"held": 1})
        reset = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)
        self.assert_retrying(m, 1, reset + iw.TRIAGE_RETRY_MARGIN)
        for k in range(1, 6):
            self.assertEqual(self.run_pass(self.NOW + timedelta(hours=k)), {"held": 1})
        self.assertEqual((len(self.calls), self.row(m["id"])["triage_attempts"]), (1, 1))
        self.works("now")
        self.assertEqual(self.run_pass(reset + iw.TRIAGE_RETRY_MARGIN), {"now": 1, "delivered": 1})

    def test_a_message_answered_while_it_waits_is_left_alone(self):
        self.timeout()
        m = self.post()
        self.run_pass(self.NOW)
        self.run_("inbox.reply", message_id=m["id"], answer="seen it elsewhere")
        self.works("now")
        self.assertEqual(self.run_pass(self.NOW + timedelta(hours=1)), {})
        self.assertEqual((self.row(m["id"])["status"], self.fired, self.alerts), ("answered", [], []))

    def test_the_action_keeps_or_sets_the_attempts(self):
        a = self.post()
        h = self.run_("inbox.triage_hold", message_id=a["id"], reason="x", retry_after="2026-12-03T14:00:00Z", attempts=3)
        self.assertEqual(h["triage_attempts"], 3)
        h = self.run_("inbox.triage_hold", message_id=a["id"], reason="y", retry_after="2026-12-03T15:00:00Z")
        self.assertEqual(h["triage_attempts"], 3)
        for bad in (-1, "2", True, 1.5):
            with self.assertRaises(ValueError, msg=bad):
                self.run_("inbox.triage_hold", message_id=a["id"], reason="y", retry_after="2026-12-03T15:00:00Z", attempts=bad)


# ---------------------------------------------------------------- the worker: delivery

class Delivery(tc.Env):
    """A "now" message into the fake live tmux session of test_compaction.Env."""
    def setUp(self):
        super().setUp()
        self.conn = store.connect()
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM inbox_messages")
        self.notified = []
        self._notify = failstop._notify
        failstop._notify = lambda subject, body: self.notified.append(subject)
        self.verified = []

    def tearDown(self):
        failstop._notify = self._notify
        self.conn.close()
        super().tearDown()

    def stopped(self, subject):
        """The alert of an inbox error: it names the project SID manages (D-244, the pause is that project's)."""
        return f"AFClaude STOPPED (notes-{os.path.basename(os.path.normpath(self.tmp.name))}): {subject}"

    def now_msg(self, text="Is the login page live?"):
        m = actions.perform(self.conn, "inbox.post", {"text": text, "session_id": SID}, actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": "now", "reason": "a question"},
                        actor="runner:inbox", via="runner")
        return m

    def note(self, text):
        m = actions.perform(self.conn, "inbox.post", {"text": text, "session_id": SID}, actor="owner", via="dashboard")
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": "note", "reason": "later"},
                        actor="runner:inbox", via="runner")
        return m

    def deliver(self, m, now=None):
        m = store.get_inbox(self.conn, m["id"])
        return iw.deliver(self.conn, m, now or datetime.now(UTC), verify=lambda *a: self.verified.append(a))

    def row(self, m):
        return store.get_inbox(self.conn, m["id"])

    def test_delivered_into_the_live_session_with_the_notes(self):
        n = self.note("Line one\nline two of a goal")
        m = self.now_msg()
        self.assertEqual(self.deliver(m), "delivered")
        plan, msg = self.sent[0]
        self.assertEqual(plan, "send-keys")
        kw = self.fire_kw[0]                          # usage split S2: the owner wrote it, AFClaude typed it
        self.assertEqual((kw["driver"], kw["prompt"], kw["actor"]), ("owner", "inbox", "runner:inbox"))
        self.assertTrue(msg.startswith(inbox.marker(m["id"])))
        self.assertIn('"Is the login page live?"', msg)
        self.assertIn(f"python3 tasks.py inbox reply {m['id']}", msg)
        self.assertIn('"Line one ⏎ line two of a goal"', msg)                # the note went along, one line
        self.assertNotIn("\n", msg)
        r = self.row(m)
        self.assertEqual((r["status"], r["delivered_via"]), ("delivered", "send-keys"))
        self.assertEqual((self.row(n)["status"], self.row(n)["included_by"]), ("included", f"inbox #{m['id']}"))
        self.assertEqual(self.verified[0][0], m["id"])
        entry = {"msg": m["id"], "path": self.path, "offset": 0, "deadline": store.iso(datetime.now(UTC))}
        self.assertEqual(iw.check_verify(self.conn, entry, datetime.now(UTC)), "seen")   # the fake session wrote it

    def test_held_by_a_compaction_or_start_lock(self):
        m = self.now_msg()
        lock = ka.session_lock(SID)
        try:
            self.assertEqual(self.deliver(m), "held")
        finally:
            ka.release_lock(lock)
        self.assertEqual((self.row(m)["status"], self.row(m)["hold"]), ("pending", iw.HOLD_LOCKED))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.deliver(m), "delivered")                        # free again: it goes out
        self.assertIsNone(self.row(m)["hold"])

    def test_held_while_the_owner_types(self):
        self.typing = "a draft in afc-abcdef01's input box (5 characters)"
        m = self.now_msg()
        self.assertEqual(self.deliver(m), "held")
        self.assertIn("a draft", self.row(m)["hold"])
        self.assertEqual(self.sent, [])

    def test_held_while_the_owner_holds_the_session(self):
        ka.preflight = lambda sid: (False, [f"{ka.RC_HELD} thread (pid [1])"], None)
        m = self.now_msg()
        self.assertEqual(self.deliver(m), "held")
        self.assertIn("the owner holds the session", self.row(m)["hold"])
        self.assertEqual(self.notified, [])
        self.assertFalse(failstop.paused()["paused"])                         # a hold is no error

    def test_held_at_a_usage_limit(self):
        at = datetime.now(UTC) - timedelta(minutes=5)
        self.write([tc.entry("assistant", at, uuid="lim", error="rate_limit",
                             message={"role": "assistant", "model": "<synthetic>",
                                      "content": [{"type": "text", "text": "You've hit your session limit · resets 11pm"}]})],
                   "a")
        m = self.now_msg()
        self.assertEqual(self.deliver(m), "held")
        self.assertIn("usage limit", self.row(m)["hold"])

    def test_held_at_a_usage_limit_despite_a_transcript_only_notice(self):
        """A notice written transcript-only (queueTranscriptOnly) after the limit notice starts no
        turn: still held at the limit; a real message after it lifts that hold."""
        at = datetime.now(UTC) - timedelta(minutes=5)
        lim = tc.entry("assistant", at, uuid="lim", error="rate_limit",
                       message={"role": "assistant", "model": "<synthetic>",
                                "content": [{"type": "text", "text": "You've hit your session limit · resets 11pm"}]})
        note = tc.entry("user", at + timedelta(minutes=1), uuid="n1", queueTranscriptOnly=True,
                        message={"role": "user", "content": "<task-notification>done</task-notification>"})
        self.write([lim, note], "a")
        m = self.now_msg()
        self.assertEqual(self.deliver(m), "held")
        self.assertIn("usage limit", self.row(m)["hold"])
        self.write([tc.owner(at + timedelta(minutes=2)), tc.assistant(at + timedelta(minutes=3))], "a")
        self.assertEqual(self.deliver(m), "delivered")                        # a real turn after it: free

    def test_held_until_the_next_window_start_then_an_error(self):
        """D-244: no 2 h limit; the hold lasts until the next session-window start (+ START_GRACE for
        that start to take it along); still pending then: an error, alerted, automation paused.
        A fixed clock: hold_since is store.now_iso() wall time, so a real clock made the gap to the
        next session start (and so this test) depend on the time of day it happened to run -
        anchored just after a window start on the 2026 DST fall-back night, which also proves
        hold_until spans the fold (D-031/D-148) rather than using a fixed UTC offset."""
        since = datetime(2026, 10, 24, 21, 5, tzinfo=UTC)      # 23:05 CEST: just after the window opens
        old_utcnow = store._utcnow
        store._utcnow = lambda: since
        self.addCleanup(setattr, store, "_utcnow", old_utcnow)
        self.typing = "the owner typed in a terminal attached to afc-abcdef01 1 min ago"
        m = self.now_msg()
        self.assertEqual(self.deliver(m, since), "held")
        self.assertEqual(store.parse_iso(self.row(m)["hold_since"]), since)
        deadline = schedule.next_session_start(since)
        self.assertEqual(deadline, datetime(2026, 10, 25, 2, 0, tzinfo=UTC))   # 03:00 CET: across the fold
        self.assertEqual(inbox.hold_until(self.row(m)), deadline)
        view = inbox.message_view(self.row(m))
        self.assertEqual(view["hold_until_berlin"], deadline.astimezone(inbox.BERLIN).strftime("%a %d.%m. %H:%M"))
        self.assertEqual(view["state"], "held")                              # D-246: the box's tooltip says until when
        self.assertEqual(view["tip"], f"Held: {self.typing} · goes out with the window start "
                                      f"{view['hold_until_berlin']} at the latest")
        for later in (since + timedelta(hours=3), deadline + iw.START_GRACE - timedelta(minutes=1)):
            self.assertEqual(self.deliver(m, later), "held")                  # no 2 h limit any more
        self.assertEqual(self.notified, [])
        self.assertEqual(self.deliver(m, deadline + iw.START_GRACE), "failed")
        r = self.row(m)
        self.assertEqual(r["status"], "error")
        self.assertIn("held past its window start", r["error"])
        self.assertIn("did not take it along", r["error"])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.notified, [self.stopped("inbox message held past its window start")])
        self.assertIn("inbox message held past its window start", failstop.paused(session=SID)["reason"])
        self.assertIsNone(inbox.message_view(r)["hold_until_berlin"])
        self.assertEqual(inbox.message_view(r)["state"], "error")
        self.assertTrue(inbox.message_view(r)["tip"].startswith("Failed "), inbox.message_view(r)["tip"])

    def test_a_hold_without_any_window_start_is_an_error(self):
        self.typing = "a draft in afc-abcdef01's input box (5 characters)"
        testenv.set_setting("window_days", {d: None for d in schedule.DAYS})
        m = self.now_msg()
        self.assertEqual(self.deliver(m), "failed")
        self.assertIn("without a window start", self.row(m)["error"])
        self.assertTrue(failstop.paused(session=SID)["paused"])

    def test_not_sent_again_after_a_start_took_it_along(self):
        m = self.now_msg()
        stale = self.row(m)                                                  # the pass read it as pending ...
        actions.perform(self.conn, "inbox.deliver", {"message_id": m["id"], "plan": "send-keys, with the start k"},
                        actor="keepalive", via="runner")                    # ... then a start sent it
        self.assertEqual(iw.deliver(self.conn, stale, datetime.now(UTC), verify=lambda *a: None), "gone")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.row(m)["status"], "delivered")

    def test_errors(self):
        """A refused preflight (not the owner), an unreadable pane, a failed send: an error on the
        message and an alert; nothing (more) is sent."""
        def unreadable(sid, now):
            raise RuntimeError("can't read afc-abcdef01's pane")
        cases = [("preflight", lambda: setattr(ka, "preflight", lambda sid: (False, ["host process info unavailable"], None)),
                  "preflight refused"),
                 ("pane", lambda: setattr(ka, "owner_typing", unreadable), "can't read"),
                 ("send", lambda: setattr(ka, "fire", lambda *a, **kw: (1, "", "send-keys to afc-abcdef01 failed")),
                  "rc=1")]
        for what, arrange, want in cases:
            with self.subTest(what):
                testenv.unpause()                                             # each one pauses (D-244)
                old = (ka.preflight, ka.owner_typing, ka.fire)
                arrange()
                try:
                    m = self.now_msg()
                    self.assertEqual(self.deliver(m), "failed")
                finally:
                    ka.preflight, ka.owner_typing, ka.fire = old
                r = self.row(m)
                self.assertEqual(r["status"], "error")
                self.assertIn(want, r["error"])
                self.assertEqual(self.notified[-1], self.stopped("inbox message not delivered"))
                self.assertTrue(failstop.paused(session=SID)["paused"])
        self.assertEqual(self.sent, [])

    def test_not_in_the_transcript_is_an_error(self):
        m = self.now_msg()
        ka.fire = lambda *a, **kw: (0, "sent-keys afc-abcdef01", "")          # typed, but nothing arrives
        now = datetime.now(UTC)
        self.assertEqual(iw.deliver(self.conn, self.row(m), now,
                                    verify=lambda mid, path, off, t: iw.store_verify(mid, path, off, t, timedelta(0))),
                         "delivered")
        self.assertEqual(iw.verify_tick(self.conn, now + timedelta(seconds=1)), {"failed": 1})   # past its deadline
        r = self.row(m)
        self.assertEqual(r["status"], "error")
        self.assertIn("not in its transcript", r["error"])
        self.assertTrue(failstop.paused(session=SID)["paused"])

    def test_verify_resumes_after_a_restart_and_ends_seen_or_failed_at_its_deadline(self):
        """§3.3/§3.4 (S7): the verification is a runner_state 'inbox' entry, not a thread: a
        restart (a fresh read of the same DB state, not an in-process thread) resumes it from the
        same path/offset/deadline and ends it seen or as an error at its deadline."""
        m = self.now_msg()
        now = datetime.now(UTC)
        offset = os.path.getsize(self.path)
        iw.store_verify(m["id"], self.path, offset, now, timeout=timedelta(seconds=30))
        self.assertTrue(iw.verify_pending(self.conn))
        entry = runner_state.load(iw.VERIFY_COMPONENT)["entries"][str(m["id"])]
        self.assertEqual((entry["msg"], entry["path"], entry["offset"]), (m["id"], self.path, offset))
        # "a restart": a fresh read of the same DB state finds the same entry and still waits
        self.assertEqual(iw.verify_tick(self.conn, now), {"pending": 1})           # before its deadline: not seen yet
        self.write([tc.assistant(now, text=inbox.marker(m["id"]))], "a")           # the session answers
        self.assertEqual(iw.verify_tick(self.conn, now), {"seen": 1})
        self.assertFalse(iw.verify_pending(self.conn))
        # the other path: still unseen at its deadline, after a restart (a fresh read of the entries)
        m2 = self.now_msg()
        actions.perform(self.conn, "inbox.deliver", {"message_id": m2["id"], "plan": "send-keys"},
                        actor=iw.ACTOR, via="runner")
        iw.store_verify(m2["id"], self.path, os.path.getsize(self.path), now, timeout=timedelta(seconds=1))
        self.assertTrue(iw.verify_pending(self.conn))
        self.assertEqual(iw.verify_tick(self.conn, now + timedelta(seconds=2)), {"failed": 1})
        r2 = self.row(m2)
        self.assertEqual(r2["status"], "error")
        self.assertIn("not in its transcript", r2["error"])
        self.assertFalse(iw.verify_pending(self.conn))

    def test_a_resumed_session_gets_the_rules_pointer(self):
        ka.preflight = lambda sid: (True, [], "resume")
        m = self.now_msg()
        self.assertEqual(self.deliver(m), "delivered")
        plan, msg = self.sent[0]
        self.assertEqual(plan, "resume")
        self.assertTrue(msg.startswith(inbox.marker(m["id"])))
        self.assertTrue(len(msg) > len(inbox.now_message(self.row(m), None)))   # + the standing rules / pointer

    def test_a_held_message_is_tried_again_by_the_next_pass(self):
        self.typing = "a dialog or menu is open on afc-abcdef01's pane"
        m = self.now_msg()
        self.assertEqual(iw.process(self.conn, verify=lambda *a: None), {"held": 1})
        self.typing = None
        self.assertEqual(iw.process(self.conn, verify=lambda *a: None), {"delivered": 1})
        self.assertEqual(self.row(m)["status"], "delivered")


# ---------------------------------------------------------------- the noted messages go along with the next message

class NotesInStarts(tc.Env):
    def setUp(self):
        super().setUp()
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("DELETE FROM inbox_messages")
            self.ids = []
            for text in ("Goal: a dark mode, later.", "FYI: the host reboots on Sunday."):
                m = actions.perform(conn, "inbox.post", {"text": text, "session_id": SID}, actor="owner", via="dashboard")
                actions.perform(conn, "inbox.triage", {"message_id": m["id"], "verdict": "note", "reason": "r"},
                                actor="runner:inbox", via="runner")
                self.ids.append(m["id"])
        finally:
            conn.close()

    def statuses(self):
        conn = store.connect()
        try:
            return [(store.get_inbox(conn, i)["status"], store.get_inbox(conn, i)["included_by"]) for i in self.ids]
        finally:
            conn.close()

    def test_the_next_start_lists_them_and_marks_them_included(self):
        key = "window-start-2026-10-07"
        at = tc.NIGHT + timedelta(days=1)
        ka.handle_fire(SID, {"uuid": key, "timestamp": at, "budget": "b", "headroom": 14.0, "start_at": at},
                       "window start, CONTINUE: test", ka.load_state(), tc.Armed())
        msg = self.sent[0][1]
        self.assertTrue(msg.startswith("[keep-alive] A new run starts"))
        self.assertIn(f'#{self.ids[0]} (', msg)
        self.assertIn('"Goal: a dark mode, later."', msg)
        self.assertIn('"FYI: the host reboots on Sunday."', msg)
        self.assertLess(msg.index("dark mode"), msg.index("reboots"))          # oldest first
        self.assertEqual(self.statuses(), [("included", key)] * 2)
        self.assertEqual(ka.load_state()["handled"][key]["inbox_notes"], self.ids)
        # the next start has nothing more to list
        self.sent.clear()
        ka.handle_fire(SID, {"uuid": key + "-s2", "timestamp": at, "budget": "b", "headroom": 14.0, "start_at": at},
                       "window start, CONTINUE: test", ka.load_state(), tc.Armed())
        self.assertNotIn("dark mode", self.sent[0][1])

    def test_a_dry_run_marks_nothing(self):
        at = tc.NIGHT + timedelta(days=1)
        ka.handle_fire(SID, {"uuid": "k-dry", "timestamp": at, "budget": "b", "start_at": at}, "test",
                       ka.load_state(), tc.DryRun())
        self.assertEqual(self.statuses(), [("noted", None)] * 2)

    def test_the_post_compaction_message_lists_them(self):
        d, rec = self.compact()
        self.assertEqual(rec["status"], "compacted")
        after = [m for p, m in self.sent if m.startswith(tc.AFTER)][0]
        self.assertIn('"Goal: a dark mode, later."', after)
        self.assertLess(after.index("dark mode"), after.index("No run is going on now"))
        self.assertEqual([s for s, _ in self.statuses()], ["included"] * 2)
        self.assertEqual(rec["inbox_notes"], self.ids)

    def test_a_long_note_is_cut_with_a_pointer(self):
        conn = store.connect()
        try:
            long = []
            for c in "xy":
                m = actions.perform(conn, "inbox.post", {"text": c * 3000, "session_id": SID}, actor="owner",
                                    via="dashboard")
                actions.perform(conn, "inbox.triage", {"message_id": m["id"], "verdict": "note", "reason": "r"},
                                actor="runner:inbox", via="runner")
                long.append(m["id"])
            text, ids = inbox.notes_insert(conn, SID)
        finally:
            conn.close()
        self.assertEqual(ids, self.ids + long[:1])                            # the second long one waits (NOTES_MAX)
        self.assertIn("1 more: python3 tasks.py inbox list", text)
        self.assertIn(f"full text: python3 tasks.py inbox show {long[0]}", text)
        self.assertNotIn("x" * 1501, text)

    def test_notes_get_only_the_room_the_line_has_left(self):
        # after a /clear the hand-off takes most of the tmux line: notes that do not fit wait, never dropped unsaid
        conn = store.connect()
        try:
            full, ids = inbox.notes_insert(conn, SID)
            room = len(full.encode()) - 1                                   # one byte too little for all of them
            text, some = inbox.notes_insert(conn, SID, room)
            self.assertLessEqual(len(text.encode()), room)
            self.assertLess(len(some), len(ids))
            self.assertIn(f"more: python3 tasks.py inbox list", text)
            none, no_ids = inbox.notes_insert(conn, SID, 200)               # not even one fits: a pointer, no ids
            self.assertEqual(no_ids, [])
            self.assertIn("did not fit this line and wait for the next message", none)
            self.assertLessEqual(len(none.encode()), 200)
            self.assertEqual(inbox.notes_insert(conn, SID, 10), (None, []))  # no room even for the pointer
            self.assertEqual(inbox.notes_insert(conn, SID, 10**6), (full, ids))
        finally:
            conn.close()


# ---------------------------------------------------------------- held "now" messages go along with the next start (D-244)

class HeldInStarts(tc.Env):
    KEY = "window-start-2026-10-07"

    def setUp(self):
        super().setUp()
        conn = store.connect()
        try:
            with store.transaction(conn):
                conn.execute("DELETE FROM inbox_messages")
            self.held = self.msg(conn, "Why did the 04:00 run stop?\nPlease check.", "now")
            actions.perform(conn, "inbox.hold", {"message_id": self.held, "reason": "the owner holds the session (x)"},
                            actor="runner:inbox", via="runner")
            self.noted = self.msg(conn, "FYI: the host reboots on Sunday.", "note")
        finally:
            conn.close()

    def msg(self, conn, text, verdict):
        m = actions.perform(conn, "inbox.post", {"text": text, "session_id": SID}, actor="owner", via="dashboard")
        actions.perform(conn, "inbox.triage", {"message_id": m["id"], "verdict": verdict, "reason": "r"},
                        actor="runner:inbox", via="runner")
        return m["id"]

    def row(self, mid):
        conn = store.connect()
        try:
            return store.get_inbox(conn, mid)
        finally:
            conn.close()

    def start(self, args=None, key=KEY):
        at = tc.NIGHT + timedelta(days=1)
        return ka.handle_fire(SID, {"uuid": key, "timestamp": at, "budget": "b", "headroom": 14.0, "start_at": at},
                              "window start, CONTINUE: test", ka.load_state(), args or tc.Armed())

    def test_the_start_takes_it_along_marked_as_needing_an_answer(self):
        self.start()
        msg = self.sent[0][1]
        self.assertTrue(msg.startswith("[keep-alive] A new run starts"))
        self.assertEqual((self.fire_kw[0]["driver"], self.fire_kw[0]["prompt"]), ("auto", "continue"))   # S2: a start
        self.assertIn(f'{inbox.marker(self.held)} (', msg)
        self.assertIn('"Why did the 04:00 run stop? ⏎ Please check."', msg)
        self.assertIn('python3 tasks.py inbox reply <id> "<your answer>"', msg)
        self.assertIn('"FYI: the host reboots on Sunday."', msg)
        self.assertLess(msg.index(inbox.marker(self.held)), msg.index("reboots"))   # held first, then the notes
        r = self.row(self.held)
        self.assertEqual((r["status"], r["delivered_via"], r["hold"]),
                         ("delivered", f"send-keys, with the start {self.KEY}", None))
        self.assertEqual(self.row(self.noted)["status"], "included")
        rec = ka.load_state()["handled"][self.KEY]
        self.assertEqual((rec["inbox_now"], rec.get("inbox_unseen")), ([self.held], None))
        self.assertEqual(self.alerts, [])
        self.assertFalse(failstop.paused()["paused"])
        self.sent.clear()                                                    # the next start: nothing more
        self.start(key=self.KEY + "-s2")
        self.assertNotIn(inbox.marker(self.held), self.sent[0][1])

    def test_not_in_the_transcript_is_an_error(self):
        def fire(sid, cwd, message, plan, new=False, **kw):                 # a reply, but the message never shows
            self.sent.append((plan, message))
            self.write([tc.assistant(datetime.now(UTC))], "a")
            return 0, "sent-keys afc-abcdef01", ""
        ka.fire = fire
        self.start()
        r = self.row(self.held)
        self.assertEqual(r["status"], "error")
        self.assertIn("not in the session's transcript", r["error"])
        self.assertEqual(ka.load_state()["handled"][self.KEY]["inbox_unseen"], [self.held])
        self.assertTrue(any("not in its transcript" in a for a in self.alerts))
        self.assertTrue(failstop.paused(session=SID)["paused"])

    def test_not_in_the_transcript_pauses_only_its_project(self):
        """D-244: the keep-alive's inbox helpers pause the project of the session (PA), not all."""
        conn = store.connect()
        try:
            store.update_project(conn, "notes-" + os.path.basename(os.path.normpath(self.tmp.name)),
                                 manager_session="")                                # ... SID manages PA only
        finally:
            conn.close()
        self.addCleanup(testenv.managed_project("PA", SID))
        def fire(sid, cwd, message, plan, new=False, **kw):
            self.sent.append((plan, message))
            self.write([tc.assistant(datetime.now(UTC))], "a")
            return 0, "sent-keys afc-abcdef01", ""
        ka.fire = fire
        self.start()
        self.assertEqual(self.row(self.held)["status"], "error")
        p = failstop.paused(session=SID)
        self.assertEqual((p["paused"], p["scope"], p["project"]), (True, "project", "PA"), p)
        self.assertIn("not in its transcript", p["reason"])
        self.assertFalse(failstop.paused()["paused"])

    def test_a_failed_send_leaves_it_held(self):
        ka.fire = lambda *a, **kw: (self.sent.append(a[2:4]), (1, "", "send-keys failed"))[1]
        self.start()
        r = self.row(self.held)
        self.assertEqual((r["status"], r["hold"] is not None), ("pending", True))   # the worker's deadline decides

    def test_a_dry_run_marks_nothing(self):
        self.start(tc.DryRun())
        self.assertEqual(self.row(self.held)["status"], "pending")

    def test_insert_cuts_long_texts_but_takes_all(self):
        conn = store.connect()
        try:
            long = [self.msg(conn, c * 2000, "now") for c in "xyz"]
            text, ids = inbox.held_insert(conn, SID)
        finally:
            conn.close()
        self.assertEqual(ids, [self.held] + long)                            # every one owes an answer
        self.assertIn(f"full text: python3 tasks.py inbox show {long[0]}", text)
        self.assertNotIn("x" * 1501, text)
        self.assertIn(f"{inbox.marker(long[2])} (", text)
        self.assertIn(f"its text: python3 tasks.py inbox show {long[2]}", text)   # past HELD_MAX: the id only
        self.assertNotIn("z" * 10, text)


class View(DB):
    def at(self, m, created, **more):
        with store.transaction(self.conn):
            self.conn.execute("UPDATE inbox_messages SET created_at=? WHERE id=?", (store.iso(created), m["id"]))
            for k, v in more.items():
                self.conn.execute(f"UPDATE inbox_messages SET {k}=? WHERE id=?", (store.iso(v) if isinstance(v, datetime) else v, m["id"]))

    def test_thread_and_reset(self):
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        old, a, b = self.post("old"), self.post("q1"), self.post("q2")
        self.at(old, now - timedelta(hours=12), status="answered", answer="a0", answered_at=now - timedelta(hours=12))
        self.at(a, now - timedelta(hours=4), status="answered", answered_at=now - timedelta(hours=3))
        self.at(b, now - timedelta(minutes=10), status="delivered")
        v = inbox.view(self.conn, now)
        self.assertEqual([m["text"] for m in v["messages"]], ["q2"])         # on its way: the box; answered ones are cards
        self.assertEqual([(t["id"], t["collapsed"]) for t in v["threads"]], [(old["id"], True), (a["id"], False)])
        self.assertEqual(v["reset_hours"], 5.0)
        self.assertEqual([m["text"] for m in inbox.view(self.conn, now + timedelta(hours=6))["messages"]],
                         ["q2"])                                              # still waiting for its reply (D-378): in view
        self.assertEqual([t["collapsed"] for t in inbox.view(self.conn, now + timedelta(hours=6))["threads"]], [True] * 2)
        testenv.set_setting("ui_chat_reset_hours", 24)
        v = inbox.view(self.conn, now)
        self.assertEqual((len(v["messages"]), [t["collapsed"] for t in v["threads"]]), (1, [False, False]))

    def test_each_state_has_its_mark_and_tooltip(self):
        """D-246: the box shows a mark per message, its tooltip says the rest (no labels on the page)."""
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        at = now - timedelta(minutes=5)
        ms = [self.post(t) for t in ("sorting", "sending", "delivered", "noted", "failed")]
        self.at(ms[1], at, verdict="now")
        self.at(ms[2], at, verdict="now", status="delivered", delivered_at=at)
        self.at(ms[3], at, verdict="note", status="noted", triaged_at=at)
        self.at(ms[4], at, status="error", error="Haiku timed out", error_at=at)
        self.at(ms[0], at)
        v = inbox.view(self.conn, now)
        when = at.astimezone(inbox.BERLIN).strftime("%a %d.%m. %H:%M")
        self.assertEqual([(x["text"], x["state"], x["tip"]) for x in v["messages"]], [
            ("sorting", "sorting", f"Sent {when} · sorting"),
            ("sending", "sending", f"Passing it on to the task-manager · sent {when}"),
            ("delivered", "delivered", f"Delivered {when} · waiting for the answer"),
            ("noted", "noted", f"Saved for the next session · {when} · waiting for the task-manager's reply"),
            ("failed", "error", f"Failed {when}: Haiku timed out")])
        self.assertEqual((v["busy"], v["chat"]), (True, False))

    def test_waiting_messages_are_flagged_yellow(self):
        """D-378: a message still waiting for the task-manager's reply (sorting, sending, held, delivered, noted) is
        `waiting`; an answered one, a failed one and one included long ago are not; an included one waits within the
        reset (it is only in view in a card)."""
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        at = now - timedelta(minutes=5)
        ms = [self.post(t) for t in ("sorting", "sending", "delivered", "noted", "failed", "answered")]
        self.at(ms[1], at, verdict="now")
        self.at(ms[2], at, verdict="now", status="delivered", delivered_at=at)
        self.at(ms[3], at, verdict="note", status="noted", triaged_at=at)
        self.at(ms[4], at, status="error", error="Haiku timed out", error_at=at)
        self.at(ms[0], at)
        self.at(ms[5], at, status="answered", answer="a", answered_at=at)
        v = inbox.view(self.conn, now)
        self.assertEqual([(x["text"], x["waiting"]) for x in v["messages"]],
                         [("sorting", True), ("sending", True), ("delivered", True), ("noted", True), ("failed", False)])
        self.assertEqual([r["waiting"] for t in v["threads"] for r in t["rows"]], [False])
        self.assertFalse(v["threads"][0]["waiting"])
        inc = dict(self.row(ms[3]["id"]), status="included", included_at=store.iso(at), answered_at=None)
        reset = timedelta(hours=5)
        self.assertTrue(inbox.waiting(inc, now, reset))
        self.assertFalse(inbox.waiting(inc, now + timedelta(hours=6), reset))
        self.assertFalse(inbox.waiting(inc))                                   # no reset given: not counted

    def test_a_follow_up_to_a_waiting_message_makes_it_a_card(self):
        """D-377: the owner adds to a message that has no reply yet; the message and its follow-up are one card (the
        message is not also a loose one), both waiting (yellow), no Dismiss until it was answered; a reply to the
        follow-up answers the thread, first message included (D-377)."""
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        m, other = self.post("noted one"), self.post("other noted")
        for x in (m, other):
            self.at(x, now - timedelta(minutes=30), verdict="note", status="noted", triaged_at=now - timedelta(minutes=30))
        v = inbox.view(self.conn, now)
        self.assertEqual([(x["id"], x["waiting"]) for x in v["messages"]], [(m["id"], True), (other["id"], True)])
        f = actions.perform(self.conn, "inbox.post", {"text": "one more thing", "parent": m["id"]}, actor="owner", via="dashboard")
        self.at(f, now - timedelta(minutes=10), verdict="note", status="noted", triaged_at=now - timedelta(minutes=10))
        v = inbox.view(self.conn, now)
        self.assertEqual([x["id"] for x in v["messages"]], [other["id"]])      # m is a card now, not also a loose message
        (t,) = v["threads"]
        self.assertEqual((t["id"], [(r["id"], r["waiting"]) for r in t["rows"]], t["waiting"], t["answered"],
                          t["needs_input"]), (m["id"], [(m["id"], True), (f["id"], True)], True, False, False))
        with self.assertRaises(store.InvalidTransition):                       # nothing to dismiss before a reply
            actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.run_("inbox.reply", message_id=f["id"], answer="Got the second.")
        # D-377: the reply on the follow-up answers the thread: the first message no longer waits, the card is dismissable
        (t,) = inbox.view(self.conn, now)["threads"]
        self.assertEqual([(r["id"], r["waiting"], r["state"]) for r in t["rows"]],
                         [(m["id"], False, "answered"), (f["id"], False, "answered")])
        self.assertEqual((t["waiting"], t["answered"], t["needs_input"]), (False, True, False))
        actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual(inbox.view(self.conn, now)["threads"], [])

    def test_a_reply_on_the_follow_up_alone_answers_the_thread(self):
        """D-377: the task-manager answers the follow-up it was sent, not the first message: that reply answers the
        earlier messages too (no yellow, Dismiss, a later follow-up's header follows a reply), a dismissed thread is
        a past item and comes back with a follow-up; a follow-up posted after the reply is still waiting."""
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        m = self.post("delivered one")
        self.at(m, now - timedelta(minutes=30), verdict="now", status="delivered", delivered_at=now - timedelta(minutes=30))
        f = actions.perform(self.conn, "inbox.post", {"text": "plus this", "parent": m["id"]}, actor="owner", via="dashboard")
        self.assertIn("not answered yet", inbox.question_about(self.conn, f))
        self.run_("inbox.reply", message_id=f["id"], answer="Both noted.")
        self.assertEqual(store.inbox_thread_answered(self.conn, m["id"]), True)
        time.sleep(0.01)
        g = actions.perform(self.conn, "inbox.post", {"text": "and then", "parent": m["id"]}, actor="owner", via="dashboard")
        self.assertIn("follow-up to your reply", inbox.question_about(self.conn, g))
        (t,) = inbox.view(self.conn)["threads"]
        self.assertEqual([(r["id"], r["waiting"]) for r in t["rows"]], [(m["id"], False), (f["id"], False), (g["id"], True)])
        self.run_("inbox.reply", message_id=g["id"], answer="Done.")
        actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual(inbox.view(self.conn)["threads"], [])
        self.assertEqual([[x["id"] for x in th] for th in store.inbox_past_threads(self.conn)], [[m["id"], f["id"], g["id"]]])
        time.sleep(0.01)
        h = actions.perform(self.conn, "inbox.post", {"text": "once more", "parent": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual([[x["id"] for x in th] for th in store.inbox_threads(self.conn)], [[m["id"], f["id"], g["id"], h["id"]]])
        self.assertEqual(store.inbox_past_threads(self.conn), [])

    def test_a_reply_on_the_first_message_does_not_cover_a_noted_follow_up(self):
        """D-378: the task-manager replies to the first (delivered) message; the follow-up written before the reply but
        only noted, never seen, still waits (yellow, noted), the thread is answered (the first message has a reply)."""
        m = self.post("delivered one")
        self.at(m, datetime.now(UTC) - timedelta(minutes=30), verdict="now", status="delivered",
                delivered_at=datetime.now(UTC) - timedelta(minutes=30))
        f = actions.perform(self.conn, "inbox.post", {"text": "plus this", "parent": m["id"]}, actor="owner", via="dashboard")
        self.at(f, datetime.now(UTC), verdict="note", status="noted", triaged_at=datetime.now(UTC))
        time.sleep(0.01)
        self.run_("inbox.reply", message_id=m["id"], answer="Done with the first.")
        (t,) = inbox.view(self.conn)["threads"]
        self.assertEqual([(r["id"], r["state"], r["waiting"]) for r in t["rows"]],
                         [(m["id"], "answered", False), (f["id"], "noted", True)])
        self.assertEqual((t["waiting"], t["answered"]), (True, True))

    def test_a_failed_first_message_with_an_answered_follow_up_can_be_dismissed(self):
        m = self.post("first")
        f = actions.perform(self.conn, "inbox.post", {"text": "second", "parent": m["id"]}, actor="owner", via="dashboard")
        self.at(m, datetime.now(UTC) - timedelta(minutes=30), status="error", error="boom", error_at=store.now_iso())
        self.run_("inbox.reply", message_id=f["id"], answer="Both.")
        (t,) = inbox.view(self.conn)["threads"]
        self.assertTrue(t["answered"])
        actions.perform(self.conn, "inbox.dismiss", {"message_id": m["id"]}, actor="owner", via="dashboard")
        self.assertEqual(inbox.view(self.conn)["threads"], [])

    def test_a_needs_input_reply_on_the_follow_up_alone_goes_to_needs_input(self):
        """D-377: same for "Needs your input": the card is there with Dismiss available (answered)."""
        m = self.post("first")
        f = actions.perform(self.conn, "inbox.post", {"text": "second", "parent": m["id"]}, actor="owner", via="dashboard")
        self.run_("inbox.reply", message_id=f["id"], answer="Which one?", needs_input=True)
        (t,) = inbox.view(self.conn)["threads"]
        self.assertEqual((t["needs_input"], t["answered"], t["waiting"]), (True, True, False))

    def test_a_delivered_message_without_a_reply_stays_in_view(self):
        """D-378: a delivered message still waits for its reply: yellow, in view however long ago, not only
        within ui_chat_reset_hours; an answered one older than that goes (it is a card)."""
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        d = self.post("delivered long ago")
        self.at(d, now - timedelta(hours=30), verdict="now", status="delivered", delivered_at=now - timedelta(hours=30))
        v = inbox.view(self.conn, now)
        self.assertEqual([(x["id"], x["state"], x["waiting"]) for x in v["messages"]], [(d["id"], "delivered", True)])

    def test_an_answer_makes_it_a_card_that_collapses_after_the_reset(self):
        """D-324 (D-246/D-178): a passed-on message's answer turns it into a thread card in the message area; it
        collapses after ui_chat_reset_hours of quiet and stays until dismissed."""
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        a, b = self.post("q1"), self.post("q2")
        self.at(a, now - timedelta(hours=2), verdict="now", status="answered", answer="a1", answered_at=now - timedelta(hours=1))
        self.at(b, now - timedelta(minutes=1), verdict="now", status="delivered", delivered_at=now - timedelta(minutes=1))
        v = inbox.view(self.conn, now)
        self.assertEqual([(x["text"], x["state"]) for x in v["messages"]], [("q2", "delivered")])
        self.assertEqual([(t["id"], t["needs_input"], t["collapsed"], [(r["text"], r["answer"]) for r in t["rows"]])
                          for t in v["threads"]], [(a["id"], False, False, [("q1", "a1")])])
        self.assertEqual((v["chat"], v["busy"]), (True, True))
        self.at(b, now - timedelta(minutes=1), status="answered", answer="a2", answered_at=now)
        v = inbox.view(self.conn, now + timedelta(hours=5, minutes=1))
        self.assertEqual((v["messages"], v["chat"], v["busy"]), ([], True, False))
        self.assertEqual([t["collapsed"] for t in v["threads"]], [True, True])

    def test_a_noted_message_stays_until_it_is_included(self):
        """D-248: a noted message waits in the box (whatever the chat's reset) and clears once a
        message to the task-manager took it along; answered later, it shows in the chat."""
        now = datetime.now(UTC)
        n, q = self.post("note it"), self.post("q")
        self.at(n, now - timedelta(hours=9), verdict="note", status="noted", triaged_at=now - timedelta(hours=9))
        self.at(q, now - timedelta(hours=20), verdict="now", status="answered", answer="a", answered_at=now - timedelta(hours=19))
        v = inbox.view(self.conn, now)
        self.assertEqual([(x["text"], x["state"]) for x in v["messages"]], [("note it", "noted")])   # a noted one: current behaviour
        self.assertEqual([(t["id"], t["collapsed"]) for t in v["threads"]], [(q["id"], True)])      # a card, collapsed
        self.assertEqual((v["chat"], v["busy"]), (True, False))
        self.run_("inbox.include", message_ids=[n["id"]], by="start")
        self.assertEqual(inbox.view(self.conn, now)["messages"], [])
        actions.perform(self.conn, "inbox.reply", {"message_id": n["id"], "answer": "done"}, actor="cli", via="cli")
        v = inbox.view(self.conn)                                             # its answer is the latest activity
        self.assertEqual(v["messages"], [])
        self.assertEqual([[(r["text"], r["answer"]) for r in t["rows"]] for t in v["threads"]],
                         [[("q", "a")], [("note it", "done")]])

    def test_errors_stay_in_view(self):
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        m = self.post("failed one")
        self.at(m, now - timedelta(days=2), status="error", error="Haiku timed out", error_at=now - timedelta(days=2))
        v = inbox.view(self.conn, now)
        self.assertEqual([(x["text"], x["status"], x["error"]) for x in v["messages"]],
                         [("failed one", "error", "Haiku timed out")])

    def test_a_thread_shows_once_where_its_latest_reply_puts_it(self):
        """D-324: a thread whose latest reply needs input sits under needs-input (whatever its age), every other
        one in the message area, collapsed after the reset; none is in both, none is a loose message."""
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        a, b, c = self.post("q1"), self.post("q2"), self.post("q3")
        for m in (a, b, c):
            self.at(m, now - timedelta(hours=30), verdict="now")
        self.run_("inbox.reply", message_id=a["id"], answer="plain")
        self.run_("inbox.reply", message_id=b["id"], answer="which?", needs_input=True)
        self.run_("inbox.reply", message_id=c["id"], answer="which?", needs_input=True)
        for m in (a, b, c):
            self.at(m, now - timedelta(hours=30), answered_at=now - timedelta(hours=29))
        # c: the owner answered in its card after the reply, so it no longer waits for them
        f = actions.perform(self.conn, "inbox.post", {"text": "the second", "parent": c["id"]}, actor="owner", via="dashboard")
        self.at(f, now - timedelta(hours=28), verdict="now", status="delivered", delivered_at=now - timedelta(hours=28))
        v = inbox.view(self.conn, now)
        by = {t["id"]: t for t in v["threads"]}
        self.assertEqual({k: (t["needs_input"], t["collapsed"]) for k, t in by.items()},
                         {a["id"]: (False, True), b["id"]: (True, False), c["id"]: (False, True)})
        self.assertEqual([r["text"] for r in by[c["id"]]["rows"]], ["q3", "the second"])
        self.assertEqual(by[c["id"]]["rows"][1]["state"], "delivered")
        self.assertEqual(v["messages"], [])                                   # the follow-up is not a loose message
        ids = [r["id"] for t in v["threads"] for r in t["rows"]]
        self.assertEqual(len(ids), len(set(ids)))                             # no message twice
        self.assertTrue(v["busy"])                                            # the follow-up is on its way
        self.run_("inbox.reply", message_id=f["id"], answer="ok?", needs_input=True)   # a new reply asks again
        self.assertTrue({t["id"]: t["needs_input"] for t in inbox.view(self.conn, now)["threads"]}[c["id"]])

    def test_old_answered_threads_still_render(self):
        """D-324: a thread answered before the flag existed (needs_input 0, no parent) is a plain card."""
        m = self.post("old question")
        self.conn.execute("UPDATE inbox_messages SET status='answered', answer='old answer', answered_at=?, "
                          "needs_input=0, parent_id=NULL WHERE id=?", (store.now_iso(), m["id"]))
        self.conn.commit()
        v = inbox.view(self.conn)
        self.assertEqual([(t["id"], t["needs_input"], t["collapsed"], t["rows"][0]["answer"]) for t in v["threads"]],
                         [(m["id"], False, False, "old answer")])
        self.assertEqual(v["messages"], [])

    def test_cards_are_capped_needs_input_never(self):
        now = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
        ms = [self.post(f"q{i}") for i in range(inbox.CARDS_MAX + 3)]
        for i, m in enumerate(ms):
            self.run_("inbox.reply", message_id=m["id"], answer="a", needs_input=(i == 0))
            self.at(m, now - timedelta(hours=1), answered_at=now - timedelta(minutes=60 - i))
        v = inbox.view(self.conn, now)
        self.assertEqual((len(v["threads"]), v["older"]), (inbox.CARDS_MAX + 1, 2))   # the needs-input one is extra
        self.assertTrue(v["threads"][0]["needs_input"] and v["threads"][0]["id"] == ms[0]["id"])

    def test_summary_has_no_texts(self):
        self.post("secret plans")
        s = inbox.summary(self.conn)
        self.assertEqual((s["waiting"], s["errors"]), (1, 0))
        self.assertNotIn("secret plans", json.dumps(s))

    def test_rate_limit(self):
        self.assertTrue(inbox.rate_ok(self.conn))
        for i in range(inbox.RATE_MAX):
            self.post(f"m{i}")
        self.assertFalse(inbox.rate_ok(self.conn))
        self.assertTrue(inbox.rate_ok(self.conn, datetime.now(UTC) + timedelta(hours=1, minutes=1)))


# ---------------------------------------------------------------- the endpoint

class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path_ = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.path_)


class Served(DB):
    """The web service on a temp socket."""
    KEY = "k" * 40

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.keyfile = os.path.join(self.tmp.name, "quickview.key")
        with open(self.keyfile, "w") as fh:
            fh.write(self.KEY + "\n")
        self.sock = os.path.join(self.tmp.name, "api", "inbox.sock")
        self.wake = threading.Event()
        self.srv = web.bind(self.sock, self.keyfile, self.wake)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        super().tearDown()

    def call(self, method, path="/afclaude/api/inbox", body=None, key=KEY, ctype="application/json", raw=None):
        c = UnixHTTP(self.sock)
        headers = {}
        if key is not None:
            headers["X-AFClaude-Key"] = key
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            headers["Content-Type"] = ctype
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        out = (r.status, json.loads(r.read() or b"null"))
        c.close()
        return out



class Endpoint(Served):
    def test_socket_mode(self):
        self.assertEqual(os.stat(self.sock).st_mode & 0o777, 0o666)
        self.assertEqual(os.stat(os.path.dirname(self.sock)).st_mode & 0o777, 0o755)

    def test_a_post_without_the_key_is_answered_before_its_body_is_waited_for(self):
        """Review k4a L1: Content-Length 100 and no body must not hold a coroutine for an unauthenticated caller."""
        import socket as _socket
        c = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        c.settimeout(10)
        c.connect(self.sock)
        c.sendall(b"POST /afclaude/api/inbox HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                  b"Content-Length: 100\r\n\r\n")
        self.assertIn(b" 401 ", c.recv(4096).split(b"\r\n")[0] + b" ")
        c.close()

    def test_key_check(self):
        for key in (None, "", "wrong", self.KEY[:-1], self.KEY + "x"):
            with self.subTest(key=key):
                self.assertEqual(self.call("POST", body={"text": "hi"}, key=key)[0], 401)
                self.assertEqual(self.call("GET", key=key)[0], 401)
        self.assertEqual(store.list_inbox(self.conn), [])
        self.assertFalse(self.wake.is_set())

    def test_no_key_file_refuses_everything(self):
        os.unlink(self.keyfile)
        self.assertEqual(self.call("POST", body={"text": "hi"}, key="")[0], 503)
        self.assertEqual(self.call("GET")[0], 503)
        self.assertEqual(store.list_inbox(self.conn), [])

    def test_post_get_retry(self):
        st, m = self.call("POST", body={"text": "Line 1\nLine 2"})
        self.assertEqual((st, m["status"], m["text"]), (201, "pending", "Line 1\nLine 2"))
        self.assertTrue(self.wake.is_set())
        row = store.get_inbox(self.conn, m["id"])
        self.assertEqual((row["created_by"], row["session_id"]), ("owner", store.manager_sessions(self.conn)[0]["session"]))
        self.assertEqual(store.audit_log(self.conn, 1, "inbox", m["id"])[0]["via"], "dashboard")
        st, v = self.call("GET")
        self.assertEqual((st, [x["id"] for x in v["messages"]], v["max_chars"]), (200, [m["id"]], store.INBOX_TEXT_MAX))
        self.assertEqual(self.call("POST", f"/afclaude/api/inbox/{m['id']}/retry", {})[0], 409)   # not failed
        self.run_("inbox.fail", message_id=m["id"], error="x")
        st, r = self.call("POST", f"/afclaude/api/inbox/{m['id']}/retry", {})
        self.assertEqual((st, r["status"]), (200, "pending"))
        self.assertEqual(self.call("POST", "/afclaude/api/inbox/999/retry", {})[0], 404)

    def test_threads_and_dismiss(self):
        """D-304: GET lists every answered, undismissed thread, however old; POST .../dismiss removes it."""
        a, b, c = self.post("q1"), self.post("q2"), self.post("q3")
        for m in (a, b):
            self.run_("inbox.reply", message_id=m["id"], answer=f"a{m['id']}")
        self.conn.execute("UPDATE inbox_messages SET created_at='2026-01-01T00:00:00Z', "
                          "answered_at='2026-01-01T01:00:00Z' WHERE id=?", (a["id"],))   # long out of the chat
        self.conn.commit()
        st, v = self.call("GET")
        self.assertEqual([(t["id"], t["rows"][0]["text"], t["rows"][0]["answer"]) for t in v["threads"]],
                         [(a["id"], "q1", f"a{a['id']}"), (b["id"], "q2", f"a{b['id']}")])
        self.assertNotIn(a["id"], [x["id"] for x in v["messages"]])
        self.wake.clear()
        st, r = self.call("POST", f"/afclaude/api/inbox/{a['id']}/dismiss", {})
        self.assertEqual((st, r["id"]), (200, a["id"]))
        self.assertFalse(self.wake.is_set())                                  # nothing for the worker
        self.assertEqual(store.audit_log(self.conn, 1, "inbox", a["id"])[0]["via"], "dashboard")
        self.assertEqual([t["id"] for t in self.call("GET")[1]["threads"]], [b["id"]])
        self.assertEqual(self.call("POST", f"/afclaude/api/inbox/{a['id']}/dismiss", {})[0], 409)
        self.assertEqual(self.call("POST", f"/afclaude/api/inbox/{c['id']}/dismiss", {})[0], 409)   # unanswered
        self.assertEqual(self.call("POST", f"/afclaude/api/inbox/{b['id']}/dismiss", {}, key="wrong")[0], 401)
        self.assertEqual(self.call("GET", f"/afclaude/api/inbox/{b['id']}/dismiss")[0], 405)

    def test_dismiss_with_the_replies_the_card_showed(self):
        """POST .../dismiss {"seen": n}: a stale card keeps the thread (200, "kept"), other fields are a 400."""
        a = self.post("q1")
        self.run_("inbox.reply", message_id=a["id"], answer="one")
        self.run_("inbox.reply", message_id=a["id"], answer="two")
        path = f"/afclaude/api/inbox/{a['id']}/dismiss"
        for body in ({"nope": 1}, {"seen": 2, "nope": 1}, {"seen": "2"}, {"seen": -1}):
            self.assertEqual(self.call("POST", path, body)[0], 400, body)
        st, r = self.call("POST", path, {"seen": 1})
        self.assertEqual((st, r["id"], r["kept"], len(r["replies"])), (200, a["id"], True, 2))
        self.assertEqual([t["id"] for t in self.call("GET")[1]["threads"]], [a["id"]])
        st, r = self.call("POST", path, {"seen": 2})
        self.assertEqual((st, "kept" in r), (200, False))
        self.assertEqual(self.call("GET")[1]["threads"], [])

    def test_follow_up_from_a_card(self):
        """D-324: POST {"text", "parent"} posts a follow-up in the thread (pending, woken); a thread's follow-up shows in
        its card, not as a message; a failed parent is a 409, an unknown one 404, an extra field a 400."""
        m = self.post("q1")
        self.run_("inbox.fail", message_id=m["id"], error="boom")
        self.assertEqual(self.call("POST", body={"text": "more", "parent": m["id"]})[0], 409)   # failed: retry it first
        self.call("POST", path=f"/afclaude/api/inbox/{m['id']}/retry", body={})
        self.run_("inbox.reply", message_id=m["id"], answer="which?", needs_input=True)
        st, v = self.call("GET")
        self.assertEqual([(t["id"], t["needs_input"]) for t in v["threads"]], [(m["id"], True)])
        self.wake.clear()
        st, f = self.call("POST", body={"text": "the second", "parent": m["id"]})
        self.assertEqual((st, f["parent"], f["status"]), (201, m["id"], "pending"))
        self.assertTrue(self.wake.is_set())
        st, v = self.call("GET")
        self.assertEqual(v["messages"], [])
        self.assertEqual([(t["needs_input"], [r["text"] for r in t["rows"]]) for t in v["threads"]],
                         [(False, ["q1", "the second"])])
        self.assertEqual(self.call("POST", body={"text": "x", "parent": 999})[0], 404)
        self.assertEqual(self.call("POST", body={"text": "x", "parents": 1})[0], 400)
        self.assertEqual(store.audit_log(self.conn, 1, "inbox", f["id"])[0]["via"], "dashboard")

    def test_follow_up_to_a_waiting_message(self):
        """D-377: POST {"text", "parent"} under a message that has no reply yet is accepted (pending, woken) and the
        GET shows one card with both messages, yellow while they wait (D-378)."""
        m = self.post("q1")
        self.run_("inbox.triage", message_id=m["id"], verdict="note", reason="r")
        st, v = self.call("GET")
        self.assertEqual([(x["id"], x["waiting"]) for x in v["messages"]], [(m["id"], True)])
        self.wake.clear()
        st, f = self.call("POST", body={"text": "and more", "parent": m["id"]})
        self.assertEqual((st, f["parent"], f["waiting"]), (201, m["id"], True))
        self.assertTrue(self.wake.is_set())
        st, v = self.call("GET")
        self.assertEqual(v["messages"], [])
        self.assertEqual([(t["answered"], t["waiting"], [r["text"] for r in t["rows"]]) for t in v["threads"]],
                         [(False, True, ["q1", "and more"])])

    def test_notices_and_dismiss(self):
        """D-306: GET lists the shown notices; POST .../notice/<id>/dismiss runs notice.dismiss (owner, audited)."""
        with store.transaction(self.conn):
            self.conn.execute("DELETE FROM notices")
        n = actions.perform(self.conn, "notice.post", {"title": "Review ready", "text": "the summary"},
                            actor="cli", via="cli")
        st, v = self.call("GET")
        self.assertEqual([(x["id"], x["title"], x["text"]) for x in v["notices"]], [(n["id"], "Review ready", "the summary")])
        self.assertEqual(self.call("GET", f"/afclaude/api/inbox/notice/{n['id']}/dismiss")[0], 405)
        self.assertEqual(self.call("POST", f"/afclaude/api/inbox/notice/{n['id']}/dismiss", {}, key="wrong")[0], 401)
        st, r = self.call("POST", f"/afclaude/api/inbox/notice/{n['id']}/dismiss", {})
        self.assertEqual((st, r["id"]), (200, n["id"]))
        audit = store.audit_log(self.conn, 1, "notice", n["id"])[0]
        self.assertEqual((audit["action"], audit["actor"], audit["via"]), ("notice.dismiss", "owner", "dashboard"))
        self.assertEqual(self.call("GET")[1]["notices"], [])
        self.assertEqual(self.call("POST", f"/afclaude/api/inbox/notice/{n['id']}/dismiss", {})[0], 409)
        self.assertEqual(self.call("POST", "/afclaude/api/inbox/notice/999/dismiss", {})[0], 404)

    def test_request_checks(self):
        self.assertEqual(self.call("POST", raw=b"text=hi", ctype="application/x-www-form-urlencoded")[0], 415)
        self.assertEqual(self.call("POST", raw=b"text=hi", ctype="text/plain")[0], 415)
        self.assertEqual(self.call("POST", raw=b"{not json")[0], 400)
        self.assertEqual(self.call("POST", raw=b"[1]")[0], 400)
        self.assertEqual(self.call("POST", body={"text": "hi", "session_id": SID})[0], 400)   # no session choice
        self.assertEqual(self.call("POST", body={"text": "   "})[0], 400)
        self.assertEqual(self.call("POST", raw=json.dumps({"text": "x" * 20000}).encode())[0], 413)
        self.assertEqual(self.call("PUT", body={"text": "hi"})[0], 405)
        self.assertEqual(self.call("GET", "/afclaude/api/other")[0], 404)
        self.assertEqual(self.call("GET", "/afclaude/api/inbox/1/retry")[0], 405)
        self.assertEqual(store.list_inbox(self.conn), [])

    def test_rate_limit(self):
        for i in range(inbox.RATE_MAX):
            self.assertEqual(self.call("POST", body={"text": f"m{i}"})[0], 201)
        st, err = self.call("POST", body={"text": "one more"})
        self.assertEqual(st, 429)
        self.assertIn("last hour", err["error"])


# ---------------------------------------------------------------- the CLI and the quickview

class SprintEndpoint(Served):
    """Sprint S5: the Sprint card's POST queues the owner's sprint request (D-403)."""
    PATH = "/afclaude/api/inbox/sprint"

    def test_start_stop_and_refusals(self):
        store.add_project(self.conn, "Sprinter")
        self.conn.commit()
        body = {"action": "start", "project": "Sprinter", "mode": "extra-reset"}
        with mock.patch.object(actions, "SPRINT_READY", False):
            st, out = self.call("POST", self.PATH, body)
        self.assertEqual(st, 409)
        self.assertIn("can't be started yet", out["error"])
        self.assertFalse(self.wake.is_set())
        st, out = self.call("POST", self.PATH, body)
        self.assertEqual((st, out["status"]), (202, "open"))
        self.assertTrue(self.wake.is_set())
        st, stop = self.call("POST", self.PATH, {"action": "stop", "project": "Sprinter"})
        self.assertEqual(st, 202)
        rows = {r["id"]: r for r in store.list_requests(self.conn, None)}
        self.assertEqual((rows[out["id"]]["kind"], json.loads(rows[out["id"]]["params"])["mode"], rows[out["id"]]["actor"]),
                         ("sprint_start", "extra-reset", "owner"))
        self.assertEqual(rows[stop["id"]]["kind"], "sprint_stop")
        for bad, code in ((dict(body, action="go"), 400), (dict(body, stop=1), 400),
                          ({"action": "stop", "project": "nope"}, 404), ({"action": "stop"}, 400),
                          ({"action": "stop", "project": 10 ** 30}, 400), ({"action": "stop", "project": 1}, 400)):
            with self.subTest(bad=bad):
                self.assertEqual(self.call("POST", self.PATH, bad)[0], code)
        self.assertEqual(self.call("GET", self.PATH)[0], 405)
        self.assertEqual(self.call("POST", self.PATH, body, key=None)[0], 401)


class NoticeReplyEndpoint(Served):
    """D-409: the reply field of a notice card posts to the message box's endpoint with `notice`."""

    def setUp(self):
        testenv.fresh_db(self)                       # notices stay: none from or for another module
        super().setUp()
        self.addCleanup(testenv.managed_project("PN", SID))
        self.nid = actions.perform(self.conn, "notice.post", {"title": "Backup failed", "text": "Disk full.",
                                                              "project": "PN"}, actor="cli", via="cli")["id"]

    def test_post_reply_read_back_and_dismiss(self):
        status, m = self.call("POST", body={"text": "Which disk?", "notice": self.nid})
        self.assertEqual((status, m["state"], m["waiting"]), (201, "sorting", True))
        self.assertEqual((self.row(m["id"])["notice_id"], self.row(m["id"])["session_id"]), (self.nid, SID))
        self.assertTrue(self.wake.is_set())
        status, box = self.call("GET")
        self.assertEqual((status, box["messages"], [r["text"] for r in box["notices"][0]["thread"]["rows"]]),
                         (200, [], ["Which disk?"]))
        for body, code in (({"text": "x", "notice": 999}, 404), ({"text": "x", "notice": self.nid, "parent": m["id"]}, 400),
                           ({"text": "x", "notice": self.nid, "nope": 1}, 400)):
            self.assertEqual(self.call("POST", body=body)[0], code, body)
        self.assertEqual(self.call("POST", body={"text": "x", "notice": self.nid}, key=None)[0], 401)
        self.assertEqual(self.call("POST", path=f"/afclaude/api/inbox/{m['id']}/dismiss", body={})[0], 409)
        self.assertEqual(self.call("POST", path=f"/afclaude/api/inbox/notice/{self.nid}/dismiss", body={})[0], 200)
        self.assertEqual(self.call("POST", body={"text": "x", "notice": self.nid})[0], 409)

    def test_suggested_answers_in_the_notices_thread(self):
        """D-440: a reply on a notice's thread offers them in the notice's card; a click posts with `parent`."""
        m = self.call("POST", body={"text": "What now?", "notice": self.nid})[1]
        actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "Free space?", "needs_input": True,
                                                   "options": ["Yes, delete the old logs"]}, actor="cli", via="cli")
        self.assertEqual(self.call("GET")[1]["notices"][0]["thread"]["options"], ["Yes, delete the old logs"])
        body = {"text": "Yes, delete the old logs", "parent": m["id"], "option": True, "seen": 1}
        self.assertEqual(self.call("POST", body=body)[0], 201)
        self.assertEqual(self.call("GET")[1]["notices"][0]["thread"]["options"], [])

    def test_a_notice_id_past_the_databases_range_is_refused(self):
        self.assertEqual(self.call("POST", body={"text": "x", "notice": 10 ** 30})[0], 400)

    def test_dismiss_takes_what_the_card_showed(self):
        path = f"/afclaude/api/inbox/notice/{self.nid}/dismiss"
        m = self.call("POST", body={"text": "Which disk?", "notice": self.nid})[1]
        for body in ({"seen": "1"}, {"nope": 1}):
            self.assertEqual(self.call("POST", path=path, body=body)[0], 400, body)
        actions.perform(self.conn, "inbox.triage", {"message_id": m["id"], "verdict": "now", "reason": "r"},
                        actor="runner:inbox", via="runner")
        actions.perform(self.conn, "inbox.deliver", {"message_id": m["id"], "plan": "send-keys"}, actor="runner:inbox",
                        via="runner")
        actions.perform(self.conn, "inbox.reply", {"message_id": m["id"], "answer": "The data disk."}, actor="cli",
                        via="cli")
        self.assertEqual(self.call("POST", path=path, body={"seen": 0})[0], 200)
        box = self.call("GET")[1]
        self.assertEqual((box["notices"], [t["id"] for t in box["threads"]]), ([], [m["id"]]))


class ReplyOptions(Served):
    """D-440: a reply that waits for the owner can carry suggested answers; a click is their follow-up."""
    REMOVE, KEEP = "Yes, remove the switch", "No, keep the switch"

    def ask(self, *options, mid=None):
        mid = mid or self.post("Should the switch go?")["id"]
        self.run_("inbox.reply", message_id=mid, answer="Remove it?", needs_input=True, options=list(options))
        return mid

    def thread(self, mid):
        return {t["id"]: t for t in inbox.view(self.conn)["threads"]}[mid]

    def shown(self, mid):
        """What the page's replyCount gives for the thread's card right now."""
        return sum(len(r["replies"]) for r in self.thread(mid)["rows"])

    def click(self, mid, text, seen=None):
        seen = self.shown(mid) if seen is None else seen
        return self.call("POST", body={"text": text, "parent": mid, "option": True, "seen": seen})

    def test_a_bare_agreement_names_no_action(self):
        for bad in ("ok", "OK.", " Okay! ", "o.k.", "Yes", "NO?", "sure", "Fine...", "ja", "Nein!", "...", "  ",
                    "Yes, ok", "Go ahead", "Do it", "Ja, ok", "Mach das", "A", "1", "yep", "Approved", "Sounds good",
                    "Looks good", "OK \U0001F44D", "Alles klar", "In Ordnung", "N\u00d6", "Okay, danke", "Yes please, do it"):
            with self.subTest(option=bad), self.assertRaises(ValueError):
                store.reply_options([bad])
        with self.assertRaisesRegex(ValueError, "with a verb"):
            store.reply_options([self.REMOVE, "yes"])
        for bad in (["a", "a"], ["x" * (store.QUESTION_OPTION_MAX + 1)],
                    [f"do {i}" for i in range(store.QUESTION_OPTIONS_MAX + 1)], [7]):
            with self.assertRaises(ValueError):
                store.reply_options(bad)
        for good in ("Remove it", "Merge", "No, keep the switch", "Ja, entferne den Schalter", "Looks fine, merge it"):
            self.assertEqual(store.reply_options([good]), [good])
        with self.assertRaisesRegex(ValueError, "NUL"):
            store.reply_options(["Yes, remove\0 the switch"])
        self.assertIsNone(store.reply_options([]))
        self.assertEqual(store.question_options(["yes", "ok"]), ["yes", "ok"])      # questions are left alone

    def test_options_need_needs_input_and_a_refused_reply_changes_nothing(self):
        mid = self.post("Should the switch go?")["id"]
        for params in ({"options": [self.REMOVE]}, {"needs_input": True, "options": ["ok"]}):
            with self.assertRaises(ValueError):
                self.run_("inbox.reply", message_id=mid, answer="Remove it?", **params)
        self.assertEqual((self.row(mid)["answer"], self.row(mid)["answer_parts"]), (None, None))

    def test_only_the_newest_reply_offers_them_until_answered(self):
        mid = self.ask(self.REMOVE, self.KEEP)
        self.assertEqual(self.thread(mid)["options"], [self.REMOVE, self.KEEP])
        time.sleep(0.01)
        self.ask("Delete the old logs", mid=mid)                                  # a later reply: its own only
        self.assertEqual(self.thread(mid)["options"], ["Delete the old logs"])
        time.sleep(0.01)
        self.run_("inbox.reply", message_id=mid, answer="Still waiting.", needs_input=True)
        self.assertEqual(self.thread(mid)["options"], [])
        time.sleep(0.01)
        self.ask(self.REMOVE, mid=mid)
        time.sleep(0.01)
        f = actions.perform(self.conn, "inbox.post", {"text": "later", "parent": mid}, actor="owner", via="dashboard")
        t = self.thread(mid)
        self.assertEqual((t["options"], t["needs_input"]), ([], False))           # answered by typing: gone
        time.sleep(0.01)
        self.ask(self.KEEP, mid=f["id"])                                          # a reply on the follow-up
        self.assertEqual(self.thread(mid)["options"], [self.KEEP])

    def test_a_click_is_the_owners_follow_up_but_not_typed_words(self):
        mid = self.ask(self.REMOVE, self.KEEP)
        self.assertEqual(self.click(mid, "Yes, remove everything")[0], 409)
        click = {"text": self.REMOVE, "parent": mid, "option": True, "seen": 1}
        for body in ({"text": self.REMOVE, "option": True, "seen": 1}, {**click, "option": "1"},
                     {k: v for k, v in click.items() if k != "seen"}, {**click, "seen": None},
                     {**click, "seen": "1"}, {**click, "seen": -1}, {"text": "x", "parent": mid, "seen": 1}):
            self.assertEqual(self.call("POST", body=body)[0], 400, body)
        self.assertEqual(len(store.list_inbox(self.conn)), 1)
        st, m = self.click(mid, self.REMOVE)
        self.assertEqual((st, m["text"], m["parent"], m["state"]), (201, self.REMOVE, mid, "sorting"))
        r = self.row(m["id"])
        self.assertEqual((r["origin"], r["created_by"], r["session_id"]), ("option", "owner", SID))
        self.assertIn("clicked one of your suggested answers", inbox.question_about(self.conn, r))
        self.assertEqual(self.thread(mid)["options"], [])
        self.assertEqual(self.click(mid, self.KEEP)[0], 409)                      # answered: no second click
        typed = self.call("POST", body={"text": self.REMOVE, "parent": mid})[1]
        self.assertEqual(self.row(typed["id"])["origin"], "typed")

    def test_a_click_on_a_card_that_missed_a_reply_is_refused(self):
        """The newer reply asks another question with the same option text: the owner has not read it."""
        mid = self.ask(self.REMOVE)
        seen = self.shown(mid)                                                    # the page is loaded here
        time.sleep(0.01)
        self.run_("inbox.reply", message_id=mid, answer="Correction: remove the whole panel?", needs_input=True,
                  options=[self.REMOVE])
        st, err = self.click(mid, self.REMOVE, seen=seen)
        self.assertEqual(st, 409)
        self.assertIn("no longer offered", err["error"])
        self.assertEqual(len(store.list_inbox(self.conn)), 1)
        self.assertEqual(self.click(mid, self.REMOVE)[0], 201)                    # after the reload

    def test_a_reply_by_code_from_before_the_options_ends_the_offer(self):
        """A session still running the old code rewrites answer_parts with text and at only."""
        def old_replies(m):
            return [{"text": p["text"], "at": p["at"]} for p in json.loads(m["answer_parts"] or "[]")]
        mid = self.ask(self.REMOVE)
        time.sleep(0.01)
        with mock.patch.object(store, "inbox_replies", old_replies):
            self.run_("inbox.reply", message_id=mid, answer="Also: shall I drop the old database?", needs_input=True)
        self.assertEqual((self.thread(mid)["options"], self.thread(mid)["needs_input"]), ([], True))
        self.assertEqual(self.click(mid, self.REMOVE)[0], 409)

    def test_a_later_reply_keeps_the_earlier_ones_options_and_the_audit_names_them(self):
        mid = self.ask(self.REMOVE)
        time.sleep(0.01)
        self.run_("inbox.reply", message_id=mid, answer="Or keep it?", needs_input=True, options=[self.KEEP])
        self.assertEqual([r.get("options") for r in store.inbox_replies(self.row(mid))], [[self.REMOVE], [self.KEEP]])
        audit = next(a for a in store.audit_log(self.conn, 5, "inbox") if a["action"] == "inbox.reply")
        self.assertEqual(audit["after"]["options"], [self.KEEP])
        self.assertNotIn("Or keep it?", json.dumps(audit))

    def test_cli(self):
        mid = self.post("Should the switch go?")["id"]
        out = []
        def cli(*argv):
            with mock.patch.object(sys, "stdout", types.SimpleNamespace(write=out.append, flush=lambda: None)), \
                    mock.patch.object(sys, "stderr", types.SimpleNamespace(write=out.append, flush=lambda: None)):
                return tasks.main(["--db", store.DB_PATH, "inbox", "reply", str(mid), "Remove it?", *argv])
        for argv in (["--option", self.REMOVE], ["--needs-input", "--option", "Ok!"]):
            self.assertNotEqual(cli(*argv), 0, argv)
        self.assertIsNone(self.row(mid)["answer"])
        self.assertIn("with a verb", "".join(out))
        self.assertEqual(cli("--needs-input", "--option", self.REMOVE, "--option", self.KEEP), 0)
        self.assertEqual(store.inbox_replies(self.row(mid))[-1]["options"], [self.REMOVE, self.KEEP])


class CLI(DB):
    def setUp(self):
        testenv.fresh_db(self)       # `inbox` also lists blocked tasks: none from another module
        super().setUp()

    def cli(self, *argv):
        out = []
        old = sys.stdout
        sys.stdout = types.SimpleNamespace(write=out.append, flush=lambda: None)
        try:
            rc = tasks.main(["--db", store.DB_PATH] + list(argv))
        finally:
            sys.stdout = old
        return rc, "".join(out)

    def test_list_show_reply(self):
        m = self.post("Did the 23:00 run start?")
        rc, out = self.cli("inbox", "list")
        self.assertEqual(rc, 0)
        self.assertIn(f"#{m['id']}  pending", out)
        rc, out = self.cli("inbox", "reply", str(m["id"]), "Yes, at 23:00.")
        self.assertEqual((rc, out.strip()), (0, f"inbox #{m['id']}: answered"))
        r = store.get_inbox(self.conn, m["id"])
        self.assertEqual((r["answer"], r["status"]), ("Yes, at 23:00.", "answered"))
        self.assertEqual(store.audit_log(self.conn, 1, "inbox", m["id"])[0]["actor"], "cli")
        rc, out = self.cli("inbox", "show", str(m["id"]))
        self.assertIn("answer (", out)
        rc, out = self.cli("inbox", "list")
        self.assertIn("no open messages", out)                                # answered: not open
        self.assertIn(f"#{m['id']}", self.cli("inbox", "list", "--all")[1])

    def test_reply_needs_input(self):
        m = self.post("Which way?")
        rc, out = self.cli("inbox", "reply", str(m["id"]), "A or B?", "--needs-input")
        self.assertEqual((rc, out.strip()), (0, f"inbox #{m['id']}: answered"))
        self.assertEqual(store.get_inbox(self.conn, m["id"])["needs_input"], 1)
        self.assertIn("needs the owner", self.cli("inbox", "show", str(m["id"]))[1])
        self.cli("inbox", "reply", str(m["id"]), "Fine.")
        self.assertEqual(store.get_inbox(self.conn, m["id"])["needs_input"], 0)

    def test_old_inbox_still_works(self):
        rc, out = self.cli("inbox", "--no-scan")
        self.assertEqual((rc, out.strip()), (0, "nothing needs your input"))


class Quickview(DB):
    def test_export_has_only_counts(self):
        self.post("my private note")
        b = export_quickview.inbox_block()
        self.assertEqual(b["waiting"], 1)
        self.assertNotIn("my private note", json.dumps(b))

    def test_page_has_the_box(self):
        with open(os.path.join(HERE, "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        box = page.index('id="s-msg"')
        self.assertLess(page.index('id="s-input"'), box)                      # right after "needs your input"
        self.assertLess(box, page.index("Keep-alive &amp; usage"))
        for s in ('id="msg-log"', 'id="msg-form"', 'id="msg-text"', 'id="msg-send"', 'API = BASE + "api/inbox"',
                  '"Content-Type": "application/json"', "data-retry", "/retry", "m.replies", "m.error", "m.state", "m.tip",
                  "data-tip", "box.busy", "s-spin", "s-check", "s-err", "Ctrl+Enter"):
            self.assertIn(s, page, s)
        for s in ("box.threads", "data-dismiss", '"/dismiss"', "t.activity_berlin"):   # D-304: answered threads
            self.assertIn(s, page, s)
        for s in ("t.needs_input", "waitingHtml", "Replies waiting for you", "cardItem", "details.card", "data-thread",
                  "parent: id", "t.collapsed"):                                # D-324: thread cards, follow-ups
            self.assertIn(s, page, s)
        for s in ("m.waiting", "followBox", "details.fu", "D-378", "D-377", "t.answered"):   # yellow state, follow-up box
            self.assertIn(s, page, s)
        for s in ("replyOptions(t)", "data-ropt", "parent: id, option: true", "t.options", "no longer offered",   # D-440
                  'seen: Number(b.getAttribute("data-seen"))', "optNote[id] = why"):
            self.assertIn(s, page, s)
        buttons = page[page.index("function replyOptions"):page.index("function cardItem")]
        self.assertIn("esc(o) + \"</button>\"", buttons)
        self.assertIn("data-seen=\"' + replyCount(t.rows)", buttons)
        self.assertNotIn("threadItem", page)                                  # one card model, no second thread list
        # an answer moves the next card under the finger: both kinds of answer button ignore the second tap
        self.assertEqual(page.count("ev.detail > 1 || Date.now() < tapQuiet"), 2)
        self.assertEqual(page.count("tapQuiet = Date.now() + 1000;"), 4)     # on success and on refusal, each
        for s in ("box.notices", "data-notice", '"/notice/"', "n.title", "n.text"):   # D-306: notices
            self.assertIn(s, page, s)
        for s in ("m.verdict_reason", "m.hold", "msg-list", "noted for the next session"):   # D-246: no thread list, no labels
            self.assertNotIn(s, page, s)
        self.assertNotIn("arguments.callee", page)                            # "use strict"

    def test_page_marks_every_state(self):
        """Each state inbox.view sends has a mark on the page (MARK) except answered (the chat)."""
        with open(os.path.join(HERE, "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        line = next(x for x in page.splitlines() if "var MARK = {" in x)
        marked = set(re.findall(r"(\w+): \"s-", line))
        self.assertEqual(marked | {"answered"}, set(inbox.BUSY_STATES) | {"noted", "error", "answered"})

    def test_page_markup_is_balanced(self):
        """The page's static HTML: every element closed in order, ids unique (html.parser)."""
        class P(html.parser.HTMLParser):
            VOID = {"meta", "link", "br", "img", "input", "hr", "source", "path"}

            def __init__(self):
                super().__init__()
                self.stack, self.ids, self.bad = [], [], []

            def handle_starttag(self, tag, attrs):
                self.ids += [v for k, v in attrs if k == "id"]
                if tag not in self.VOID:
                    self.stack.append(tag)

            def handle_endtag(self, tag):
                if not self.stack or self.stack.pop() != tag:
                    self.bad.append(tag)

        with open(os.path.join(HERE, "quickview", "AFClaude.html")) as fh:
            p = P()
            p.feed(fh.read())
        self.assertEqual((p.stack, p.bad), ([], []))
        self.assertEqual(len(p.ids), len(set(p.ids)))
        self.assertIn("msg-log", p.ids)

    def test_nginx_proxies_only_the_api(self):
        with open(os.path.join(HERE, "quickview", "nginx.conf")) as fh:
            conf = fh.read()
        self.assertIn("location /afclaude/api/ {", conf)
        self.assertIn("proxy_pass http://unix:/run/afclaude-api/inbox.sock;", conf)
        self.assertLess(conf.index("if ($afc_key_ok = 0)"), conf.index("location /afclaude/api/"))   # key first
        self.assertIn("limit_except GET HEAD { deny all; }", conf)           # the rest stays read-only


if __name__ == "__main__":
    unittest.main()
