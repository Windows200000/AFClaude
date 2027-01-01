#!/usr/bin/env python3
"""Tidying the decision store (D-706, D-707, D-709, D-710): proposals, the owner's approval, numbers, undo."""
import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import testenv  # noqa: F401  (hermetic DB/config; before any AFClaude module)
import actions
import decision_compaction as dc
import decisions as dec
import host
import inbox_api
import store
import tasks
from testenv import SID

OWNER = dict(actor="owner", via="dashboard")
AGENT = dict(actor=f"agent:{SID}:x", via="cli", autonomous=True, session=SID)
OLD = "the export button is always green so that I can find it, at most 3 clicks away"
NEW = "make the export button red from now on"


class Env(unittest.TestCase):
    lossless = False                    # D-728 approves at once: off, the other tests act on waiting proposals

    def setUp(self):
        if not self.lossless:
            p = mock.patch.object(actions, "_approve_lossless", return_value=([], {}))
            p.start()
            self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp(prefix="afc-tidy-")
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
        return self.do("decision.add", title=title, words=words, **{"project": "none", **kw})["id"]

    def get(self, did):
        return store.get_decision_entry(self.conn, did)

    def propose(self, *ps, **who):
        return self.do("decision.compact_add", proposals_list=list(ps), **(who or AGENT))["added"]

    def approve(self, n):
        return self.do("decision.compact_approve", proposal=n, **OWNER)

    def status(self, n):
        return next(p["status"] for p in store.decision_proposals(self.conn) if p["id"] == n)

    def two(self):
        """D-001 (old) and D-002, which says something else about the same point."""
        a = self.add(date="2026-01-01")
        b = self.add("Export button red", NEW, date="2026-02-01", judged={a: "refines"})
        return a, b


def remove(a, b, **kw):
    return {"kind": "remove", "ids": [a], "by": b, "reason": "red replaced green", **kw}


def shorten(did, **after):
    return {"kind": "shorten", "ids": [did], "reason": "filler cut",
            "after": after or {"words": "export button always green so that I can find it, at most 3 clicks away"}}


class Validation(Env):
    def refused(self, p, text):
        with self.assertRaisesRegex(ValueError, text):
            self.propose(p)
        self.assertEqual(store.decision_proposals(self.conn), [])

    def test_what_is_refused(self):
        a, b = self.two()
        self.refused(remove("D-099", b), "unknown decision D-099")
        self.refused(remove(b, a), "only a later entry overtakes")
        self.refused({"kind": "remove", "ids": [a], "reason": "x"}, "over: true")
        self.refused(shorten(a, words=OLD + " really and truly"), "longer_because")
        self.refused(shorten(a, words=None), "never dropped")
        self.refused(shorten(a, words=OLD), "nothing changes")
        self.refused(dict(shorten(a), reason=" "), "plain reason")
        self.refused({"kind": "merge", "ids": [a, b], "into": a, "reason": "x", "after": {"title": "t"}},
                     "words of all merged")

    def test_a_lost_reference_is_refused(self):
        a = self.add(interpretation="as in D-284: few topics")
        self.refused(shorten(a, interpretation="few topics"), "loses the reference.*D-284")

    def test_one_entry_one_open_proposal_and_all_or_nothing(self):
        a, b = self.two()
        self.propose(remove(a, b))
        with self.assertRaisesRegex(ValueError, "already in open proposal"):
            self.propose(shorten(a))
        with self.assertRaisesRegex(ValueError, "proposal 2 of 2"):
            self.propose(shorten(b, words="red export button"), shorten("D-099"))
        self.assertEqual(len(store.decision_proposals(self.conn)), 1)


