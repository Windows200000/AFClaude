#!/usr/bin/env python3
"""Notices for the owner on the dashboard (D-306): the table and actions (notice.post /
notice.dismiss, audited), the review docs' own notices (doc.set / doc.sync of review:*), the
inbox view, and the CLI. The inbox API's dismiss route and the page: test_inbox.py; the MCP
tool: test_mcp_server.py."""
import json
import os
import sys
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402  (hermetic: a temp DB; before the AFClaude imports)
import actions  # noqa: E402
import inbox  # noqa: E402
import models  # noqa: E402
import usage_sampler  # noqa: E402
import permissions  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402

REVIEW = """# Usage review 2026-11-01: the prediction model

Analyst run 2026-11-01. Data: the DB only.

## Summary
- H1: predictor_v2 under-predicts by 6 weekly-% (pacing.py:120, commit 986ed7d).

## For the owner: The usage forecast is a bit low
The forecast guessed your weekly use about 6 points too low on average.
A longer look-back of four weeks fixes most of it.

## 1. Baseline
numbers
"""


class Env(unittest.TestCase):
    def setUp(self):
        testenv.fresh_db(self)
        self.conn = store.connect()
        self.addCleanup(self.conn.close)
        self.p = store.add_project(self.conn, "Proj")

    def do(self, action, /, actor="cli", via="cli", **params):
        return actions.perform(self.conn, action, params, actor=actor, via=via)

    def audit(self, nid):
        return store.audit_log(self.conn, 20, "notice", nid)


