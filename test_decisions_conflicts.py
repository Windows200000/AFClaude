#!/usr/bin/env python3
"""Tests for the judging of a new decision (D-588, D-593): the closest entries (decision_near), the refusal until
each is judged, open conflicts and how they are settled, title edits, through the actions, the CLI and MCP. Synthetic data.

    python3 -m unittest test_decisions_conflicts
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import testenv  # noqa: F401  (hermetic DB/config; before any AFClaude module)
import actions
import decision_coverage
import decision_near
import decisions as dec
import host
import identity_hook
import inbox
import store
import tasks
from testenv import SID

OLD = "the export button is always green"
NEW = "make the export button red from now on"
MCP = dict(actor=f"task-manager:{SID}", via="mcp", autonomous=True, session=SID)


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-decconf-")
        self.db = os.path.join(self.tmp, "afclaude.db")
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(self.conn.close)
        self.project = store.add_project(self.conn, "AFClaude", None, host.repo_dir())
        store.update_project(self.conn, self.project["id"], manager_session=SID)
        self.conn.commit()

    def do(self, name, *, actor="cli", via="cli", autonomous=False, session=None, **params):
        return actions.perform(self.conn, name, params, actor=actor, via=via, autonomous=autonomous, session=session)

    def add(self, title="Export button colour", words=OLD, **kw):
        kw.setdefault("author", "owner")
        kw.setdefault("topics", ["buttons"])
        kw.setdefault("keywords", ["export"])
        return self.do("decision.add", title=title, words=words, **{"project": "none", **kw})

    def get(self, did):
        return store.get_decision_entry(self.conn, did)

    def open_conflict(self):
        """D-001, then D-002 judged against it; -> the question's id."""
        self.add()
        return self.add("Export button red", NEW, judged={"D-001": "conflicts"})["conflict_questions"]["D-001"]


class Near(unittest.TestCase):
    def entry(self, n, title, topics=("t",)):
        return {"id": f"D-{n:03}", "title": title, "topics": list(topics), "keywords": []}

    def test_the_entry_about_the_same_thing_comes_first_and_a_named_one_is_always_there(self):
        entries = [self.entry(1, "Night runs fill the week"), self.entry(2, "The export button is green"),
                   self.entry(3, "Sessions are listed by name")]
        got = decision_near.nearest({"title": "Export button red", "topics": []}, entries, 1)
        self.assertEqual([e["id"] for e in got], ["D-002"])
        got = decision_near.nearest({"title": "Export button red, not D-003", "topics": []}, entries, 1)
        self.assertEqual([e["id"] for e in got], ["D-002", "D-003"])
        self.assertEqual(decision_near.nearest({"title": "xylophone", "topics": []}, entries), [])


class Judge(Env):
    def test_nothing_is_saved_until_every_close_entry_is_judged(self):
        self.add()
        with self.assertRaises(dec.Unjudged) as cm:
            self.add("Export button red", NEW)
        text = str(cm.exception)
        self.assertEqual(cm.exception.missing, ["D-001"])
        self.assertIn(OLD, text)                                   # the full words
        self.assertIn("(state: active)", text)
        self.assertIsNone(self.get("D-002"))
        r = self.add("Export button red", NEW, judged={"D-001": "refines"})
        self.assertEqual((r["id"], r["judged"]), ("D-002", {"D-001": "refines"}))
        self.assertEqual([x["kind"] for x in self.get("D-002")["links"]], ["refines"])

    def test_none_touch_needs_a_reason_and_covers_only_what_was_shown(self):
        self.add()
        with self.assertRaisesRegex(ValueError, "say in a few words"):
            self.add("Export button red", NEW, none_touch="no", shown=["D-001"])
        self.add("Export button size", "the export button is large", judged={"D-001": "fits"})
        with self.assertRaises(dec.Unjudged) as cm:                # D-002 came in after the list was shown
            self.add("Export button red", NEW, none_touch="another button entirely", shown=["D-001"])
        self.assertEqual(cm.exception.missing, ["D-002"])
        r = self.add("Export button red", NEW, none_touch="another button entirely", shown=["D-001", "D-002"])
        audit = store.audit_log(self.conn, 5, target_type="decision", target_id=r["id"])[0]["after"]
        self.assertEqual((audit["none_touch"], audit["judged"]),
                         ("another button entirely", {"D-001": "fits", "D-002": "fits"}))

    def test_what_another_connection_added_meanwhile_is_judged_too(self):
        self.add()
        other = store.connect(self.db)
        self.addCleanup(other.close)
        actions.perform(other, "decision.add", {"project": "none", "title": "Export button large", "words": "a large export button",
                                                "author": "owner", "topics": ["buttons"], "keywords": ["export"],
                                                "judged": {"D-001": "fits"}}, actor="cli", via="cli")
        with self.assertRaises(dec.Unjudged) as cm:
            self.add("Export button red", NEW, judged={"D-001": "conflicts"})
        self.assertEqual(cm.exception.missing, ["D-002"])
        self.assertEqual(store.decision_conflicts(self.conn), [])

    def test_bad_verdicts(self):
        self.add()
        for judged, err in (({"D-001": "ignore"}, "fits"), ({"D-009": "fits"}, "no current decision")):
            with self.assertRaisesRegex((ValueError, LookupError), err):
                self.add("Export button red", NEW, judged=judged)