class Approval(Env):
    def test_agents_add_and_never_approve(self):
        a, b = self.two()
        n = self.propose(remove(a, b))[0]
        for who in (AGENT, dict(actor=f"task-manager:{SID}", via="mcp", autonomous=True, session=SID),
                    dict(actor="cli", via="cli"), dict(actor="owner", via="cli")):
            for verb in ("approve", "reject"):
                with self.assertRaises((actions.Forbidden, actions.Proposed), msg=(who, verb)):
                    self.do(f"decision.compact_{verb}", proposal=n, **who)
        self.assertEqual(self.status(n), "open")
        self.assertIsNotNone(self.get(a))

    def test_every_step_writes_an_audit_row(self):
        a, b = self.two()
        n = self.propose(remove(a, b))[0]
        self.approve(n)
        self.do("decision.compact_undo", proposal=n, **OWNER)
        self.do("decision.compact_reject", proposal=n, **OWNER)
        self.do("decision.compact_close", run=1, **AGENT)
        names = [r["action"] for r in store.audit_log(self.conn, 50, "decision")]
        for verb in ("add", "approve", "undo", "reject", "close"):
            self.assertIn(f"decision.compact_{verb}", names)

    def test_reject_changes_nothing(self):
        a, b = self.two()
        n = self.propose(remove(a, b))[0]
        before = self.get(a)
        self.do("decision.compact_reject", proposal=n, **OWNER)
        self.assertEqual((self.status(n), self.get(a)), ("rejected", before))
        with self.assertRaises(actions.Conflict):
            self.approve(n)

    def test_remove_keeps_the_number_and_moves_links_and_coverage(self):
        a, b = self.two()
        c = self.add("Export file name", "name the export after the day", judged={a: "fits", b: "fits"},
                     date="2026-03-01")
        self.do("decision.link", decision=c, to=a, kind="requires")
        self.approve(self.propose(remove(a, b))[0])
        self.assertIsNone(self.get(a))
        self.assertIn(f"requires {b}", [store.link_text(x) for x in self.get(c)["links"]])
        self.assertEqual(store.decision_successor(self.conn, a)["new"], b)
        self.assertEqual(store.decision_successor(self.conn, a)["words"], OLD)
        self.assertIn(OLD, store.decision_quotes(self.conn))
        self.assertIn(b, [d["id"] for d in store.find_decision_entries(self.conn, [a])])
        self.do("decision.delete", decision=c, reason="x")
        self.assertEqual(store.next_decision_id(self.conn), "D-004")
        with mock.patch.dict(os.environ, {"AFCLAUDE_DB": self.db}), contextlib.redirect_stdout(io.StringIO()) as out:
            tasks.main(["--db", self.db, "decision", "show", a])
        self.assertIn(f"{b} holds now", out.getvalue())
        self.assertIn(OLD, out.getvalue())
        self.assertIn(NEW, out.getvalue())

    def test_merge_keeps_one_number_and_moves_the_open_conflict(self):
        a = self.add(date="2026-01-01")
        b = self.add("Export button size", "the export button is large", date="2026-01-02", topics=["size"],
                     keywords=["big"], judged={a: "fits"})
        c = self.add("Export button blue", "make the export button blue", date="2026-02-01",
                     judged={a: "conflicts", b: "fits"})
        qid = next(x for x in store.decision_conflicts(self.conn) if not x["resolved_at"])["question_id"]
        words = "export button always green and large so that I can find it, at most 3 clicks"
        self.approve(self.propose({"kind": "merge", "ids": [a, b], "into": b, "reason": "same button",
                                   "after": {"title": "Export button look", "words": words}})[0])
        d = self.get(b)
        self.assertEqual((d["title"], d["words"]), ("Export button look", words))
        self.assertIn(f"merged from {a}; words shortened with the owner's approval", d["source"])
        self.assertIn(d["source"], d["body"])
        self.assertEqual(sorted(d["topics"]), ["buttons", "size"])
        self.assertEqual(sorted(d["effective_keywords"]), ["big", "export"])
        self.assertEqual(store.decision_open_conflicts(d), [c])
        self.assertIn(words, store.get_task(self.conn, qid)["blocked_question"])
        self.assertIsNone(self.get(a))
        self.assertEqual(store.decision_successor(self.conn, a)["new"], b)
        self.assertIn(OLD, store.decision_quotes(self.conn))

    def test_shorten_says_so_and_the_original_message_stays_covered(self):
        a = self.add()
        self.approve(self.propose(shorten(a))[0])
        d = self.get(a)
        self.assertIn("words shortened with the owner's approval", d["source"])
        self.assertIn("words shortened", d["body"])
        self.assertIn(OLD, store.decision_quotes(self.conn))

    def test_categories(self):
        a = self.add()
        self.approve(self.propose({"kind": "categories", "ids": [a], "reason": "a server rule too",
                                   "after": {"topics": ["buttons", "backend"], "keywords": ["download"]}})[0])
        d = self.get(a)
        self.assertEqual((d["topics"], d["effective_keywords"]), (["buttons", "backend"], ["download"]))
        self.assertNotIn("shortened", d["source"] or "")

    def test_the_brief_is_the_prompt_with_a_readable_example(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tasks.main(["decision", "compact", "brief"])
        text = out.getvalue()
        self.assertIn("You change nothing", text)
        example = text.split("```json")[1].split("```")[0]
        self.assertEqual([p["kind"] for p in json.loads(example)], ["remove", "remove", "remove", "merge", "shorten", "categories"])

    def test_the_page_offers_undo_for_a_week(self):
        a = self.add()
        b = self.add(judged={a: "fits"})
        first, second = self.propose(shorten(a))[0], self.propose(shorten(b))[0]
        self.approve(second)
        self.conn.execute("UPDATE decision_proposals SET decided_at = ? WHERE id = ?",
                          (store.iso_ms(store._utcnow() - timedelta(days=1)), second))
        self.approve(first)
        self.assertEqual([c["id"] for c in dc.page(self.conn)["approved"]], [first, second])
        self.conn.execute("UPDATE decision_proposals SET decided_at = ? WHERE id = ?",
                          (store.iso_ms(store._utcnow() - timedelta(days=8)), second))
        page = dc.page(self.conn)
        self.assertEqual(([c["id"] for c in page["approved"]], page["done"]), ([first], 2))

    def test_new_search_words_do_not_make_a_text_proposal_stale(self):
        a = self.add()
        n = self.propose(shorten(a))[0]
        self.do("decision.keywords", decision=a, op="add", keywords=["download"])
        self.approve(n)
        self.assertIn("download", self.get(a)["effective_keywords"])
        b = self.add("Export file name", "name the export after the day", judged={a: "fits"})
        m = self.propose({"kind": "categories", "ids": [b], "reason": "found faster", "after": {"keywords": ["day"]}})[0]
        self.do("decision.keywords", decision=b, op="add", keywords=["date"])
        with self.assertRaisesRegex(actions.Conflict, "out of date"):
            self.approve(m)

    def test_a_changed_entry_makes_the_proposal_stale(self):
        a = self.add()
        n = self.propose(shorten(a))[0]
        self.do("decision.edit", decision=a, title="Export button shade")
        self.assertEqual(dc.page(self.conn)["open"][0]["status"], "stale")
        with self.assertRaisesRegex(actions.Conflict, "out of date"):
            self.approve(n)
        self.do("decision.compact_reject", proposal=n, **OWNER)

    def test_approving_one_marks_what_it_breaks(self):
        a, b = self.two()
        first, second = self.propose(remove(a, b), shorten(b, words="red export button"))
        self.assertEqual(self.approve(second)["stale"], [first])
        self.assertEqual(self.status(first), "stale")

    def test_undo_brings_everything_back(self):
        a, b = self.two()
        c = self.add("Export file name", "name the export after the day", judged={a: "fits", b: "fits"})
        self.do("decision.link", decision=c, to=a, kind="requires")
        keep = {i: dc.view(self.get(i)) for i in (a, b, c)}
        links = {i: sorted(store.link_text(x) for x in self.get(i)["links"]) for i in (a, b, c)}
        n = self.propose(remove(a, b))[0]
        self.approve(n)
        self.do("decision.compact_undo", proposal=n, **OWNER)
        self.assertEqual(self.status(n), "open")
        for i in (a, b, c):
            self.assertEqual(dict(dc.view(self.get(i)), version=0), dict(keep[i], version=0), i)
            self.assertEqual(sorted(store.link_text(x) for x in self.get(i)["links"]), links[i])
        self.assertIsNone(store.decision_successor(self.conn, a))
        self.approve(n)

    def test_undo_of_a_shorten_and_refused_after_a_later_change(self):
        a = self.add()
        n = self.propose(shorten(a))[0]
        self.approve(n)
        self.do("decision.compact_undo", proposal=n, **OWNER)
        self.assertEqual(self.get(a)["words"], OLD)
        self.approve(n)
        self.do("decision.edit", decision=a, title="Export button shade")
        with self.assertRaisesRegex(actions.Conflict, "changed after"):
            self.do("decision.compact_undo", proposal=n, **OWNER)

    def test_the_run_closes_with_counts_and_characters(self):
        a, b = self.two()
        self.propose(remove(a, b))
        r = self.do("decision.compact_close", run=1, **AGENT)
        self.assertEqual(r["by_kind"], {"remove": 1})
        self.assertGreaterEqual(r["saveable"], len(OLD))


class Dashboard(Env):
    def call(self, method, path, body=None, key="k"):
        keyfile = os.path.join(self.tmp, "key")
        with open(keyfile, "w") as fh:
            fh.write("k")
        raw = None if body is None else json.dumps(body).encode()
        headers = {"x-afclaude-key": key, "content-type": "application/json", "content-length": str(len(raw or b""))}
        with mock.patch.object(store, "connect", lambda *a, **k: self._real(self.db)):
            r = inbox_api.handle(method, path, headers, raw, keyfile, mock.Mock())
        return r.status_code, json.loads(r.body)

    def setUp(self):
        super().setUp()
        self._real = store.connect

    def test_the_owner_sees_and_decides_behind_the_key(self):
        a, b = self.two()
        n = self.propose(remove(a, b))[0]
        self.assertEqual(self.call("GET", inbox_api.TIDY, key="wrong")[0], 401)
        self.assertEqual(self.call("POST", f"{inbox_api.TIDY}/{n}/approve", {}, key="wrong")[0], 401)
        code, page = self.call("GET", inbox_api.TIDY)
        self.assertEqual((code, page["total"], page["done"]), (200, 1, 0))
        card = page["open"][0]
        self.assertIn("goes away", card["what"])
        self.assertIsNone(card["global_note"])                # the item is about the entry that goes
        self.assertIn(OLD, card["full"][0]["text"])
        code, r = self.call("POST", f"{inbox_api.TIDY}/{n}/approve", {})
        self.assertEqual((code, r["page"]["done"], r["page"]["open"]), (200, 1, []))
        self.assertIsNone(self.get(a))
        self.assertEqual(self.call("POST", f"{inbox_api.TIDY}/{n}/approve", {})[0], 409)
        self.assertEqual(self.call("POST", f"{inbox_api.TIDY}/{n}/undo", {})[0], 200)
        self.assertIsNotNone(self.get(a))

    def test_the_page_has_the_section(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        for text in ('id="s-tidy" hidden', "Tidy up decisions", "loadTidy();", "api/decisions/tidy"):
            self.assertIn(text, page)


class Lossless(Env):
    """D-728: what drops none of the owner's words is approved by the code, and can be undone."""
    lossless = True

    def status(self, n):
        return next(p for p in store.decision_proposals(self.conn) if p["id"] == n)

    def test_it_is_approved_at_once_and_counts_like_a_duplicate(self):
        a = self.add(summary="A colour rule.", project="none")
        out = self.do("decision.compact_add", proposals_list=[{"kind": "shorten", "ids": [a], "reason": "r",
                                                               "after": {"summary": None}}], **AGENT)
        self.assertEqual(out["approved"], out["added"])
        self.assertIsNone(self.get(a)["summary"])
        page = dc.page(self.conn)
        self.assertEqual((page["open"], page["done"], page["total"]), ([], 0, 0))
        self.assertEqual(page["approved"][0]["heading"], dc.HEADINGS["shorten"])

    def test_a_merge_keeps_every_word_and_an_undone_one_is_never_approved_again(self):
        a = self.add(words="make the export button green", date="2026-01-01")
        b = self.add("Second", "keep it very small", date="2026-02-01", judged={a: "refines"})
        merge = {"kind": "merge", "ids": [a, b], "into": a, "reason": "one point",
                 "after": {"words": "make the export button green\nkeep it very small"}}
        n, = self.propose(merge)
        self.assertEqual((self.status(n)["status"], self.get(b)), ("approved", None))
        self.assertIn("keep it very small", self.get(a)["words"])
        self.do("decision.compact_undo", proposal=n, **OWNER)
        self.assertEqual((self.status(n)["status"], self.get(b)["words"]), ("rejected", "keep it very small"))
        again, = self.propose(merge)
        self.assertEqual(self.status(again)["status"], "open")
        self.assertEqual(self.do("decision.compact_duplicates", **OWNER)["held"],
                         {again: "you rejected or undid this before"})

    def test_new_or_dropped_words_are_asked(self):
        a = self.add(words="make the export button green. keep it small.")
        for words in ("make the export button green. keep it small. never on sundays.", "keep it small."):
            n, = self.propose(shorten(a, words=words) | {"longer_because": "x"})
            self.assertEqual(self.status(n)["status"], "open")
            self.do("decision.compact_reject", proposal=n, **OWNER)

    def test_words_that_only_stay_in_claudes_text_are_asked(self):
        a = self.add(words="make the export button green. keep it small.")
        n, = self.propose({"kind": "shorten", "ids": [a], "reason": "r", "longer_because": "x",
                           "after": {"words": "keep it small.", "summary": "make the export button green."}})
        self.assertEqual(self.status(n)["status"], "open")

    def test_a_removal_is_asked(self):
        a = self.add(words=LONG)
        n, = self.propose({"kind": "remove", "ids": [a], "over": True, "reason": "done"})
        self.assertEqual(self.status(n)["status"], "open")


def shown(parts, *ops):
    return "".join(p[1] for p in parts if p[0] in ops)


LONG = " ".join(f"word{i}" for i in range(60))


class Cards(Env):
    """D-714: a card says what changes and shows only that."""

    def card(self, p):
        self.propose(p)
        return dc.page(self.conn)["open"][-1]

    def rows(self, card, kind):
        return [r for r in card["rows"] if r["type"] == kind]

    def test_only_claudes_summary_goes(self):
        a = self.add(summary="The button is green.")
        c = self.card({"kind": "shorten", "ids": [a], "reason": "The summary repeats your words.",
                       "after": {"summary": None}})
        self.assertEqual(c["lines"], ["Your words stay exactly as they are",
                                      "Claude's summary goes, it repeats your words"])
        self.assertEqual(c["rows"], [{"type": "gone", "label": "Claude's summary goes (20 characters)",
                                      "text": "The button is green."}])

    def test_repeats_is_only_said_when_the_reason_says_it(self):
        a = self.add(summary="The button is green.")
        c = self.card({"kind": "shorten", "ids": [a], "reason": "filler", "after": {"summary": None}})
        self.assertEqual(c["lines"][1], "Claude's summary goes")

    def test_a_sentence_of_the_owner_goes(self):
        a = self.add(words="Make it green. Go and look for the old one. Keep it small.")
        c = self.card(shorten(a, words="Make it green. Keep it small."))
        self.assertEqual(c["lines"], ["1 sentence of yours goes"])
        self.assertEqual(shown(c["rows"][0]["parts"], "del").strip(), "Go and look for the old one.")
        self.assertEqual(shown(c["rows"][0]["parts"], "ins"), "")

    def test_words_that_go_and_come_are_counted(self):
        a = self.add(words="please always make the big export button green for me")
        c = self.card(shorten(a, words="always make the export button green for me now"))
        self.assertEqual(c["lines"], ["Your words: 2 of 10 go, 1 new"])

    def test_only_punctuation_is_not_called_unchanged(self):
        a = self.add(words='- "Make it green"\n - "Keep it small"')
        c = self.card(shorten(a, words="Make it green.\nKeep it small."))
        self.assertTrue(c["lines"][0].startswith("Your words: all stay, only punctuation"), c["lines"])

    def test_a_quote_written_with_a_backslash_is_no_change(self):
        parts = dc.diff('Old part. / Never say \\"hello\\" there.', 'Never say "hello" there.')
        self.assertEqual(shown(parts, "del").strip(), "Old part.")
        self.assertEqual(shown(parts, "ins"), "")

    def test_title_and_search_words(self):
        a = self.add()
        c = self.card(shorten(a, title="Green export button"))
        self.assertEqual(c["lines"], ["Your words stay exactly as they are", "New title"])
        b = self.add("Other point", "something else entirely here", keywords=["one", "two"], topics=["buttons"],
                     judged={a: "fits"})
        c = self.card({"kind": "categories", "ids": [b], "reason": "r", "after": {"keywords": ["one", "a", "b"]}})
        self.assertEqual(c["lines"], ["Your words stay exactly as they are", "Search words: +2, -1"])
        self.assertEqual(c["rows"], [{"type": "list", "label": "Search words", "added": ["a", "b"],
                                      "removed": ["two"]}])

    def test_long_unchanged_text_folds_and_changes_stay_visible(self):
        old = f"{LONG}. Never use more than 5 boxes. {LONG}."
        parts = dc.diff(old, f"{LONG}. Use boxes. {LONG}.")
        folds = [p for p in parts if p[0] == "fold"]
        self.assertEqual(len(folds), 2)
        self.assertTrue(all(p[2] == len(p[1].split()) for p in folds))
        gone = shown(parts, "del")
        for word in ("Never", "more", "than", "5"):
            self.assertIn(word, gone)
        self.assertEqual(shown(parts, "same", "fold", "del"), old)

    def test_scattered_marks_replace_the_sentence_as_a_whole(self):
        parts = dc.diff("the red button is on the left side", "a red switch is at the right side")
        self.assertEqual([p[0] for p in parts], ["del", "ins"])

    def test_merge_marks_where_each_piece_comes_from_and_what_is_lost(self):
        a = self.add(words="make the export button green", summary="Green.", date="2026-01-01")
        b = self.add("Export button size", "keep the export button small. go and search for it",
                     date="2026-02-01", judged={a: "refines"})
        c = self.card({"kind": "merge", "ids": [a, b], "into": a, "reason": "one point",
                       "after": {"words": "keep the export button small. make the export button green",
                                 "summary": None}})
        self.assertEqual([(m, t.strip()) for m, t in self.rows(c, "from")[0]["pieces"]],
                         [(b, "keep the export button small."), (a, "make the export button green")])
        self.assertEqual(self.rows(c, "lost"), [{"type": "lost", "label": f"Your words: goes from {b}",
                                                 "texts": ["go and search for it"]},
                                                {"type": "lost", "label": f"Title: goes from {b}",
                                                 "texts": ["Export button size"]}])
        self.assertEqual(c["lines"][:2], ["1 sentence of yours goes", "Claude's summary goes"])
        self.assertEqual(self.rows(c, "note"), [])

    def test_merge_that_loses_nothing_says_so(self):
        a = self.add(words="make the export button green", date="2026-01-01")
        b = self.add("Export button size", "keep it small", date="2026-02-01", judged={a: "refines"})
        c = self.card({"kind": "merge", "ids": [a, b], "into": a, "reason": "one point",
                       "after": {"words": "make the export button green\nkeep it small"}})
        self.assertEqual(c["lines"][0], "Your words: all stay, only punctuation, quote marks or their order change")
        self.assertEqual(self.rows(c, "note")[0]["text"], "Nothing of your words is lost.")

    def test_remove_shows_the_entry_that_goes_and_what_holds_now(self):
        a, b = self.two()
        c = self.card(remove(a, b))
        self.assertEqual(c["lines"], [f"Your words: all {len(OLD.split())} go with the entry"])
        self.assertIn(f"{b} says what holds now", c["what"])
        self.assertEqual([(r["label"], r["text"]) for r in c["rows"]],
                         [(f"{a} goes", OLD), (f"{b} holds now", NEW)])

    def test_removing_a_repeat_says_where_the_words_still_are(self):
        a = self.add(words="keep the button small", date="2026-01-01")
        b = self.add("Export button again", "I said: keep the button small", date="2026-02-01", judged={a: "fits"})
        self.assertEqual(self.card(remove(a, b))["lines"], [f"Your words: all 4 are also in {b}"])

    def test_a_one_off_that_is_over(self):
        a = self.add(words=LONG)
        c = self.card({"kind": "remove", "ids": [a], "over": True, "reason": "done"})
        self.assertEqual(c["lines"][1], "A one-off that is over")
        self.assertEqual(c["rows"][0]["text"], LONG)                 # D-716: whole, nothing behind a tap

    def test_claudes_texts_of_a_removed_entry_stand_there(self):
        a = self.add(words="keep it small", summary="A small button.", date="2026-01-01")
        b = self.add("Export button again", "keep it small", date="2026-02-01", judged={a: "fits"})
        gone, holds = self.card(remove(a, b))["rows"]
        self.assertEqual(gone["also"], [["Claude's summary", "A small button."]])
        self.assertEqual(holds["also"], [])

    def test_a_merge_shows_the_title_and_summary_it_drops(self):
        a = self.add(words="keep it small", date="2026-01-01")
        b = self.add("Second title", "keep it blue", summary="Blue it is.", date="2026-02-01", judged={a: "fits"})
        c = self.card({"kind": "merge", "ids": [a, b], "into": a, "reason": "one matter",
                       "after": {"words": "keep it small and blue"}, "longer_because": "both"})
        lost = {r["label"]: r["texts"] for r in self.rows(c, "lost")}
        self.assertEqual(lost[f"Title: goes from {b}"], ["Second title"])
        self.assertEqual(lost[f"Summary: goes from {b}"], ["Blue it is."])

    def test_the_page_holds_no_scroll_box_and_folds_nothing_that_goes(self):
        """D-716: the static half; tools/tidy_render_check.py checks it in a browser."""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        rules = [line for line in page.splitlines() if line.startswith(".tidy")]
        for rule in rules:
            self.assertNotRegex(rule, r"overflow(-[xy])?: *(auto|scroll)|max-height|[^-]height:|touch-action")
        row = page[page.index("function tidyRow"):page.index("function tidyCard")]
        self.assertNotIn("<details", row)

    def test_the_full_texts_old_and_new(self):
        a = self.add()
        c = self.card(shorten(a))
        self.assertIn(OLD, c["full"][0]["text"])
        self.assertEqual(c["full"][1]["title"], f"{a} after approval")
        self.assertNotIn("so that I can find it, at most 3 clicks away\"\n- the", c["full"][1]["text"])
        self.assertIn("button always green", c["full"][1]["text"])

    def test_markup_in_a_text_is_shown_as_text(self):
        a = self.add(words="show <b>bold</b> never <img src=x>")
        c = self.card(shorten(a, words="show <b>bold</b> <img src=x>"))
        self.assertIn("<img", shown(c["rows"][0]["parts"], "same", "ins"))   # data stays raw, the page escapes it
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "quickview", "AFClaude.html")) as fh:
            page = fh.read()
        code = page[page.index("function tidyParts"):page.index("function paintTidy")]
        for value in ("p[1]", "r.label", "r.text", "r.title", "r.what", "t[0]", "t[1]", "f.title", "f.text", "c.reason"):
            for at in re.finditer(r"\+ ?" + re.escape(value) + r"\b", code):
                self.fail(f"{value} goes into the page unescaped: {code[at.start() - 60:at.end()]}")