class Notices(Env):
    def test_post_list_dismiss(self):
        n = self.do("notice.post", title="Night run done", text="All 4 stages finished.\nNo errors.", project="Proj")
        self.assertEqual((n["title"], n["text"], n["project_name"], n["created_by"], n["dismissed_at"]),
                         ("Night run done", "All 4 stages finished.\nNo errors.", "Proj", "cli", None))
        m = self.do("notice.post", title="Plain", text="not about a project", actor="cli", via="mcp")
        self.assertIsNone(m["project_id"])
        self.assertEqual([x["id"] for x in store.list_notices(self.conn)], [n["id"], m["id"]])
        d = self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=n["id"])
        self.assertIsNotNone(d["dismissed_at"])
        self.assertEqual([x["id"] for x in store.list_notices(self.conn)], [m["id"]])
        self.assertEqual(len(store.list_notices(self.conn, include_dismissed=True)), 2)
        with self.assertRaises(store.InvalidTransition):                      # once
            self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=n["id"])
        with self.assertRaises(store.NotFound):
            self.do("notice.dismiss", notice_id=999)
        rows = self.audit(n["id"])
        self.assertEqual([(r["action"], r["actor"]) for r in rows], [("notice.dismiss", "owner"), ("notice.post", "cli")])
        self.assertEqual(rows[0]["before"], {"dismissed_at": None})

    def test_checks(self):
        for title, text, msg in (("", "x", "title"), ("a\nb", "x", "one line"), ("t" * 201, "x", "one line"),
                                 ("t", "", "text"), ("t", "x" * 4001, "too long"), (None, "x", "title")):
            with self.subTest(title=title), self.assertRaisesRegex(ValueError, msg):
                self.do("notice.post", title=title, text=text)
        with self.assertRaises(store.NotFound):
            self.do("notice.post", title="t", text="x", project="nope")
        self.assertEqual(store.list_notices(self.conn, include_dismissed=True), [])

    def test_unreadable_notices_are_refused(self):
        """D-345/D-347: ids, commands, file names, hashes, branch names, code names and a
        'Nothing to do' line are refused with what to rephrase; plain words pass."""
        bad = ("Answer D-345 first", "see #91", "run tasks.py resume", "fails in store.py:4797", "merged 986ed7d",
               "branch work/AFClaude-wt-notices-n1 is ready", "Merge branch x", "notice_post failed", "finding H1",
               "The run finished.\nNothing to do.\n", "uses git merge main")
        for text in bad:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "owner can't read it"):
                self.do("notice.post", title="Run done", text=text)
        with self.assertRaisesRegex(ValueError, "title: 'P-12'"):
            self.do("notice.post", title="About P-12", text="plain")
        self.assertEqual(store.list_notices(self.conn, include_dismissed=True), [])
        ok = ("The night run finished all four stages. You can open the preview and tell me what to change.",
              "Costs rose 12% (3 of 25 runs). Nothing here needs a hash or path, plan A/B.",
              "Version 2.0.1 of the page is live at 10:30; the end-to-end check passed.")
        for text in ok:
            with self.subTest(text=text):
                self.do("notice.post", title="Plain news", text=text)

    def test_dismiss_is_the_owners(self):
        n = self.do("notice.post", title="t", text="x")
        with self.assertRaises(actions.Forbidden):
            actions.perform(self.conn, "notice.dismiss", {"notice_id": n["id"]}, actor="mcp", via="mcp",
                            autonomous=True)
        tm = "aaaaaaaa-0000-4000-8000-000000000001"
        store.update_project(self.conn, self.p["id"], manager_session=tm)
        self.conn.commit()
        self.do("notice.post", title="the task-manager may post", text="x", project="Proj", actor="task-manager:" + tm,
                via="mcp")

    def test_the_task_manager_dismisses_its_own_out_of_date_ones(self):
        """D-564: its project's notices, with a reason; the audit row and the past items keep it."""
        tm, other = "aaaaaaaa-0000-4000-8000-000000000001", "bbbbbbbb-0000-4000-8000-000000000002"
        store.update_project(self.conn, "Proj", manager_session=tm)
        store.add_project(self.conn, "Else")
        store.update_project(self.conn, "Else", manager_session=other)
        self.conn.commit()
        n = self.do("notice.post", title="Storage full", text="x", project="Proj")
        wide = self.do("notice.post", title="Wide", text="x")

        def go(sid, nid=n["id"], actor="task-manager:", **params):
            return self.do("notice.dismiss", actor=actor + sid, via="cli", notice_id=nid, **params)

        with self.assertRaises(actions.Forbidden):
            go(other, reason="old")
        with self.assertRaises((actions.Forbidden, actions.Proposed)):
            go(tm, actor="agent:", reason="old")
        with self.assertRaises(actions.Forbidden):                    # install-wide: AFClaude's task-manager only
            go(tm, wide["id"], reason="old")
        newer = self.do("notice.post", title="Storage low", text="x", project="Proj")
        for params in ({"reason": "old"}, {"solved": True}, {"reason": " ", "solved": True},
                       {"reason": "old", "solved": True, "replaced_by": newer["id"]}):
            with self.assertRaisesRegex(ValueError, "no longer holds"):
                go(tm, **params)
        elsewhere = self.do("notice.post", title="Other", text="x", project="Else")
        for bad in (n["id"], elsewhere["id"]):
            with self.assertRaisesRegex(store.InvalidTransition, "can't replace"):
                go(tm, reason="old", replaced_by=bad)
        with self.assertRaisesRegex(ValueError, "plain words"):
            go(tm, reason="see tasks.py", solved=True)
        self.assertIsNone(store.get_notice(self.conn, n["id"])["dismissed_at"])
        self.assertIsNotNone(go(tm, reason="There is room again.", solved=True)["dismissed_at"])
        row = self.audit(n["id"])[0]
        self.assertEqual((row["action"], row["actor"], row["after"]["dismiss_reason"], row["after"]["solved"]),
                         ("notice.dismiss", "task-manager:" + tm, "There is room again.", True))
        item = next(i for i in inbox.past(self.conn)["items"] if i["kind"] == "notice")
        self.assertEqual((item["title"], item["parts"][1]["text"]),
                         ("Storage full", "Solved: There is room again."))
        with mock.patch.object(permissions, "afclaude_project_id", return_value=self.p["id"]):
            self.assertIsNotNone(go(tm, wide["id"], reason="Out of date.", replaced_by=newer["id"])["dismissed_at"])
        self.assertEqual(self.audit(wide["id"])[0]["after"]["replaced_by"], newer["id"])

    def test_post_replaces_in_one_go(self):
        tm = "aaaaaaaa-0000-4000-8000-000000000001"
        store.update_project(self.conn, "Proj", manager_session=tm)
        self.conn.commit()
        old = self.do("notice.post", title="Storage full", text="x", project="Proj")

        def post(**params):
            return self.do("notice.post", actor="task-manager:" + tm, title="Storage almost full", text="y",
                           project="Proj", **params)

        with self.assertRaisesRegex(ValueError, "no longer holds"):
            post(replaces=old["id"])
        self.assertEqual([x["id"] for x in store.list_notices(self.conn)], [old["id"]])     # nothing was posted
        with self.assertRaisesRegex(ValueError, "goes with replaces"):
            post(reason="Old.")
        new = post(replaces=old["id"], reason="The state changed.")
        self.assertEqual([x["id"] for x in store.list_notices(self.conn)], [new["id"]])
        row = self.audit(old["id"])[0]
        self.assertEqual((row["action"], row["after"]["replaced_by"], row["after"]["dismiss_reason"]),
                         ("notice.dismiss", new["id"], "The state changed."))
        item = next(i for i in inbox.past(self.conn)["items"] if i["kind"] == "notice")
        self.assertEqual(item["parts"][1]["text"], "Replaced by a newer notice: Storage almost full")

    def test_the_task_manager_leaves_a_warning_that_still_holds(self):
        self.assertEqual((usage_sampler.UNPRICED_SOURCE, models.TROUBLE_SOURCE),
                         ("sampler:unpriced-model:", "models:trouble:"))
        tm = "aaaaaaaa-0000-4000-8000-000000000001"
        store.update_project(self.conn, "Proj", manager_session=tm)
        self.conn.commit()
        n = self.do("notice.post_once", actor="runner:sampler", via="runner", title="t", text="x",
                    source="sampler:unpriced-model:nobody-knows-1")["notice"]
        with mock.patch.object(permissions, "afclaude_project_id", return_value=self.p["id"]):
            with self.assertRaisesRegex(store.InvalidTransition, "still holds"):
                self.do("notice.dismiss", actor="task-manager:" + tm, notice_id=n["id"], reason="Old.", solved=True)
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=n["id"])

    def test_post_once_per_source(self):
        """D-382: a runner's notice once per source; an existing one, shown or dismissed, stays as it is."""
        got = self.do("notice.post_once", actor="runner:sampler", via="runner", title="A new model", text="plain",
                      source="sampler:x")
        n = got["notice"]
        self.assertTrue(got["posted"])
        self.assertEqual((n["source"], n["project_id"], n["created_by"]), ("sampler:x", None, "runner:sampler"))
        self.assertEqual([a["action"] for a in self.audit(n["id"])], ["notice.post_once"])
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=n["id"])
        again = self.do("notice.post_once", actor="runner:sampler", via="runner", title="changed", text="other",
                        source="sampler:x")
        self.assertFalse(again["posted"])
        self.assertEqual((again["notice"]["id"], again["notice"]["title"]), (n["id"], "A new model"))
        self.assertIsNotNone(again["notice"]["dismissed_at"])
        self.assertEqual(len(self.audit(n["id"])), 2)                 # the post and the dismiss: the no-op has none
        with self.assertRaisesRegex(ValueError, "can't read it"):
            self.do("notice.post_once", actor="runner:sampler", via="runner", title="t", text="see usage_sampler.py",
                    source="sampler:y")
        with self.assertRaisesRegex(ValueError, "source"):
            self.do("notice.post_once", actor="runner:sampler", via="runner", title="t", text="x", source=" ")

    def test_inbox_view_lists_the_shown_notices(self):
        n = self.do("notice.post", title="Night run done", text="**ok**", project="Proj")
        gone = self.do("notice.post", title="old", text="x")
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=gone["id"])
        v = inbox.view(self.conn)
        self.assertEqual([(x["id"], x["title"], x["text"], x["project"], x["source"]) for x in v["notices"]],
                         [(n["id"], "Night run done", "**ok**", "Proj", None)])
        self.assertTrue(v["notices"][0]["posted_berlin"])