class Conflicts(Env):
    def test_neither_wins_both_are_marked_and_the_owner_is_asked(self):
        qid = self.open_conflict()
        for did, other in (("D-001", "D-002"), ("D-002", "D-001")):
            d = self.get(did)
            self.assertEqual(store.decision_open_conflicts(d), [other])
            self.assertIn(f"OPEN CONFLICT with {other}", "\n".join(store.decision_marks(d)))
        self.assertIn(f"[OPEN CONFLICT with D-002]", "\n".join(dec.tldr_lines(self.conn)))
        q = store.get_task(self.conn, qid)
        for text in (OLD, NEW):
            self.assertIn(text, q["blocked_question"])
        with self.assertRaisesRegex(actions.Forbidden, "not by hand"):
            self.do("task.cancel", task_id=qid, reason="x")

    def test_the_answer_picks_one(self):
        qid = self.open_conflict()
        self.do("question.answer", task_id=qid, option=1)                       # the older one holds
        self.assertIsNone(self.get("D-002"))
        self.assertEqual(store.decision_open_conflicts(self.get("D-001")), [])
        self.assertNotIn("CONFLICT", "\n".join(dec.tldr_lines(self.conn)))

    def test_a_typed_answer_leaves_it_open_and_resolve_settles_it_with_those_words(self):
        for keep, words, gone in (("newer", "older", "D-001"), ("older", "the older one", "D-002"),
                                  ("both", "green in the list, red on the page", None)):
            with self.subTest(keep):
                self.setUp()
                qid = self.open_conflict()
                r = self.do("question.answer", task_id=qid, answer=words, actor="owner")
                for did in ("D-001", "D-002"):
                    self.assertTrue(store.decision_open_conflicts(self.get(did)), did)
                self.assertIn("OPEN CONFLICT", "\n".join(dec.tldr_lines(self.conn)))
                m = dict(self.conn.execute("SELECT * FROM inbox_messages WHERE id = ?", (r["inbox"],)).fetchone())
                about = inbox.question_about(self.conn, m)
                self.assertIn("STILL OPEN", about)
                self.assertIn(f"decision resolve D-002 D-001 --keep D-002|D-001|both", about)
                self.assertIn(f"--from inbox:{r['inbox']}", about)
                pick = {"newer": "D-002", "older": "D-001", "both": "both"}[keep]
                self.do("decision.resolve", decision="D-001", other="D-002", keep=pick, words=words, **MCP)
                for did in ("D-001", "D-002"):
                    if did == gone:
                        self.assertIsNone(self.get(did))
                    else:
                        self.assertEqual(store.decision_open_conflicts(self.get(did)), [])

    def test_an_answered_question_can_be_asked_again(self):
        qid = self.open_conflict()
        with self.assertRaisesRegex(store.InvalidTransition, "still open"):
            self.do("decision.ask", decision="D-001", other="D-002", **MCP)
        self.do("question.answer", task_id=qid, answer="what do you mean?")
        r = self.do("decision.ask", decision="D-001", other="D-002", note="I mean the button on the list", **MCP)
        q = store.get_task(self.conn, r["question_id"])
        self.assertIn("what do you mean?", q["blocked_question"])
        self.assertIn("button on the list", q["blocked_question"])
        self.do("question.answer", task_id=q["id"], option=0)
        self.assertEqual((self.get("D-001"), store.decision_open_conflicts(self.get("D-002"))), (None, []))

    def test_the_question_is_in_plain_words(self):
        qid = self.open_conflict()
        q = store.get_task(self.conn, qid)
        self.assertNotRegex(q["title"] + " ".join(q["options"]), r"[DM]-\d")
        self.assertRegex(q["options"][0], r"^The newer one, from \d\d\.\d\d\. \d\d:\d\d$")
        self.assertIn("(D-002)", q["blocked_question"])
        self.assertIn("write how it should be", q["blocked_question"])
        self.assertEqual(dec.conflict_text({"id": "D-002", "title": "b", "author": "owner", "date": "2026-12-25 10:00"},
                                           {"id": "D-001", "title": "a", "author": "owner", "date": "2026-12-07 10:00"}
                                           )[2], ["The newer one, from 25.12.", "The older one, from 07.12."])

    def test_a_projects_conflict_names_whose_words_it_holds(self):
        """D-735: its editors and managers read the question too, so no "your words" there."""
        entry = {"id": "D-001", "title": "a", "author": "owner", "date": "2026-12-07 10:00", "words": "w",
                 "project_id": 1}
        own = {**entry, "id": "D-002", "author": "task-manager"}
        text = dec.conflict_text(own, entry)[1]
        self.assertIn('Owner\'s words: "w"', text)
        self.assertIn("not the owner's words", text)
        self.assertNotRegex(text, r"(?i)your words")
        everywhere = {**entry, "project_id": None}
        self.assertIn('Your words: "w"', dec.conflict_text({**own, "project_id": None}, everywhere)[1])

    def test_the_question_about_a_change_says_whose_decisions(self):
        """D-735: by conflict_text's rule, "your decisions" only where the owner alone reads it."""
        d = {"id": "D-002", "title": "b", "author": "task-manager", "date": "2026-12-25", "project_id": None}
        for entry, replaced, whose in ((d, [], "your"), ({**d, "project_id": 1}, [], "this project's"),
                                       (d, [{**d, "id": "D-001", "project_id": 1}], "this project's")):
            text = dec.question_text(entry, replaced)[1]
            self.assertIn(f"Approve this change to {whose} decisions", text)
            self.assertIn(f"approve: it becomes {whose} decision", text)

    def test_resolve_and_delete_close_the_question(self):
        qid = self.open_conflict()
        with self.assertRaisesRegex(actions.Forbidden, "owner's words"):
            self.do("decision.resolve", decision="D-001", other="D-002", keep="D-002", **MCP)
        self.do("decision.resolve", decision="D-001", other="D-002", keep="D-002")
        self.assertIsNone(self.get("D-001"))
        self.assertIn("newer", [(a["after"] or {}).get("kept") for a in store.audit_log(self.conn, 50)
                                if a["action"] == "decision.resolve"])
        self.assertEqual(store.get_task(self.conn, qid)["status"], "cancelled")
        r = self.add("Export button blue", "a blue export button", judged={"D-002": "conflicts"})
        self.do("decision.delete", decision=r["id"], reason="x")
        self.assertEqual(store.decision_open_conflicts(self.get("D-002")), [])
        self.assertEqual(store.get_task(self.conn, r["conflict_questions"]["D-002"])["status"], "cancelled")

    def test_replaces_needs_the_owners_words_that_show_it(self):
        self.add()
        with self.assertRaisesRegex(ValueError, "knowingly changes it"):
            self.add("Export button red", NEW, judged={"D-001": "replaces"})
        r = self.add("Export button red", NEW, judged={"D-001": "replaces:from now on"})
        self.assertEqual((r["replaced"], self.get("D-001")), (["D-001"], None))

    def test_an_older_message_never_replaces_a_newer_entry(self):
        self.add()                                                      # dated now
        m = store.add_inbox(self.conn, NEW, SID, "owner")
        self.conn.execute("UPDATE inbox_messages SET created_at = '2020-01-01T10:00:00.000Z' WHERE id = ?", (m["id"],))
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "older than that entry"):
            self.add("Export button red", NEW, judged={"D-001": "replaces:from now on"}, **MCP)
        self.conn.execute("UPDATE inbox_messages SET created_at = '2999-01-01T10:00:00.000Z' WHERE id = ?", (m["id"],))
        self.conn.commit()
        r = self.add("Export button red", NEW, judged={"D-001": "replaces:from now on"}, **MCP)
        self.assertEqual(r["replaced"], ["D-001"])

    def test_the_task_managers_entry_never_wins_against_the_owners(self):
        self.add()
        r = self.add("Export button red", None, author="task-manager", judged={"D-001": "conflicts"})
        self.assertEqual(r["state"], "proposed")                                # not in force while open
        self.do("decision.resolve", decision="D-001", other="D-002", keep="both", words="both, on two pages")
        self.assertEqual(self.get("D-002")["state"], "active")
        r = self.add("Export button gone", None, author="task-manager",
                     judged={"D-001": "replaces", "D-002": "fits"})
        self.assertEqual((r["state"], self.get("D-001")["state"]), ("proposed", "active"))   # D-322

    def test_a_held_proposal_is_asked_about_once_its_conflict_is_settled(self):
        self.add()
        self.add("Export button label", "the export button says save", judged={"D-001": "fits"})
        r = self.add("Export button red", None, author="task-manager", supersedes=["D-002"],
                     judged={"D-001": "conflicts"})
        self.assertIsNone(store.open_decision_question(self.conn, r["id"]))
        self.do("decision.resolve", decision="D-001", other=r["id"], keep="both", words="both, on two pages")
        self.assertEqual(self.get(r["id"])["state"], "proposed")
        self.assertIsNotNone(store.open_decision_question(self.conn, r["id"]))