class Dropped(Env):
    """D-722, D-723: an item shows one sentence and only what is dropped."""

    def card(self, p):
        self.propose(p)
        return dc.page(self.conn)["open"][-1]

    def gone(self, card):
        return {g["who"]: ["".join(t for t, struck in parts if struck).strip() for parts in g["pieces"]]
                for g in card["dropped"]}

    def test_moved_words_are_not_shown_and_dropped_ones_are(self):
        a = self.add(words="make the export button green", date="2026-01-01")
        b = self.add("Export button size", "Keep the export button small. Go and search for it.",
                     date="2026-02-01", judged={a: "refines"})
        c = self.card({"kind": "merge", "ids": [a, b], "into": a, "reason": "one point",
                       "after": {"words": "keep the Export button small!\nMake the export button green"}})
        self.assertEqual(self.gone(c), {"yours": ["Go and search for it."]})
        self.assertEqual(c["sentence"], "one point")

    def test_single_words_found_elsewhere_are_in_doubt_and_shown(self):
        parts = dc.dropped_pieces("never on the weekend", [dc._norm("the button on the left, weekend or not never")])
        self.assertEqual(parts, [[["never on the weekend", True]]])

    def test_a_filler_left_over_stands_with_its_words_around_it(self):
        old = "please make the export button really green for me"
        parts = dc.dropped_pieces(old, [dc._norm("please make the export button green for me")])
        self.assertEqual(parts, [[["make the export button ", False], ["really", True], [" green for me", False]]])

    def test_a_merge_that_loses_nothing_says_nothing_is_dropped(self):
        a = self.add(words="make the export button green", date="2026-01-01")
        b = self.add("Second title", "keep it small", date="2026-02-01", judged={a: "refines"})
        c = self.card({"kind": "merge", "ids": [a, b], "into": a, "reason": "one point",
                       "after": {"words": "make the export button green\nkeep it small"}})
        self.assertEqual((c["dropped"], c["repeats"]), ([], []))       # a replaced title is not dropped

    def held(self, card):
        return [(r["kind"], r["title"], r["pieces"]) for r in card["replaced_by"]]

    def test_claudes_text_never_stands_open(self):
        a = self.add(summary="A colour rule for exporting.")
        c = self.card({"kind": "shorten", "ids": [a], "after": {"summary": None}, "reason": "Claude's summary goes."})
        self.assertEqual((c["dropped"], c["repeats"], c["replaced_by"]), ([], [], []))
        self.assertIn("A colour rule", c["full"][0]["text"])

    def test_a_remove_shows_what_takes_its_place(self):
        a = self.add(words="keep the export button small", summary="A tiny button.", date="2026-01-01")
        b = self.add("Again", "I said: keep the export button small", date="2026-02-01", judged={a: "fits"})
        c = self.card(remove(a, b))
        self.assertEqual(c["dropped"], [])
        self.assertEqual(self.held(c), [("already", "Again", ["I said: keep the export button small"])])

    def test_a_newer_rule_replaces_with_only_the_passage_that_matters(self):
        filler = " ".join(f"Sentence number {i} is about something else entirely." for i in range(8))
        a = self.add(words="the export button is green", date="2026-01-01")
        b = self.add("Colour", f"{filler} From now on the export button is always blue, never another colour. {filler}",
                     date="2026-02-01", judged={a: "fits"})
        (kind, title, pieces), = self.held(self.card(remove(a, b)))
        self.assertEqual((kind, title, len(pieces)), ("replaced", "Colour", 1))
        self.assertIn("export button is always blue", pieces[0])
        self.assertLess(len(pieces[0]), dc.PASSAGE_WHOLE)
        self.assertTrue(pieces[0].startswith("... ") and pieces[0].endswith(" ..."))

    def test_a_merge_shows_the_words_of_the_one_entry_that_is_left(self):
        a = self.add(words="make the export button green", date="2026-01-01")
        b = self.add("Second title", "keep it small", date="2026-02-01", judged={a: "refines"})
        c = self.card({"kind": "merge", "ids": [a, b], "into": a, "reason": "one point",
                       "after": {"title": "Green and small", "words": "make the export button green\nkeep it small"}})
        self.assertEqual(self.held(c), [("already", "Green and small", ["make the export button green\nkeep it small"])])

    def test_a_shortened_entry_names_each_other_entry_that_holds_what_it_loses(self):
        one, two = "the list is sorted by date", "the search field stays on top"
        a = self.add(words=f"make it green. {one}. {two}.")
        s = self.add("Sorting", one, date="2026-02-01", judged={a: "fits"}, keywords=["sorting"])
        self.add("Search", two, date="2026-02-02", judged={a: "fits", s: "fits"}, keywords=["search"])
        c = self.card(shorten(a, words="make it green."))
        self.assertEqual([(k, t) for k, t, _ in self.held(c)], [("already", "Sorting"), ("already", "Search")])
        self.assertEqual(dc.page(self.conn)["open"][-1]["replaced_by"], c["replaced_by"])

    def test_a_shortening_names_what_replaces_its_cut(self):
        a = self.add(words="make it green. the list is sorted by date.")
        b = self.add("Sorting", "order everything by name", date="2026-02-01", judged={a: "fits"},
                     keywords=["sorting"])
        for bad in ([a], ["D-999"], [], "x"):
            with self.assertRaises(ValueError):
                self.propose({**shorten(a, words="make it green."), "by": bad})
        n = self.propose(shorten(a, words="make it green."))[0]
        self.assertEqual(dc.page(self.conn)["open"][0]["replaced_by"], [])
        before = store.decision_proposals(self.conn)[0]
        with self.assertRaises(actions.Forbidden):
            self.do("decision.compact_by", by={str(n): [b]}, **AGENT)
        for bad_by in ({str(n): [a]}, {"999": [b]}, {}):
            with self.assertRaises((ValueError, actions.Conflict)):
                self.do("decision.compact_by", by=bad_by, **OWNER)
        self.do("decision.compact_by", by={str(n): [b]}, **OWNER)
        self.assertEqual(store.decision_proposals(self.conn)[0],
                         {**before, "after": {**before["after"], "replaced_by": [b]}})
        self.assertEqual(self.held(dc.page(self.conn)["open"][0]),
                         [("replaced", "Sorting", ["order everything by name"])])
        self.approve(n)
        self.assertEqual(self.get(a)["words"], "make it green.")

    def test_a_passage_with_nothing_shared_is_the_start_of_the_words_cut(self):
        (cut,), = [dc._passage(LONG, ["nothing alike here"])]
        self.assertTrue(LONG.startswith(cut[:-4]) and cut.endswith(" ...") and len(cut) <= dc.PASSAGE_WHOLE + 4)

    def test_no_holder_no_line(self):
        a = self.add(words="make it green. the list is sorted by date.")
        self.assertEqual(self.card(shorten(a, words="make it green."))["replaced_by"], [])
        b = self.add("Done once", LONG, judged={a: "fits"}, keywords=["once"])
        c = self.card({"kind": "remove", "ids": [b], "over": True, "reason": "done"})
        self.assertEqual(c["replaced_by"], [])

    def test_categories_drop_no_text_and_global_is_said_where_one_stays(self):
        a = self.add(project="none")
        c = self.card({"kind": "categories", "ids": [a], "reason": "r", "after": {"keywords": ["x"]}})
        self.assertEqual((c["dropped"], c["repeats"], c["global_note"]), ([], [], dc.GLOBAL_NOTE))

    def test_the_sentence_is_short_and_without_numbers(self):
        a = self.add()
        for reason in ("x" * 161, "The same as D-004 says."):
            with self.assertRaises(ValueError):
                self.propose({**shorten(a), "reason": reason})
        self.assertEqual(dc.page(self.conn)["open"], [])

    def test_the_task_manager_replaces_sentences_and_nothing_else(self):
        a = self.add()
        n = self.propose(shorten(a))[0]
        before = store.decision_proposals(self.conn)[0]
        for bad in ({str(n): "see D-001"}, {str(n): "Fine.", "999": "Fine."}, {}):
            with self.assertRaises((ValueError, actions.Conflict)):
                self.do("decision.compact_sentences", sentences=bad, **OWNER)
        with self.assertRaises(actions.Forbidden):
            self.do("decision.compact_sentences", sentences={str(n): "Fine."}, **AGENT)
        self.assertEqual(store.decision_proposals(self.conn)[0], before)
        self.do("decision.compact_sentences", sentences={str(n): "The filler words go."}, **OWNER)
        self.assertEqual(store.decision_proposals(self.conn)[0], {**before, "reason": "The filler words go."})
        self.assertEqual(dc.page(self.conn)["open"][0]["sentence"], "The filler words go.")