class Replies(Env):
    """D-409: the owner replies to a notice; one thread per notice, in the notice's card until it is dismissed."""
    SID = "bbbbbbbb-2222-4333-8444-555555555555"

    def setUp(self):
        super().setUp()
        store.update_project(self.conn, "Proj", manager_session=self.SID)
        self.n = self.do("notice.post", title="The backup failed", text="The disk is **full**.\nFree some space.",
                         project="Proj")

    def post(self, text, **params):
        return self.do("inbox.post", actor="owner", via="dashboard", text=text,
                       **(params or {"notice": self.n["id"]}))

    def answer(self, mid, text="Done, I freed it."):
        self.do("inbox.triage", actor="runner:inbox", via="runner", message_id=mid, verdict="now", reason="r")
        self.do("inbox.deliver", actor="runner:inbox", via="runner", message_id=mid, plan="send-keys")
        return self.do("inbox.reply", message_id=mid, answer=text)

    def card(self):
        v = inbox.view(self.conn)
        return v, v["notices"][0]["thread"]

    def test_a_block_to_copy_comes_through_unchanged(self):
        """D-680: backticks and line breaks reach the store as written, for a notice, a question and a reply."""
        text = "Sign in:\n\n```\nCLAUDE_CONFIG_DIR='/a b/.claude' claude auth login\n```\n\nDone."
        n = self.do("notice.post", title="Sign in", text=text)
        self.assertEqual(store.notice_row(self.conn, n["id"])["text"], text)
        q = self.do("task.ask", question=text, title="Sign in", project="Proj")
        self.assertIn(text, [v for v in dict(q).values() if isinstance(v, str)])
        m = self.post("how?")
        mid = m["id"]
        self.answer(mid, text)
        self.assertIn(text, [r["text"] for r in inbox.message_view(store.get_inbox(self.conn, mid))["replies"]])

    def test_the_reply_goes_to_the_notices_project_with_the_notice_quoted(self):
        m = self.post("How much space?")
        self.assertEqual((m["session_id"], m["notice_id"], m["parent_id"], m["status"]),
                         (self.SID, self.n["id"], None, "pending"))
        about = inbox.question_about(self.conn, m)
        self.assertEqual(about, f"reply to the dashboard notice #{self.n['id']}, which read (not the owner's words): "
                                '"The backup failed: The disk is **full**. ⏎ Free some space."')
        long = inbox.question_about(self.conn, dict(m, notice_quote=json.dumps({"title": "T", "text": "x" * 2000})))
        self.assertIn("x" * inbox.NOTICE_QUOTE_MAX + "... (cut; the full text: python3 tasks.py notice list --all)", long)
        self.assertNotIn("x" * (inbox.NOTICE_QUOTE_MAX + 1), long)
        self.assertEqual(inbox.question_about(self.conn, m, short=True),
                         f"reply to the dashboard notice #{self.n['id']} \"The backup failed\"")

    def test_the_thread_is_in_the_notices_card_and_waits_until_answered(self):
        m = self.post("How much space?")
        v, t = self.card()
        self.assertEqual((v["messages"], v["threads"], t["id"], t["waiting"], v["busy"]), ([], [], m["id"], True, True))
        self.assertEqual([(r["text"], r["waiting"]) for r in t["rows"]], [("How much space?", True)])
        self.answer(m["id"])
        v, t = self.card()
        self.assertEqual((v["messages"], v["threads"], t["waiting"]), ([], [], False))
        self.assertEqual(t["rows"][0]["answer"], "Done, I freed it.")

    def test_a_second_reply_is_a_follow_up_in_the_same_thread(self):
        first = self.post("How much space?")
        second = self.post("And when?")                                   # not answered yet: still one thread
        self.assertEqual((second["parent_id"], second["notice_id"], second["session_id"]),
                         (first["id"], None, self.SID))
        about = inbox.question_about(self.conn, second)
        self.assertIn(f"inbox #{first['id']}, which you have not answered yet", about)
        self.assertIn(f"the thread is about the dashboard notice #{self.n['id']}", about)
        self.assertIn("The disk is **full**.", about)
        self.answer(first["id"])
        third = self.post("Thanks, one more.", parent=first["id"])         # the thread's own follow-up path too
        self.assertIn(f"follow-up to your reply on inbox #{first['id']}", inbox.question_about(self.conn, third))
        self.assertIn("The backup failed", inbox.question_about(self.conn, third))
        v, t = self.card()
        self.assertEqual(([r["id"] for r in t["rows"]], v["threads"]),
                         ([first["id"], second["id"], third["id"]], []))

    def test_what_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no project, session or parent"):
            self.post("x", notice=self.n["id"], parent=1)
        with self.assertRaisesRegex(ValueError, "no project, session or parent"):
            self.post("x", notice=self.n["id"], project="Proj")
        with self.assertRaises(store.NotFound):
            self.post("x", notice=999)
        m = self.post("Hello")
        self.answer(m["id"])
        with self.assertRaisesRegex(store.InvalidTransition, "dismiss the notice"):
            self.do("inbox.dismiss", actor="owner", via="dashboard", message_id=m["id"])
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"])
        with self.assertRaisesRegex(store.InvalidTransition, "was dismissed"):
            self.post("too late")

    def test_an_install_wide_notice_goes_to_the_afclaude_project(self):
        n = self.do("notice.post", title="Login expired", text="Please log in again.")
        with mock.patch.object(permissions, "afclaude_project_id", return_value=None):
            with self.assertRaisesRegex(ValueError, "nowhere to send"):
                self.post("ok?", notice=n["id"])
        with mock.patch.object(permissions, "afclaude_project_id", return_value=self.p["id"]):
            m = self.post("ok?", notice=n["id"])
        self.assertEqual((m["session_id"], m["notice_id"]), (self.SID, n["id"]))

    def test_the_task_manager_waits_for_the_owners_reply_to_be_answered(self):
        m = self.post("How much space?")
        def go():
            return self.do("notice.dismiss", actor="task-manager:" + self.SID, notice_id=self.n["id"], reason="Old.", solved=True)
        with self.assertRaisesRegex(store.InvalidTransition, "without an answer"):
            go()
        self.answer(m["id"])
        self.assertIsNotNone(go()["dismissed_at"])
        items = [i for i in inbox.past(self.conn)["items"] if i["kind"] in ("thread", "notice")]
        self.assertEqual([(i["kind"], i["parts"][-1]["text"]) for i in items],
                         [("thread", "Solved: Old.")])

    def test_dismissing_an_answered_thread_takes_the_thread_along(self):
        m = self.post("How much space?")
        self.answer(m["id"])
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"])
        v = inbox.view(self.conn)
        self.assertEqual((v["notices"], v["threads"], v["messages"]), ([], [], []))
        self.assertIsNotNone(store.get_inbox(self.conn, m["id"])["dismissed_at"])
        self.assertEqual(store.audit_log(self.conn, 5, "inbox", m["id"])[0]["action"], "inbox.dismiss")
        past = [p for p in inbox.past(self.conn)["items"] if p["kind"] == "thread"]
        self.assertEqual([(p["title"], [x["who"] for x in p["parts"]]) for p in past],
                         [("The backup failed", ["notice", "you", "task-manager"])])
        self.assertIn("Free some space.", past[0]["parts"][0]["text"])

    def test_dismissing_while_waiting_keeps_the_thread_as_a_card(self):
        m = self.post("How much space?")
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"])
        self.assertIsNone(store.get_inbox(self.conn, m["id"])["dismissed_at"])
        v = inbox.view(self.conn)
        self.assertEqual((v["notices"], [x["text"] for x in v["messages"]]), ([], ["How much space?"]))
        self.answer(m["id"])
        v = inbox.view(self.conn)
        self.assertEqual([(t["id"], t["notice"]["title"]) for t in v["threads"]], [(m["id"], "The backup failed")])
        self.do("inbox.dismiss", actor="owner", via="dashboard", message_id=m["id"])   # now like any thread
        self.assertEqual(inbox.view(self.conn)["threads"], [])

    def test_a_failed_follow_up_keeps_the_thread_as_a_card(self):
        a = self.post("How much space?")
        self.answer(a["id"])
        b = self.post("And the old backups?")
        self.do("inbox.triage", actor="runner:inbox", via="runner", message_id=b["id"], verdict="now", reason="r")
        self.do("inbox.fail", actor="runner:inbox", via="runner", message_id=b["id"], error="session gone")
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"])
        self.assertIsNone(store.get_inbox(self.conn, a["id"])["dismissed_at"])
        v = inbox.view(self.conn)
        self.assertEqual([(r["text"], r["status"]) for t in v["threads"] for r in t["rows"]],
                         [("How much space?", "answered"), ("And the old backups?", "error")])

    def test_a_reply_the_card_did_not_show_keeps_the_thread(self):
        m = self.post("How much space?")
        self.answer(m["id"])
        with self.assertRaises(ValueError):
            self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"], seen=-1)
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"], seen=0)   # a stale card
        self.assertIsNone(store.get_inbox(self.conn, m["id"])["dismissed_at"])
        self.assertEqual([t["id"] for t in inbox.view(self.conn)["threads"]], [m["id"]])

    def test_a_card_that_showed_every_reply_takes_the_thread_along(self):
        m = self.post("How much space?")
        self.answer(m["id"])
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"], seen=1)
        self.assertIsNotNone(store.get_inbox(self.conn, m["id"])["dismissed_at"])

    def test_the_quote_is_the_notice_as_it_stood_when_the_owner_wrote(self):
        m = self.post("How much space?")
        store.update_notice(self.conn, self.n["id"], text="Shall I delete all old backups?")
        self.assertIn("Free some space.", inbox.question_about(self.conn, m))
        self.assertNotIn("old backups", inbox.question_about(self.conn, m))
        self.answer(m["id"])
        f = self.post("Which ones?")                              # written after the change: it quotes the new text
        self.assertIn("old backups", inbox.question_about(self.conn, f))
        self.answer(f["id"], "The oldest.")
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=self.n["id"])
        parts = [p for p in inbox.past(self.conn)["items"] if p["kind"] == "thread"][0]["parts"]
        self.assertEqual([x["who"] for x in parts],
                         ["notice", "you", "task-manager", "notice", "you", "task-manager"])
        self.assertIn("Free some space.", parts[0]["text"])
        self.assertIn("old backups", parts[3]["text"])

    def test_a_review_notice_refresh_keeps_the_thread(self):
        self.do("doc.set", project="Proj", name="review:2026-11-01", text=REVIEW)
        n = store.list_notices(self.conn)[1]
        m = self.post("Why?", notice=n["id"])
        self.do("doc.set", project="Proj", name="review:2026-11-01", text=REVIEW.replace("a bit low", "too low"))
        v = inbox.view(self.conn)
        self.assertEqual(v["notices"][1]["thread"]["id"], m["id"])
        self.assertIn("too low", v["notices"][1]["title"])