class JudgeSaved(Env):
    """decision.judge: the verdicts of decision.add for two entries that exist already."""

    def two(self, author="owner"):
        self.add()                                                      # D-001, the owner's
        self.add("Export button red", NEW, author=author, judged={"D-001": "fits"})

    def judge(self, verdict, new="D-002", old="D-001", **kw):
        return self.do("decision.judge", decision=new, other=old, verdict=verdict, **kw)

    def test_fits_and_refines(self):
        self.two()
        self.judge("fits")
        self.assertEqual(self.get("D-002")["links"], [])
        self.judge("refines", **MCP)
        self.assertEqual([x["kind"] for x in self.get("D-002")["links"]], ["refines"])

    def test_an_owners_entry_goes_only_with_a_quote_of_the_newer_words(self):
        self.two()
        for bad in ("replaces", "replaces:always green"):
            with self.assertRaisesRegex(ValueError, "needs the part of the new words"):
                self.judge(bad)
        self.assertIsNotNone(self.get("D-001"))
        self.assertEqual(self.judge("replaces:red from now on", **MCP)["replaced"], ["D-001"])
        self.assertIsNone(self.get("D-001"))

    def test_an_older_entry_never_replaces_a_newer_one(self):
        self.add(date="2026-10-02 11:00")
        self.add("Export button red", NEW, date="2026-10-02 10:00", judged={"D-001": "fits"})
        with self.assertRaisesRegex(ValueError, "older than"):
            self.judge("replaces:red from now on")

    def test_an_undated_entry_of_the_task_managers_can_be_replaced(self):
        self.add(author="task-manager")
        self.add("Export button red", NEW, judged={"D-001": "fits"})
        self.conn.execute("UPDATE decisions SET date = NULL WHERE id = 'D-001'")
        self.conn.commit()
        self.assertEqual(self.judge("replaces")["replaced"], ["D-001"])

    def test_the_task_managers_entry_never_replaces_the_owners(self):
        self.two(author="task-manager")
        with self.assertRaisesRegex(ValueError, "can't replace"):
            self.judge("replaces:red from now on")
        self.assertIsNotNone(self.get("D-001"))

    def test_conflicts_marks_both_asks_once_and_is_then_the_owners_to_settle(self):
        self.two()
        qid = self.judge("conflicts", **MCP)["conflict_questions"]["D-001"]
        self.assertEqual(store.decision_open_conflicts(self.get("D-001")), ["D-002"])
        self.assertEqual(store.get_task(self.conn, qid)["kind"], "question")
        for verdict in ("fits", "conflicts", "replaces:red from now on"):
            with self.assertRaisesRegex(store.InvalidTransition, "only the owner"):
                self.judge(verdict)
        self.do("decision.resolve", decision="D-001", other="D-002", keep="both", words="both, on two pages")
        with self.assertRaisesRegex(store.InvalidTransition, "were settled"):
            self.judge("conflicts")