class Cli(Env):
    def run_cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tasks.main(["--db", self.db, "decision", "compact", *argv])
        return out.getvalue()

    def test_list_add_show_close(self):
        a, b = self.two()
        self.assertIn("1 portion", self.run_cli("list"))
        self.assertIn(f"## {a}", self.run_cli("list", "--part", "1"))
        path = os.path.join(self.tmp, "p.json")
        with open(path, "w") as fh:
            json.dump(remove(a, b), fh)
        self.assertIn("added proposal(s) #1", self.run_cli("add", path))
        self.assertNotIn(f"## {a}", self.run_cli("list", "--part", "1"))
        self.assertIn("#1 run 1 open", self.run_cli("show"))
        self.assertIn('"remove": 1', self.run_cli("close", "1"))


# the real cases of 1.1.2027 (D-713), the long quotes shortened: (what goes, what holds it), one message each
PAIRS = {
    "653": ("I think u keep forgetting to update progress, maybe that needs to be wired in with a hook....",
            "I think u keep forgetting to update progress, maybe that needs to be wired in with a hook"),
    "465": ("Maybe a good way is that the text uses keywords, and then keywords have their own explanation.",
            "The tooltips should somwtimes say more. Maybe a good way is that the text uses keywords, and then "
            "keywords have their own explanation. A good example is for each phase"),
    "474": ("the claude ones shouldnt have the extra colored edge",
            "In recipe box for the replies the claude ones shouldnt have the extra colored edge, just be on the left"),
    "475": ("The signin and setup should be especially playful",
            "The signin and setup should be especially playful, turning down the modesty and snappiness"),
    "521": ('there needs to be more space above the finfer" ... "react more like a drop, than just shaky edge',
            "there needs to be more space above the finfer for fat fingers. And it should react more like a drop, "
            "than just shaky edge."),
}
ROADMAP = ("On the roadmap next o multi account support, also multi server support. This must always be an "
           "isolated env.")                                            # holds D-481 and D-482