class ReviewOwnerPart(unittest.TestCase):
    def test_the_owner_section_only(self):
        title, s = actions.review_owner_part(REVIEW, "x")
        self.assertEqual(title, "The usage forecast is a bit low")
        self.assertEqual(s, "The forecast guessed your weekly use about 6 points too low on average.\n"
                            "A longer look-back of four weeks fixes most of it.")
        self.assertNotIn("H1", s)

    def test_none_without_a_plain_part(self):
        self.assertIsNone(actions.review_owner_part("# T\n\n## Summary\nH1 in store.py\n", "x"))
        self.assertIsNone(actions.review_owner_part("# T\n\n## For the owner\n\n## Next\nz\n", "x"))
        for nothing in ("Nothing for you.", "None.", "Nothing to report, all fine."):
            self.assertIsNone(actions.review_owner_part(f"# T\n\n## For the owner\n{nothing}\n\n## Next\nz\n", "x"), nothing)

    def test_section_ends_at_a_same_level_heading_not_a_deeper_one(self):
        t, s = actions.review_owner_part("# R\n\n### For the owner\nA\n#### Detail\nB\n### Next\nC\n", "x")
        self.assertEqual((t, s), ("R", "A\n#### Detail\nB"))          # no title after the heading: the report's

    def test_title_fallbacks_and_cut(self):
        self.assertEqual(actions.review_owner_part("## For the owner\nA\n", "fb")[0], "fb")
        body = "\n".join(f"- item {i} " + "x" * 80 for i in range(40))
        _, s = actions.review_owner_part("# T\n\n## For the owner\n" + body + "\n", "n")
        self.assertLessEqual(len(s), actions.REVIEW_SUMMARY_MAX)
        self.assertTrue(s.endswith(" \u2026"))
        _, s = actions.review_owner_part("# T\n\n## For the owner\n" + "y" * 5000 + "\n", "n")     # one long line: cut hard
        self.assertEqual(len(s), actions.REVIEW_SUMMARY_MAX)