class NoMaybeMarks(Env):
    """D-661: a 'maybe' of the owner is saved as said and nothing marks it."""

    def test_a_hedged_quote_is_saved_as_said_and_nothing_marks_it(self):
        self.add(words="maybe make the export button green")
        d = self.get("D-001")
        self.assertEqual((d["words"], d["firmness"]), ("maybe make the export button green", None))
        with self.assertRaises(dec.Unjudged) as cm:
            self.add("Export button red", NEW)
        shown = "\n".join([str(cm.exception), "\n".join(dec.tldr_lines(self.conn)),
                           dec.area_text(store.list_decision_entries(self.conn), ["buttons"])])
        self.assertNotIn("[maybe]", shown)
        self.assertNotIn("MAYBE", shown)

    def test_an_old_mark_in_the_column_is_not_read(self):
        self.add()
        self.conn.execute("UPDATE decisions SET firmness = 'maybe'")
        self.conn.commit()
        d = self.get("D-001")
        self.assertEqual((store.decision_tags(d), store.decision_marks(d)), ("", []))
        self.assertNotIn("maybe", "\n".join(dec.tldr_lines(self.conn)))

    def test_the_old_parameter_is_refused(self):
        self.add()
        for name, params in (("decision.edit", {"decision": "D-001", "maybe": True}),
                             ("decision.add", {"project": "none", "title": "T", "topics": ["x"], "author": "task-manager", "maybe": True})):
            with self.assertRaisesRegex(ValueError, "maybe"):
                self.do(name, **params)

    def test_the_rule_is_in_the_writing_texts(self):
        for text in (dec.HOW_FULL, dec.HOW_CORE):
            self.assertIn("a wish to carry out", text)
        self.assertIn("something else might be better", dec.HOW_FULL)