ANSWERS = "1 ok 2 ofc, applies to all projects 3 yh fair, this behaviour should be explained in tooltips on highlight"


class Duplicates(Env):
    def entry(self, words, said, project="AFClaude", **kw):
        """An owner's entry from the message `said`, stored whatever is close to it (what happened then)."""
        with mock.patch.object(actions, "_judge_gate", return_value=[]), \
                mock.patch.object(actions, "_refuse_duplicate"):
            return self.add(words=words, source=f"chat s {said}", project=project, **kw)

    def pairs(self):
        """Every real duplicate -> {what goes: what stays}."""
        want = {}
        for n, (part, whole) in enumerate(PAIRS.values()):
            said = f"25.12. 04:0{n}"
            keep = self.entry(whole, said, project="none" if n == 0 else "AFClaude")
            want[self.entry(part, said)] = keep
        keep = self.entry(ROADMAP, "25.12. 06:01")
        for part in ("On the roadmap next o multi account support, also multi server support.",
                     "This must always be an isolated env."):
            want[self.entry(part, "25.12. 06:01")] = keep
        return want

    def others(self):
        """What looks alike and is none."""
        for n in range(4):                                  # D-642..645: one answer, each its own summary
            self.entry(ANSWERS, "25.12. 19:56", summary=f"Answer to point {n}")
        self.entry("1 ok", "04.10. 18:00", summary="x")     # D-146 / D-183: two messages
        self.entry("1 ok", "04.10. 23:00")
        self.entry("The model back-calculates its variance. The review only improves the model.", "04.10. 19:00")
        self.entry("The review only improves the model.", "04.10. 19:00", summary="what the review may do")  # D-142

    def found(self):
        return {g["id"]: k["id"] for g, k in dc.duplicates(self.conn)}

    def run_it(self, **who):
        return self.do("decision.compact_duplicates", **(who or AGENT))["removed"]

    def test_the_real_list_and_nothing_else(self):
        self.others()
        want = self.pairs()
        self.assertEqual(self.found(), want)
        self.assertEqual({x["id"]: x["by"] for x in self.run_it()}, want)
        self.assertEqual(self.found(), {})
        for old, keep in want.items():
            self.assertIsNone(self.get(old))
            self.assertEqual(store.decision_successor(self.conn, old)["new"], keep)
            self.assertIn("removed without asking", tasks.gone_line(store.decision_successor(self.conn, old)))
        audit = [a for a in store.audit_log(self.conn, 100) if a["action"] == "decision.compact_duplicate"]
        self.assertEqual({(a["actor"], a["after"]["decision"]) for a in audit}, {("AFClaude", "D-713")})
        self.assertEqual(len(audit), len(want))
        with mock.patch.object(actions, "_judge_gate", return_value=[]):
            self.assertGreater(self.add(title="next", words="something else entirely"), max(want))    # never reused

    def test_the_page_marks_them_and_undo_keeps_them(self):
        keep = self.entry(ROADMAP, "25.12. 06:01", keywords=["roadmap"])
        a = self.entry("This must always be an isolated env.", "25.12. 06:01", keywords=["isolation"])
        b = self.entry("also multi server support.", "25.12. 06:01", keywords=["server"])
        self.do("decision.link", decision=a, to=self.entry("unrelated words", "26.12. 10:00"), kind="refines",
                **OWNER)
        links, words = len(self.get(keep)["links"]), sorted(self.get(keep)["effective_keywords"])
        self.run_it()
        self.assertEqual(len(self.get(keep)["links"]), links + 1)
        self.assertLessEqual({"isolation", "server"}, set(self.get(keep)["effective_keywords"]))
        page = dc.page(self.conn)
        self.assertEqual((page["open"], page["done"], page["total"]), ([], 0, 0))
        cards = {c["what"].split()[0]: c for c in page["approved"]}
        self.assertEqual(set(cards), {a, b})
        self.assertIn("Exact duplicate, removed without asking", cards[a]["what"])
        for did in (a, b):                                  # the first one first: not blocked by the second
            r = self.do("decision.compact_undo", proposal=cards[did]["id"], **OWNER)
            self.assertEqual(r["status"], "rejected")
        self.assertEqual(self.get(a)["words"], "This must always be an isolated env.")
        self.assertEqual(len(self.get(a)["links"]), 1)
        self.assertEqual((len(self.get(keep)["links"]), sorted(self.get(keep)["effective_keywords"])), (links, words))
        self.assertEqual((self.found(), self.run_it(), dc.page(self.conn)["open"]), ({}, [], []))

    def test_waiting_suggestions_for_them_are_withdrawn_whichever_stays(self):
        x, y = self.two()
        keep = self.entry(ROADMAP, "25.12. 06:01", date="2026-01-01")
        old = self.entry("This must always be an isolated env.", "25.12. 06:01", date="2026-01-01")
        ns = self.propose(remove(keep, old), remove(x, y))          # the suggestion keeps the other one
        self.assertIsNone(self.get(old))                            # compact_add does them first
        self.assertEqual((len(ns), self.status(ns[0])), (1, "open"))   # only the other one is left to ask
        self.assertIsNotNone(self.get(keep))

    def test_a_suggestion_already_waiting_goes_from_the_open_list(self):
        keep = self.entry(ROADMAP, "25.12. 06:01", date="2026-01-01")
        old = self.entry("This must always be an isolated env.", "25.12. 06:01", date="2026-01-01")
        with mock.patch.object(dc, "duplicates", return_value=[]):
            n, = self.propose(remove(old, keep))
        self.run_it()
        self.assertEqual(self.status(n), "rejected")
        self.assertEqual(dc.page(self.conn)["open"], [])
        self.assertEqual(self.do("decision.compact_add", proposals_list=[remove(old, keep)], **AGENT)["skipped"],
                         [old])

    def test_an_owner_rejection_is_kept(self):
        keep = self.entry(ROADMAP, "25.12. 06:01", date="2026-01-01")
        old = self.entry("This must always be an isolated env.", "25.12. 06:01", date="2026-01-01")
        with mock.patch.object(dc, "duplicates", return_value=[]):
            n, = self.propose(remove(old, keep))
        self.do("decision.compact_reject", proposal=n, **OWNER)
        self.assertEqual(self.found(), {})

    def test_nothing_gets_narrower(self):
        keep = self.entry(ROADMAP, "25.12. 06:01", interpretation="servers come after accounts")
        old = self.entry("This must always be an isolated env.", "25.12. 06:01", project="none")
        self.run_it()
        self.assertIsNone(self.get(keep)["project_id"])
        n = next(p["id"] for p in store.decision_proposals(self.conn) if old in p["before"])
        self.do("decision.compact_undo", proposal=n, **OWNER)
        self.assertEqual(self.get(keep)["project_id"], self.project["id"])
        self.assertIsNone(self.get(old)["project_id"])

    def test_between_two_projects_neither_goes(self):
        store.add_project(self.conn, "Other", None, self.tmp)
        self.conn.commit()
        self.entry("This must always be an isolated env.", "25.12. 06:01")
        self.entry("This must always be an isolated env.", "25.12. 06:01", project="Other")
        self.assertEqual(self.found(), {})

    def test_the_command_and_its_dry_run(self):
        want = self.pairs()
        out = self.cli("duplicates", "--dry-run")
        self.assertEqual(sum(" would go: " in line for line in out.splitlines()), len(want))
        self.assertEqual(self.found(), want)
        self.assertIn(f"{len(want)} contained entr(ies) removed", self.cli("duplicates"))
        self.assertEqual(self.found(), {})

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tasks.main(["--db", self.db, "decision", "compact", *args])
        return out.getvalue()