class ReviewNotices(Env):
    def notices(self):
        return store.list_notices(self.conn, include_dismissed=True)

    def progress(self):
        doc = store.get_doc(self.conn, self.p["id"], "progress")
        return store.doc_render(self.conn, doc["id"]) if doc else ""

    def test_a_report_without_an_owner_part_posts_nothing(self):
        """D-347: the technical summary never reaches the page; the task-manager has the report."""
        self.do("doc.set", project="Proj", name="review:x", text="# R\n\n## Summary\n\nH1 in store.py:12, commit 986ed7d\n")
        self.assertEqual(self.notices(), [])
        self.do("doc.set", project="Proj", name="review:y", text="# R\n\n## For the owner\nNothing for you.\n")
        self.assertEqual(self.notices(), [])
        self.assertEqual(self.progress(), "")

    def test_a_full_address_may_end_in_a_file_name(self):
        """D-428: links are written as full addresses; a file name beside one is still refused."""
        link = "https://example.org/private/a_b/AFClaude-preview/index.html"
        for text in (f"Open it here: {link}", f"[Open the preview]({link})", f"{link}\n\nReply here."):
            self.assertEqual(actions.notice_unreadable("The preview is ready", text), [])
        for text in (f"{link} and index.html", "example.org/index.html", f"{link} [keepalive.py]"):
            self.assertEqual(len(actions.notice_unreadable("The preview is ready", text)), 1, text)

    def test_unreadable_owner_part_becomes_a_fixed_sentence(self):
        """The generated text gets notice_unreadable's check: no refusal (a runner must not crash), the
        original goes to the progress doc, never to the page."""
        self.do("doc.set", project="Proj", name="review:z",
                text="# R (branch k4a @ 986ed7d)\n\n## For the owner\nH1 in store.py:12 needs a fix, see D-300.\n")
        [n] = self.notices()
        self.assertEqual((n["title"], n["text"]), (actions.REVIEW_NOTICE_TITLE, actions.REVIEW_NOTICE_TEXT))
        self.assertEqual(actions.notice_unreadable(n["title"], n["text"]), [])
        prog = self.progress()
        self.assertIn("review:z", prog)
        self.assertIn("store.py:12", prog)
        self.assertIn("986ed7d", prog)
        self.assertEqual(len(store.audit_log(self.conn, 20, "doc", "Proj/progress")), 1)
        before = self.progress()
        self.do("doc.set", project="Proj", name="review:z",
                text="# R (branch k4a @ 986ed7d)\n\n## For the owner\nH1 in store.py:12 needs a fix, see D-300.\n\n## More\nx\n")
        self.assertEqual(self.progress(), before)                       # the same notice again: no new progress line
        self.assertEqual(len(self.notices()), 1)
        self.assertEqual([r["action"] for r in self.audit(n["id"])], ["notice.post"])

    def test_a_readable_title_and_unreadable_text_keep_the_title(self):
        self.do("doc.set", project="Proj", name="review:t", text="# R\n\n## For the owner: All good here\nSee file.py:3.\n")
        [n] = self.notices()
        self.assertEqual((n["title"], n["text"]), ("All good here", actions.REVIEW_NOTICE_TEXT))

    def test_doc_set_posts_then_refreshes(self):
        self.do("doc.set", project="Proj", name="review:2026-11-01", text=REVIEW)
        [n] = self.notices()
        self.assertEqual((n["title"], n["source"], n["project_name"], n["created_by"]),
                         ("The usage forecast is a bit low", "Proj/review:2026-11-01", "Proj", "cli"))
        self.assertIn("four weeks", n["text"])
        self.assertNotIn("H1", n["text"])
        self.assertEqual([r["action"] for r in self.audit(n["id"])], ["notice.post"])
        self.do("doc.set", project="Proj", name="review:2026-11-01", text=REVIEW)    # unchanged: no-op
        self.do("doc.set", project="Proj", name="review:2026-11-01", text=REVIEW.replace("four weeks", "five weeks"))
        [n2] = self.notices()
        self.assertEqual(n2["id"], n["id"])                                     # one notice per report
        self.assertIn("five weeks", n2["text"])
        self.assertIsNotNone(n2["updated_at"])
        rows = self.audit(n["id"])
        self.assertEqual([r["action"] for r in rows], ["notice.update", "notice.post"])
        self.assertEqual(set(rows[0]["after"]), {"text"})                      # (updated_at: audit noise)

    def test_a_dismissed_one_stays_dismissed(self):
        self.do("doc.set", project="Proj", name="review:a", text=REVIEW)
        [n] = self.notices()
        self.do("notice.dismiss", actor="owner", via="dashboard", notice_id=n["id"])
        self.do("doc.set", project="Proj", name="review:a", text=REVIEW + "\nmore\n")
        [n2] = self.notices()
        self.assertIsNotNone(n2["dismissed_at"])
        self.assertEqual(n2["text"], n["text"])

    def test_other_docs_post_nothing(self):
        self.do("doc.set", project="Proj", name="goals", text="# Goals\n")
        self.do("doc.append", project="Proj", name="progress", text="- 10:00 x\n")
        self.do("doc.sync", project="Proj", name="exceptions", text="- e\n")
        self.assertEqual(self.notices(), [])

    def test_doc_sync_of_a_review_file(self):
        """A legacy data/reviews/<name>.md imported (doc.sync) is a review doc written too; the next,
        unchanged import posts nothing more."""
        self.do("doc.sync", project="Proj", name="review:legacy", text=REVIEW, actor="runner:import", via="runner")
        [n] = self.notices()
        self.assertEqual((n["source"], n["created_by"]), ("Proj/review:legacy", "runner:import"))
        self.do("doc.sync", project="Proj", name="review:legacy", text=REVIEW, actor="runner:import", via="runner")
        self.assertEqual(len(self.audit(n["id"])), 1)

    def test_a_failing_notice_rolls_back_the_doc(self):
        """One transaction: the doc write and its notice land together or not at all."""
        orig = store.add_notice

        def boom(*a, **k):
            raise ValueError("no")
        store.add_notice = boom
        try:
            with self.assertRaisesRegex(ValueError, "no"):
                self.do("doc.set", project="Proj", name="review:b", text=REVIEW)
        finally:
            store.add_notice = orig
        self.assertIsNone(store.get_doc(self.conn, self.p["id"], "review:b"))