class TitleEdit(Env):
    """D-661: the task-manager changes the title of an owner's entry, and nothing else of it."""
    OTHER = "12345678-0000-0000-0000-00000000000f"
    TM = dict(actor=f"task-manager:{SID}", via="cli", autonomous=True, session=SID)

    def setUp(self):
        super().setUp()
        other = store.add_project(self.conn, "Other", None, os.path.join(self.tmp, "other"))
        store.update_project(self.conn, other["id"], manager_session=self.OTHER)
        self.conn.commit()
        self.add(project="AFClaude")                                        # D-001
        self.add("Night runs", "runs fill the night", topics=["runs"], judged={"D-001": "fits"})   # D-002: for all projects
        self.add("Other colour", "the other page is blue", project="Other", judged={"D-001": "fits", "D-002": "fits"})

    def test_the_task_manager_of_the_project_changes_the_title_with_audit(self):
        for did, who in (("D-001", self.TM), ("D-002", MCP),
                         ("D-003", dict(self.TM, actor=f"task-manager:{self.OTHER}", session=self.OTHER))):
            old = self.get(did)
            self.do("decision.edit", decision=did, title=f"Shorter {did}", **who)
            new = self.get(did)
            self.assertEqual((new["title"], new["words"], new["state"]), (f"Shorter {did}", old["words"], old["state"]))
            row = store.audit_log(self.conn, 1)[0]
            self.assertEqual((row["before"]["title"], row["after"]["title"]), (old["title"], f"Shorter {did}"))

    def test_another_projects_task_manager_is_refused(self):
        other = dict(self.TM, actor=f"task-manager:{self.OTHER}", session=self.OTHER)
        for did in ("D-001", "D-002"):
            with self.assertRaises(actions.Forbidden):
                self.do("decision.edit", decision=did, title="Changed", **other)
        with self.assertRaises(actions.Forbidden):
            self.do("decision.edit", decision="D-003", title="Changed", **self.TM)

    def test_a_mixed_or_other_edit_is_refused_as_a_whole(self):
        before = dict(self.get("D-001"))
        for extra in ({"scope": "x"}, {"status": "x"}, {"interpretation": "x"}, {"slug": "x"}, {"words": "x"},
                      {"summary": "x"}, {"date": "2026-01-01"}, {"source": "x"}):
            with self.assertRaisesRegex(actions.Forbidden, "title only.*nothing was changed", msg=extra):
                self.do("decision.edit", decision="D-001", title="Changed", **extra, **self.TM)
            with self.assertRaises(actions.Forbidden, msg=extra):
                self.do("decision.edit", decision="D-001", **extra, **self.TM)
        self.assertEqual(dict(self.get("D-001")), before)

    def test_the_length_rule_holds(self):
        with self.assertRaises(dec.TitleTooLong):
            self.do("decision.edit", decision="D-001", title=Writing.LONG, **self.TM)

    def test_nobody_else_autonomous_and_no_confirmed_entry(self):
        for actor in ("cli", f"mcp:{SID}"):
            with self.assertRaises(actions.Forbidden, msg=actor):
                self.do("decision.edit", decision="D-001", title="Changed", actor=actor, autonomous=True)
        with self.assertRaises(actions.Proposed):
            self.do("decision.edit", decision="D-001", title="Changed", actor=f"agent:{SID}:w1", autonomous=True,
                    session=SID)
        self.assertEqual(self.get("D-001")["title"], "Export button colour")
        self.conn.execute("UPDATE decisions SET author = 'task-manager', confirmed_at = 'x' WHERE id = 'D-001'")
        self.conn.commit()
        with self.assertRaises(actions.Forbidden):
            self.do("decision.edit", decision="D-001", title="Changed", **self.TM)

    def test_the_owner_changes_it_as_before(self):
        self.do("decision.edit", decision="D-001", title="Changed", scope="x")
        self.assertEqual(self.get("D-001")["title"], "Changed")