class Recording(Env):
    """D-713: the same words of one message are not recorded twice."""
    WHOLE, PART = PAIRS["465"][1], PAIRS["465"][0]

    def said(self, words, said="chat s 25.12. 04:04", **kw):
        with mock.patch.object(actions, "_judge_gate", return_value=[]):
            return self.add(words=words, source=said, **kw)

    def refused(self, words, holder, **kw):
        with self.assertRaisesRegex(ValueError, f"NOT SAVED: {holder}"):
            self.said(words, **kw)

    def test_every_real_pair_is_refused_both_ways(self):
        for n, (part, whole) in enumerate(PAIRS.values()):
            said = f"chat s 25.12. 04:0{n}"
            keep = self.said(whole, said)
            self.refused(part, keep, said=said)
            self.refused(part.upper() + " !", keep, said=said)
            short = self.said(part, f"chat t 25.12. 04:0{n}")
            why = "stand completely" if n == 0 else "extend that one"           # D-653's pair: the same words
            with self.assertRaisesRegex(ValueError, f"{short} .*{why}"):
                self.said(whole, f"chat t 25.12. 04:0{n}")
        self.refused(PAIRS["653"][0], "D-001", said="chat s 25.12. 04:00; the second line")

    def test_what_is_recorded(self):
        keep = self.said(self.WHOLE, summary="tooltips say more")
        self.said(self.PART, "chat s 26.12. 10:00")                              # another message
        self.said("something the entry does not hold")                           # another point, other words
        self.refused(self.PART, keep, summary="tooltips say more")               # the same summary says nothing
        self.said(self.PART, summary="keywords explain themselves")              # which point
        self.add(words=self.PART, author="task-manager", source="chat s 25.12. 04:04",
                 judged={d["id"]: "fits" for d in store.list_decision_entries(self.conn)})

    def test_a_knowing_replacement_is_recorded(self):
        keep = self.said(self.WHOLE)
        with mock.patch.object(actions, "_judge_gate", return_value=[]):
            new = self.add(words=self.PART, source="chat s 25.12. 04:04", judged={keep: f"replaces:{self.PART}"})
        self.assertIsNone(self.get(keep))
        self.assertIsNotNone(self.get(new))

    def test_the_command_refuses_too(self):
        keep = self.said(self.WHOLE)
        argv = ["--db", self.db, "decision", "add", "--project", "none", "--author", "owner", "--title", "Again", "--topic", "x",
                "--words", self.PART, "--source", "chat s 25.12. 04:04"]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                code = tasks.main(argv)
            except SystemExit as e:
                code = e.code
        self.assertTrue(code)
        self.assertIn(f"NOT SAVED: {keep}", err.getvalue())