class CLI(Env):
    def cli(self, *argv, stdin=None):
        out = []
        old, old_in = sys.stdout, sys.stdin
        sys.stdout = types.SimpleNamespace(write=out.append, flush=lambda: None)
        if stdin is not None:
            sys.stdin = types.SimpleNamespace(read=lambda: stdin)
        try:
            rc = tasks.main(["--db", store.DB_PATH] + list(argv))
        finally:
            sys.stdout, sys.stdin = old, old_in
        return rc, "".join(out)

    def test_post_list_dismiss(self):
        rc, out = self.cli("notice", "post", "--title", "Review ready", "--text", "Line 1\nLine 2", "--project", "Proj")
        n = store.list_notices(self.conn)[0]
        self.assertEqual((rc, out.strip()), (0, f"notice #{n['id']}: posted"))
        self.assertEqual((n["title"], n["text"], n["project_name"]), ("Review ready", "Line 1\nLine 2", "Proj"))
        self.cli("notice", "post", "--title", "From stdin", "--text", "-", stdin="piped text\n")
        self.assertEqual(store.list_notices(self.conn)[1]["text"], "piped text")
        rc, out = self.cli("notice", "list")
        self.assertIn("Review ready", out)
        self.assertIn("[Proj]", out)
        self.assertIn("   Line 2", out)
        rc, out = self.cli("notice", "dismiss", str(n["id"]))
        self.assertEqual(out.strip(), f"notice #{n['id']}: dismissed")
        self.assertNotIn("Review ready", self.cli("notice", "list")[1])
        self.assertIn("Review ready", self.cli("notice", "list", "--all")[1])
        self.assertEqual(self.audit(n["id"])[0]["via"], "cli")


if __name__ == "__main__":
    unittest.main()