class ExpireOnTheOwnersYes(Env):
    """D-286 / D-104: an autonomous task-manager moves an owner's entry to the history on the owner's own yes."""
    YES = "Yes, move all ten to the history"

    def setUp(self):
        super().setUp()
        self.add()
        self.q = store.ask_question(self.conn, "May they go to the history?", "AFClaude", SID, "Ten old decisions")

    def message(self, created_by="owner", **kw):
        m = store.add_inbox(self.conn, self.YES, SID, created_by, **kw)
        self.conn.commit()
        return f"inbox:{m['id']}"

    def expire(self, ref, words=YES, **who):
        return self.do("decision.expire", decision="D-001", words=words, ref=ref, **(who or MCP))

    def moved(self, origin):
        r = self.expire(self.message(question_id=self.q["id"], origin=origin))
        for part in ("expired: owner", self.YES, f"question #{self.q['id']}"):
            self.assertIn(part, r["reason"])
        row = store.audit_log(self.conn, 1)[0]
        self.assertEqual((row["before"]["words"], row["after"]["reason"]), (OLD, r["reason"]))
        self.assertIsNone(self.get("D-001"))

    def test_the_owners_typed_words_move_it_and_the_audit_row_says_why(self):
        self.moved("typed")

    def test_the_owners_answer_click_counts_too(self):
        self.moved("option")

    def test_refused_without_the_owners_own_words(self):
        mine, other = self.message(), self.message(created_by="cli-not-owner")
        for ref, words in ((mine, "Yes, move all eleven"), (other, self.YES), ("inbox:999", self.YES)):
            with self.assertRaises(actions.Forbidden, msg=(ref, words)):
                self.expire(ref, words)
        with self.assertRaisesRegex(actions.Forbidden, "D-278"):
            self.do("decision.expire", decision="D-001", **MCP)
        with self.assertRaisesRegex(ValueError, "together"):
            self.do("decision.expire", decision="D-001", words=self.YES, **MCP)
        self.assertIsNotNone(self.get("D-001"))

    def test_a_worker_and_an_unnamed_session_never(self):
        ref = self.message()
        with self.assertRaises(actions.Proposed):
            self.expire(ref, actor=f"agent:{SID}:w1", via="cli", autonomous=True, session=SID)
        with self.assertRaisesRegex(actions.Forbidden, "task-manager's alone"):
            self.expire(ref, actor="cli", via="cli", autonomous=True)
        self.assertIsNotNone(self.get("D-001"))


class Writing(Env):
    LONG = "The export button is always green and never red, on the list page and on every other one, always"

    def test_a_long_title_is_refused_and_never_cut(self):
        with self.assertRaisesRegex(dec.TitleTooLong, "at most 80"):
            self.add(self.LONG)
        self.assertEqual(store.list_decision_entries(self.conn), [])
        self.add()
        with self.assertRaises(dec.TitleTooLong):
            self.do("decision.edit", decision="D-001", title=self.LONG)

    def test_an_area_is_printed_whole(self):
        self.add()
        self.add("Night runs", "runs fill the night", topics=["runs"], keywords=["night"])
        text = dec.area_text(store.list_decision_entries(self.conn), ["buttons"])
        first = text.splitlines()[0]
        self.assertRegex(first, r"^Area buttons, page 1 of 1: 1 current decisions, \d+ characters follow\.$")
        self.assertIn(OLD, text)
        self.assertNotIn("Night runs", text)


class Coverage(Env):
    MSG = "keep the titles short. and maybe\nshow the keywords too! ok. what time is it?"

    def test_parts_no_quote_covers(self):
        self.assertEqual(decision_coverage.uncovered(self.MSG, ["keep the titles short"]),
                         ["and maybe", "show the keywords too", "what time is it"])
        self.assertEqual(decision_coverage.uncovered("make it red and also move it to the left",
                                                     ['make it red" ... "to the left']), ["and also move it"])

    def test_add_lists_what_is_left_and_it_is_marked(self):
        m = store.add_inbox(self.conn, self.MSG, SID, "owner")
        self.conn.commit()
        ref = f"inbox:{m['id']}"
        r = self.add("Titles", "keep the titles short", **MCP)
        self.assertEqual([x["text"] for x in r["uncovered"]], ["and maybe", "show the keywords too", "what time is it"])
        since = store.parse_iso("2020-01-01T00:00:00.000Z")
        (row,) = actions.decision_uncovered(self.conn, since)
        self.assertEqual((row["ref"], len(row["parts"])), (ref, 3))
        with self.assertRaisesRegex(ValueError, "not both and not neither"):
            self.do("decision.covered", ref=ref)
        self.do("decision.covered", ref=ref, nothing="a question", parts=[row["parts"][2]["part"]])
        self.do("decision.covered", ref=ref, decision="D-001")
        self.assertEqual(actions.decision_uncovered(self.conn, since), [])
        with self.assertRaisesRegex(ValueError, "no open part"):
            self.do("decision.covered", ref=ref, nothing="again")


class OldDatabase(Env):
    def test_a_database_without_the_new_column_and_table_reads_and_migrates(self):
        self.add()
        self.conn.execute("DROP TABLE decision_conflicts")
        self.conn.execute("DROP TABLE decision_coverage")
        sql = self.conn.execute("SELECT sql FROM sqlite_master WHERE name = 'decisions'").fetchone()[0]
        cols = ", ".join(r[1] for r in self.conn.execute("PRAGMA table_info(decisions)") if r[1] != "firmness")
        self.assertIn(", firmness TEXT", sql)                # this host's SQLite has no DROP COLUMN
        self.conn.executescript("ALTER TABLE decisions RENAME TO old;" + sql.replace(", firmness TEXT", "")
                                + f"; INSERT INTO decisions({cols}) SELECT {cols} FROM old; DROP TABLE old;")
        self.conn.commit()
        self.assertEqual(store.decision_conflicts(self.conn), [])
        self.assertEqual(self.get("D-001")["conflicts"], [])
        again = store.connect(self.db)
        self.addCleanup(again.close)
        self.assertIsNone(store.get_decision_entry(again, "D-001").get("firmness"))
        self.assertEqual(store.decision_conflicts(again), [])