# ---- entirely contained (D-715): real entries (a copy of the store on 1.1.2027)

RV = ("The usage review should only improve the prediction model, and might suggest architectural changes, but "
      "those are up to me in the end.")
BACK = "The prediction mdel should also backwards calculate the variance from usage data."
CALC = "The calculation should happen in code."
D141 = ('"A night session should only run, if using a full session window means that after that session is done, at '
        "the time of session reset, the model predicts that usage will be below the set threshhold. The modell "
        "itself should also not have 25 percent spare, thats what the reserve threshholfd is for. "
        f'{BACK} {CALC} {RV} The variance/inaccuracy of usage mdoel should also be shown in the ui"')
D142 = dict(words=f'(same message as D-141) "{BACK} {CALC} {RV}"', scope="AFClaude usage review, pacing",
            interpretation="none.",
            summary="The usage review improves the prediction model only; it may suggest architectural changes, but "
                    "the owner decides. The prediction model back-calculates its own variance from usage data, in "
                    "code (not in the review).")
PROOF = [{"text": BACK, "quote": BACK}, {"text": CALC, "quote": CALC}, {"text": RV, "quote": RV},
         {"text": "The usage review improves the prediction model only; it may suggest architectural changes, but "
                  "the owner decides.", "quote": RV},
         {"text": "The prediction model back-calculates its own variance from usage data, in code (not in the "
                  "review).", "quote": f"{BACK} {CALC}"},
         {"text": "AFClaude usage review, pacing", "quote": "AFClaude"}]
SAID = "the export button is always green so that I can find it again"
TM = dict(actor=f"task-manager:{SID}", via="cli", autonomous=True, session=SID)