class Visibility(Env):
    def test_another_projects_entry_is_not_shown_or_judged(self):
        other = store.add_project(self.conn, "Other", None, os.path.join(self.tmp, "other"))
        self.conn.commit()
        self.add(project=other["name"])
        r = self.add("Export button red", NEW, project="AFClaude", author="task-manager", **MCP)
        self.assertNotIn("judged", r)
        with self.assertRaises(LookupError) as cm:
            self.add("Export button blue", "blue", project="AFClaude", author="task-manager",
                     judged={"D-001": "fits"}, **MCP)
        self.assertNotIn(OLD, str(cm.exception))


class CliEnv(Env):
    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tasks.main(["--db", self.db, "decision", *argv])
        return code, out.getvalue(), err.getvalue()


class Cli(CliEnv):
    def test_refusal_gives_the_command_then_conflict_and_resolve(self):
        base = ["add", "--project", "none", "--topic", "buttons", "--author", "owner", "--keyword", "export", "--title"]
        self.assertEqual(self.cli(*base, "Export button colour", "--words", OLD)[0], 0)
        code, _, err = self.cli(*base, "Export button red", "--words", NEW)
        self.assertEqual(code, 1)
        self.assertIn("Repeat with:", err)
        self.assertIn("'Export button red'", err)
        self.assertIn("--judge D-001=VERDICT", err)
        code, out, _ = self.cli(*base, "Export button red", "--words", NEW, "--judge", "D-001=conflicts")
        self.assertEqual(code, 0)
        self.assertIn("OPEN CONFLICT with D-001", out)
        self.assertIn("(OPEN CONFLICT with D-001", self.cli("show", "D-002")[1])
        self.assertIn("[OPEN CONFLICT with D-002]", self.cli("tldr")[1])
        qid = store.decision_conflicts(self.conn)[0]["question_id"]
        self.assertEqual(self.cli("ask", "D-001", "D-002")[0], 1)
        self.do("question.answer", task_id=qid, answer="what do you mean?")
        code, out, _ = self.cli("ask", "D-001", "D-002", "--note", "the list button")
        self.assertEqual(code, 0)
        self.assertIn("asked again", out)
        for argv in (["edit", "D-001", "--maybe"], ["edit", "D-001", "--firm"],
                     ["add", "--project", "none", "--topic", "x", "--author", "owner", "--title", "T", "--words", OLD, "--maybe"]):
            with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                tasks.main(["--db", self.db, "decision", *argv])
            self.assertIn("was removed (D-661)", err.getvalue())
        code, out, _ = self.cli("resolve", "D-001", "D-002", "--keep", "D-002")
        self.assertEqual((code, self.get("D-001")), (0, None))


class CliWriting(CliEnv):
    def test_help_refusal_long_titles_and_area(self):
        with mock.patch.dict(os.environ, {"COLUMNS": "200"}), contextlib.redirect_stdout(io.StringIO()) as out, \
                self.assertRaises(SystemExit):
            tasks.main(["decision", "add", "--help"])
        self.assertIn("Writing a decision", out.getvalue())
        code, _, err = self.cli("add", "--topic", "buttons", "--author", "owner", "--words", OLD, "--title",
                                Writing.LONG)
        self.assertEqual(code, 1)
        for part in ("Writing a decision", "Repeat with:", "'SHORTER TITLE'", OLD):
            self.assertIn(part, err)
        self.add()
        self.conn.execute("UPDATE decisions SET title = ?", (Writing.LONG,))
        self.conn.commit()
        self.assertIn(f"D-001 ({len(Writing.LONG)})", self.cli("long-titles")[1])
        self.assertIn(OLD, self.cli("area", "buttons")[1])
        self.assertEqual(self.cli("area", "nothing-such")[0], 1)


class Workers(Env):
    """D-619 / D-182: whatever a worker tries, it becomes a proposal or is refused; nothing counts at once."""
    AGENT = f"agent:{SID}:w1"

    def setUp(self):
        super().setUp()
        self.add()
        self.before = [dict(r) for r in self.conn.execute("SELECT * FROM decisions")]

    def unchanged(self):
        self.assertEqual([dict(r) for r in self.conn.execute("SELECT * FROM decisions")], self.before)

    def test_the_actions_only_propose(self):
        calls = [("decision.add", {"project": "none", "title": "Mine", "topics": ["x"], "author": "task-manager"}),
                 ("decision.edit", {"decision": "D-001", "title": "Changed"}),
                 ("decision.delete", {"decision": "D-001", "reason": "x"}),
                 ("decision.expire", {"decision": "D-001"}),
                 ("decision.keywords", {"decision": "D-001", "op": "add", "keywords": ["k"]}),
                 ("decision.topics", {"decision": "D-001", "op": "add", "topics": ["k"]}),
                 ("decision.judge", {"decision": "D-001", "other": "D-002", "verdict": "conflicts"})]
        for name, params in calls:
            with self.assertRaises(actions.Proposed, msg=name):
                self.do(name, actor=self.AGENT, autonomous=True, session=SID, **params)
        with self.assertRaises(actions.Forbidden):
            self.do("decision.confirm", decision="D-001", actor=self.AGENT, autonomous=True, session=SID)
        self.unchanged()

    def test_the_cli_of_a_task_managers_worker(self):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SID, "AFCLAUDE_AGENT_ID": "w1"}
        for argv in (["add", "--project", "none", "--title", "Mine", "--topic", "x", "--author", "task-manager"],
                     ["delete", "D-001", "--reason", "x"]):
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                tasks.main(["--db", self.db, "decision", *argv])
            self.assertIn("proposed as P-", out.getvalue())
        self.unchanged()

    def test_the_hook_names_a_worker_for_decision_writes_in_every_mode(self):
        for mode in ("default", "bypassPermissions"):
            for cmd in ("python3 tasks.py decision add --title x", "cd /x && python3 tasks.py --db d decision delete D-1",
                        "python3 tasks.py review 3 approve", "afclaude tasks decision edit D-1"):
                out = identity_hook.bash_output({"agent_id": "w1", "permission_mode": mode,
                                                 "tool_input": {"command": cmd}})
                self.assertIn("AFCLAUDE_AGENT_ID=w1", json.dumps(out), (mode, cmd))
        self.assertIsNone(identity_hook.bash_output({"agent_id": "w1", "permission_mode": "default",
                                                     "tool_input": {"command": "python3 tasks.py decision show D-1"}}))


class Mcp(Env):
    def test_a_workers_call_only_proposes(self):
        import asyncio
        import mcp_server as ms
        self.add()
        token = ms.STAMP.set({"session": SID, "agent": "w1"})
        self.addCleanup(ms.STAMP.reset, token)
        with mock.patch.object(ms, "db", lambda: store.connect(self.db)), \
                mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": SID}):
            out = asyncio.run(ms.tool_errors(ms.afclaude_decisions)("propose", project="none", title="A worker's",
                                                                        topics=["x"]))
        self.assertTrue(json.loads(out)["proposed"], out)
        self.assertEqual(len(store.list_decision_entries(self.conn)), 1)

    def add_answer(self, qid, text):
        self.do("question.answer", task_id=qid, answer=text)

    def test_record_refusal_conflict_and_marks(self):
        import asyncio
        import mcp_server as ms
        from mcp.server.mcpserver.exceptions import ToolError
        self.add()
        with self.assertRaisesRegex(ToolError, r"removed \(D-661\)"):
            asyncio.run(ms.server.call_tool("afclaude_decisions", {"action": "find", "maybe": True}))
        with mock.patch.object(ms, "db", lambda: store.connect(self.db)):
            def call(*a, **kw):
                return json.loads(asyncio.run(ms.afclaude_decisions(*a, **kw)))
            kw = dict(project="none", title="Export button red", topics=["buttons"], keywords=["export"], words="as I read it")
            with self.assertRaisesRegex(ToolError, "NOT SAVED"):
                call("propose", **kw)
            r = call("propose", judged={"D-001": "conflicts"}, **kw)
            self.assertIn("D-001", r["conflict_questions"])
            qid = store.decision_conflicts(self.conn)[0]["question_id"]
            self.add_answer(qid, "older")
            self.assertIn("OPEN CONFLICT", call("show", id="D-001")["title"])
            self.assertTrue(call("ask", id="D-001", other="D-002")["question_id"])
            self.assertIn("(proposed): D-002", asyncio.run(ms.afclaude_decisions("area", topics=["buttons"])))
            with self.assertRaisesRegex(ToolError, "at most 80"):
                call("propose", **dict(kw, title=Writing.LONG))
            shown = call("show", id="D-001")
            self.assertIn("[OPEN CONFLICT with D-002]", shown["title"])
            self.assertEqual(len(shown["marks"]), 1)
            new = self.add("Export icon", "a small arrow on it",
                           judged={"D-001": "fits", "D-002": "fits"})["id"]
            self.assertEqual(call("judge", id=new, judged={"D-001": "refines"})["verdict"], "refines")


if __name__ == "__main__":
    unittest.main()