class Contained(Env):
    def entry(self, words, said, project="AFClaude", **kw):
        with mock.patch.object(actions, "_judge_gate", return_value=[]), \
                mock.patch.object(actions, "_refuse_duplicate"):
            return self.add(words=words, source=f"chat {said}", project=project, **kw)

    def found(self):
        return {g["id"]: k["id"] for g, k in dc.duplicates(self.conn)}

    def usage(self):
        keep = self.entry(D141, "s 04.10. 19:00", scope="AFClaude", summary="a night runs only below it")
        return self.entry(said="s 04.10. 19:00", **D142), keep

    def proof(self, goes, stays, pairs=PROOF, **kw):
        return {"kind": "remove", "ids": [goes], "by": stays, "reason": "all of it is there", "contained": pairs, **kw}

    def confirm(self, n, **who):
        return self.do("decision.compact_confirm", proposal=n, why="read both", **(who or TM))

    def test_words_of_another_message_go_by_themselves(self):
        keep = self.entry(f"{SAID}, and three clicks at most", "a 01.01. 10:00")
        old = self.entry(SAID, "b 02.01. 10:00")
        self.assertEqual(self.found(), {old: keep})
        self.do("decision.compact_add", proposals_list=[
            {"kind": "categories", "ids": [keep], "reason": "r", "after": {"topics": ["ui"]}}], **AGENT)
        self.assertIsNone(self.get(old))
        card, = dc.page(self.conn)["approved"]
        self.assertIn(f"Contained in {keep}, removed without asking", card["what"])
        self.assertIn(f"contained in {keep}, removed without asking",
                      tasks.gone_line(store.decision_successor(self.conn, old)))
        a = next(a for a in store.audit_log(self.conn, 50) if a["action"] == "decision.compact_duplicate")
        self.assertEqual((a["actor"], a["after"]["decision"]), ("AFClaude", "D-715"))
        self.do("decision.compact_undo", proposal=card["id"], **OWNER)
        self.assertEqual((self.get(old)["words"], self.found()), (SAID, {}))

    def test_words_alone_are_no_proof(self):
        keep = f"{SAID}, 2 ok, Up to 5, A, and Yes but only on the first two weeks of every month please"
        self.entry(keep, "a 01.01. 10:00")
        for n, words in enumerate(("2 ok", "Up to 5", "ok to all of it",
                                   "Yes but only on the first two weeks of every month")):
            self.entry(words, f"b{n} 02.01. 10:00")
        self.entry(SAID, "c 02.01. 10:00", summary="about the import button")
        self.entry("1 ok", "d 04.10. 18:00", summary="x")           # D-146 / D-183
        self.entry("1 ok", "e 04.10. 23:00")
        for n in range(4):                                          # D-642..645
            self.entry(ANSWERS, "f 25.12. 19:56", summary=f"Answer to point {n}")
        self.assertEqual(self.found(), {})

    def test_never_by_itself_into_a_narrower_entry(self):
        self.entry(f"{SAID} in this project", "a 01.01. 10:00")
        self.entry(SAID, "b 02.01. 10:00", project="none")
        self.assertEqual(self.found(), {})

    def test_a_confirmed_proof(self):
        goes, keep = self.usage()
        self.assertEqual(self.found(), {})
        n, = self.propose(self.proof(goes, keep))
        page = dc.page(self.conn)
        self.assertEqual((page["open"], page["total"]), ([], 0))                # not the owner's to approve
        self.assertIsNotNone(self.get(goes))
        with self.assertRaises(actions.Forbidden):                              # a worker doesn't confirm
            self.confirm(n, **AGENT)
        with self.assertRaises(actions.Forbidden):
            self.do("decision.compact_decline", proposal=n, why="x", **AGENT)
        with self.assertRaisesRegex(ValueError, "say why"):
            self.do("decision.compact_confirm", proposal=n, why=" ", **TM)
        self.assertEqual(self.confirm(n)["removed"], goes)
        self.assertIsNone(self.get(goes))
        self.assertEqual(store.decision_successor(self.conn, goes)["contained_in"], keep)
        card, = dc.page(self.conn)["approved"]
        self.assertIn(f"Contained in {keep}, removed without asking", card["what"])
        a = next(a for a in store.audit_log(self.conn, 50) if a["action"] == "decision.compact_contained")
        self.assertEqual((a["actor"], a["after"]["decision"], a["after"]["confirmed_by"]),
                         ("AFClaude", "D-715", TM["actor"]))
        self.do("decision.compact_undo", proposal=n, **OWNER)
        self.assertEqual(self.get(goes)["words"], D142["words"])
        with self.assertRaisesRegex(ValueError, "the owner kept it"):           # not removed again by itself
            self.propose(self.proof(goes, keep))

    def test_a_proof_that_is_none(self):
        goes, keep = self.usage()
        bad = {
            "doesn't stand in": [*PROOF[:-1], {"text": PROOF[-1]["text"], "quote": "every project"}],
            "no quote of .* of D-002's words": PROOF[1:],
            "no quote of .* summary": PROOF[:3] + PROOF[5:],
            "doesn't say": [*PROOF, {"text": "never at night", "quote": BACK}],
        }
        for why, pairs in bad.items():
            with self.subTest(why), self.assertRaisesRegex(ValueError, why):
                self.propose(self.proof(goes, keep, pairs))
        with self.assertRaisesRegex(ValueError, "loses only"):
            self.propose(self.proof(goes, keep, [{"text": RV, "quote": BACK}, *PROOF]))
        narrow = self.entry(D141, "t 04.10. 19:00", summary="a point of its own")
        wide = self.entry(BACK, "u 04.10. 19:00", project="none")
        with self.assertRaisesRegex(ValueError, "another project's|fewer projects"):
            self.propose(self.proof(wide, narrow, PROOF[:1]))
        self.assertEqual(store.decision_proposals(self.conn), [])

    def test_a_proof_beside_the_suggestion_that_waits(self):
        goes, keep = self.usage()
        old, = self.propose(remove(goes, keep))
        n, = self.propose(self.proof(goes, keep))
        self.assertEqual([c["id"] for c in dc.page(self.conn)["open"]], [old])
        self.assertEqual(self.do("decision.compact_decline", proposal=n, why="unsure", **TM)["asked"], old)
        self.assertEqual([c["id"] for c in dc.page(self.conn)["open"]], [old])
        n, = self.propose(self.proof(goes, keep))                              # a decline is not the owner's no
        self.confirm(n)
        self.assertEqual((self.status(old), dc.page(self.conn)["open"]), ("rejected", []))

    def test_a_declined_proof_becomes_an_ordinary_suggestion(self):
        goes, keep = self.usage()
        n, = self.propose(self.proof(goes, keep))
        self.do("decision.compact_decline", proposal=n, why="the scope differs", **TM)
        card, = dc.page(self.conn)["open"]
        self.assertEqual(card["id"], n)
        self.assertIn("Not removed by itself: the scope differs", card["reason"])
        with self.assertRaisesRegex(actions.Conflict, "no contained proof"):
            self.confirm(n)
        self.approve(n)
        self.assertIsNone(self.get(goes))

    def test_a_changed_entry_is_not_confirmed(self):
        goes, keep = self.usage()
        n, = self.propose(self.proof(goes, keep))
        self.do("decision.edit", decision=keep, interpretation="something else", **OWNER)
        with self.assertRaisesRegex(actions.Conflict, "out of date"):
            self.confirm(n)
        self.assertIsNotNone(self.get(goes))

    def test_the_command(self):
        goes, keep = self.usage()
        n, = self.propose(self.proof(goes, keep))
        out = self.cli("contained")
        for text in (f"#{n} {goes} contained in {keep}?", BACK, "--- proof ---", "1 proof(s) wait"):
            self.assertIn(text, out)
        self.assertIn(f"{goes} removed", self.cli("contained", "--confirm", str(n), "--why", "read"))
        self.assertIn("0 proof(s) wait", self.cli("contained"))

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tasks.main(["--db", self.db, "decision", "compact", *args])
        return out.getvalue()


class Migration(Env):
    def test_a_database_that_gets_the_tables_is_backed_up_first(self):
        self.conn.execute("DROP TABLE decision_proposals")
        self.conn.commit()
        store.init(self.conn)
        self.assertEqual(len([f for f in os.listdir(self.tmp) if ".precompaction-" in f]), 1)
        store.init(self.conn)
        self.assertEqual(len([f for f in os.listdir(self.tmp) if ".precompaction-" in f]), 1)


if __name__ == "__main__":
    unittest.main()
