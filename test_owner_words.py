#!/usr/bin/env python3
"""Tests for the owner's words as evidence (phase 4b Q2 W1; D-104, D-198, D-235, D-285): owner_words.find over
the inbox and a transcript, decision.add by an autonomous session (actions, CLI), decision.confirm against an
owner message that names the id, a proposal's `supersedes`, and that every text AFClaude types into tmux starts
with a keep-alive prefix (so it never passes for the owner's). Synthetic data onlyonceonly.

    python3 -m unittest test_owner_words
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import testenv  # noqa: F401  (hermetic DB/config; before any AFClaude module)
import actions
import host  # noqa: E402
import keepalive
import owner_words
import prompts
import store
import tasks

SID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
AT = "2026-10-23T14:19:00.000Z"          # 16:19 in Berlin


def entry(text, *, kind="human", uuid="u1", ts=AT, side=False, meta=False, content=None, type="user"):
    e = {"type": type, "uuid": uuid, "timestamp": ts, "isSidechain": side, "isMeta": meta,
         "message": {"role": "user", "content": content if content is not None else text}}
    if kind is not None:
        e["origin"] = {"kind": kind}
    return e


def pasted(text, pid="ab12"):
    """What Claude Code stores for a long text typed with `tmux send-keys -l` (the shape of a real entry,
    text synthetic): a bracketed paste, origin human, promptSource typed, isMeta unset."""
    return f'\n\n<pasted_content id="{pid}">\n{text}\n</pasted_content id="{pid}">\n'


def queued(text, *, kind="human", uuid="u1", ts=AT, side=False):
    """What Claude Code stores for a message typed while a turn is running: an attachment, no user entry."""
    return {"type": "attachment", "uuid": uuid, "timestamp": ts, "isSidechain": side,
            "attachment": {"type": "queued_command", "commandMode": "prompt", "origin": {"kind": kind}, "prompt": text}}


def typed_entry(text, **kw):
    e = entry(pasted(text), **kw)
    e.update({"promptSource": "typed", "turnOrigin": "human", "userType": "external", "entrypoint": "cli"})
    return e


class Env(unittest.TestCase):
    def setUp(self):
        testenv.no_decision_gate(self)
        self.tmp = tempfile.mkdtemp(prefix="afc-ownerwords-")
        self.db = os.path.join(self.tmp, "afclaude.db")
        self.proj = os.path.join(self.tmp, "projects")
        os.makedirs(os.path.join(self.proj, "p"))
        self.conn = store.connect(self.db, create=True)
        for patch in (mock.patch.object(keepalive, "PROJECTS_DIR", self.proj),
                      mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": SID}, clear=False)):
            patch.start()
            self.addCleanup(patch.stop)

    def managed(self, session):
        """`session` is AFClaude's task-manager, the only autonomous caller who may record a decision."""
        row = store.get_project(self.conn, "AFClaude") or store.add_project(self.conn, "AFClaude", None, host.repo_dir())
        store.update_project(self.conn, row["id"], manager_session=session)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, True)

    def inbox(self, text, session=SID, by="owner", at=None):
        m = store.add_inbox(self.conn, text, session, by)
        if at:
            self.conn.execute("UPDATE inbox_messages SET created_at = ? WHERE id = ?", (at, m["id"]))
        self.conn.commit()
        return m["id"]

    def transcript(self, *entries, session=SID):
        with open(os.path.join(self.proj, "p", f"{session}.jsonl"), "w", encoding="utf-8") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

    def find(self, quotes, **kw):
        return owner_words.find(self.conn, quotes, kw.pop("session", SID), **kw)


class Lookup(Env):
    def test_an_inbox_message_matches_and_a_mismatch_is_refused(self):
        n = self.inbox("Yes, record it:   keep the\ntitles, and add topics.")
        ev = self.find("keep the titles, and add topics")                      # whitespace is normalised
        self.assertEqual(ev.ref, f"inbox:{n}")
        self.assertEqual(ev.label[:9], f"inbox #{n} ")
        for bad in ("Keep the titles", "keep the titels", "never ever said"):       # case and typos must match exactly
            with self.assertRaisesRegex(owner_words.OwnerWordsError, "none of the owner's messages"):
                self.find(bad)

    def test_only_the_owners_messages_of_this_session_count(self):
        self.inbox("said by someone else", by="cli")
        self.inbox("said in another session", session=OTHER)
        for q in ("someone else", "another session"):
            with self.assertRaises(owner_words.OwnerWordsError):
                self.find(q)

    def test_the_session_chain_counts_both_ways(self):
        # review S4 (D-328): the MCP server keeps the pre-/clear id, the CLI follows the new one; the
        # owner's words on either side of a /clear count for both, an unrelated session's still don't
        mid, new = "33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444"
        for old, to in ((SID, mid), (mid, new)):
            store.state_set(self.conn, "keepalive", json.dumps(["cleared", old]),
                            json.dumps({"to": to, "at": AT}), "runner:keepalive", "runner")
        self.conn.commit()
        self.transcript(entry("said before the clear", uuid="b1"))
        self.transcript(entry("said after the clear", uuid="a1"), session=new)
        self.inbox("an inbox line in the middle")
        self.inbox("said in another session", session=OTHER)
        self.assertEqual(store.session_family(self.conn, mid), [SID, mid, new])
        self.assertEqual(self.find("said before the clear", session=new).ref, f"chat:{SID}:b1")
        self.assertEqual(self.find("said after the clear").ref, f"chat:{new}:a1")
        self.assertEqual(self.find("said after the clear", session=mid, ref=f"chat:{new}:a1").ref, f"chat:{new}:a1")
        self.assertTrue(self.find("an inbox line in the middle", session=new).ref.startswith("inbox:"))
        with self.assertRaises(owner_words.OwnerWordsError):
            self.find("said in another session", session=new)
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "another session's chat"):
            self.find("said after the clear", session=new, ref=f"chat:{OTHER}:a1")

    def test_a_transcript_owner_prompt_matches(self):
        self.transcript(entry("Recording questions, A", uuid="abc"))
        ev = self.find("Recording questions, A")
        self.assertEqual(ev.ref, f"chat:{SID}:abc")
        self.assertEqual(ev.at, datetime(2026, 10, 23, 14, 19, tzinfo=timezone.utc))   # the message's time
        self.assertEqual(ev.label, f"chat {SID} 23.10. 16:19")
        self.assertEqual(self.find("Recording questions", ref=f"chat:{SID}:abc").ref, ev.ref)

    def test_a_message_typed_during_a_turn_matches(self):
        words = "the exact words that are quoted"
        self.transcript(queued(words, uuid="a", kind="task-notification"), queued(words, uuid="b", kind="peer"),
                        queued(words, uuid="c", side=True), queued("[keep-alive] " + words, uuid="d"),
                        queued("[AFClaude inbox #3] The owner wrote this: " + words, uuid="e"))
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "none of the owner's messages"):
            self.find(words)
        self.transcript(queued(words, uuid="z"))
        self.assertEqual(self.find(words).ref, f"chat:{SID}:z")

    def test_what_is_not_an_owner_prompt_is_refused(self):
        words = "the exact words that are quoted"
        self.transcript(
            entry("[keep-alive] A new run starts: " + words, uuid="a"),                    # AFClaude's own texts
            entry("[AFClaude inbox #3] The owner wrote this: " + words, uuid="b"),         # an inbox delivery
            entry("This session was compacted: " + words, uuid="c"),
            entry("/compact " + words, uuid="d"),
            entry(words, uuid="e", side=True),                                              # a sidechain
            entry(words, uuid="f", kind="peer"),                                            # a peer message
            entry(words, uuid="g", kind=None),                                              # no origin
            entry(words, uuid="h", meta=True),
            entry(None, uuid="i", content=[{"type": "tool_result", "content": words}]),     # a tool result
            entry(words, uuid="j", type="assistant"),
            entry("[Request interrupted by user] " + words, uuid="k"))
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "none of the owner's messages"):
            self.find(words)
        self.transcript(entry("really: " + words, uuid="z"))                               # the owner's own
        self.assertEqual(self.find(words).ref, f"chat:{SID}:z")

    def test_a_pasted_afclaude_text_is_not_an_owner_prompt(self):
        """A long text AFClaude typed arrives as a <pasted_content> block (origin human): unwrapped first."""
        words = "the exact words that are quoted"
        self.transcript(
            typed_entry("[keep-alive] A new run starts: " + words, uuid="a"),
            typed_entry("[keep-alive] This session was compacted (D-144): " + words, uuid="b"),
            typed_entry("[AFClaude inbox #3] The owner wrote this: " + words, uuid="c"),
            typed_entry("This session was compacted: " + words, uuid="d"),
            typed_entry("[AFClaude] your usage limit has reset: " + words, uuid="e"),
            # a leading AFClaude block makes the whole prompt AFClaude's, whatever follows it
            entry(pasted("[keep-alive] Go on.") + "also, " + words, uuid="f"))
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "none of the owner's messages"):
            self.find(words)
        kinds = [owner_words.prompt_kind(typed_entry(t), pasted(t)) for t in
                 ("[keep-alive] x", "[AFClaude inbox #3] x", "[AFClaude] x", "x")]
        self.assertEqual(kinds, ["keepalive", "inbox", "keepalive", "owner"])

    def test_a_pasted_text_without_a_prefix_stays_the_owners(self):
        words = "the exact words that are quoted"
        self.transcript(typed_entry("my own notes, pasted: " + words, uuid="p"),
                        entry(words + " first, then " + pasted("[keep-alive] AFClaude text"), uuid="q"))
        self.assertEqual(owner_words.owner_prompt(typed_entry("my notes: " + words)), "my notes: " + words)
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "2 owner messages"):    # p and q: both the owner's
            self.find(words)
        self.assertEqual(self.find(words, ref=f"chat:{SID}:p").ref, f"chat:{SID}:p")
        self.assertEqual(owner_words.unwrap_paste(pasted("x y")), "x y")
        self.assertEqual(owner_words.unwrap_paste("no block here"), "no block here")

    def test_unwrap_joins_a_chunk_seam(self):
        """A long text pasted in two chunks has a close/open tag pair mid-text: joined, nothing else touched."""
        seam = '\n</pasted_content id="7">\n\n\n<pasted_content id="7">\n'
        self.assertEqual(owner_words.unwrap_paste('\n\n<pasted_content id="7">\nabc def' + seam + 'ghi jkl\n</pasted_content id="7">\n'),
                         "abc defghi jkl")
        self.assertEqual(owner_words.unwrap_paste('\n<pasted_content id="7">\n' + "a" + seam + "b" + seam + "c\n</pasted_content id=\"7\">\n"), "abc")
        self.assertEqual(owner_words.unwrap_paste("plain" + seam + "text"), "plain" + seam + "text")   # no leading block: as before

    def test_every_keepalive_prefix_is_what_the_rule_refuses(self):
        for p in owner_words.KEEPALIVE_PREFIXES:
            self.assertIsNone(owner_words.owner_prompt(entry(p + " owner words here")), p)
            self.assertIsNone(owner_words.owner_prompt(typed_entry(p + " owner words here")), p)
        self.assertEqual(owner_words.owner_prompt(entry("owner words here")), "owner words here")

    def test_several_matches_need_from(self):
        a = self.inbox("first: use the quick path")
        self.transcript(entry("later again: use the quick path", uuid="u2", ts="2026-10-24T08:00:00.000Z"))
        with self.assertRaises(owner_words.OwnerWordsError) as cm:
            self.find("use the quick path")
        self.assertIn("2 owner messages", str(cm.exception))
        self.assertIn(f"inbox:{a}", str(cm.exception))
        self.assertIn(f"chat:{SID}:u2", str(cm.exception))
        self.assertEqual(self.find("use the quick path", ref=f"inbox:{a}").ref, f"inbox:{a}")
        self.assertEqual(self.find("use the quick path", ref=f"chat:{SID}:u2").ref, f"chat:{SID}:u2")

    def test_a_bad_from_is_refused(self):
        self.inbox("some more words")
        for ref, msg in (("garbage", "write inbox"), (f"chat:{OTHER}:u", "another session"),
                         ("inbox:999", "no such owner message"), (f"chat:{SID}:nope", "no such owner message")):
            with self.assertRaisesRegex(owner_words.OwnerWordsError, msg):
                self.find("some more words", ref=ref)

    def test_several_quotes_all_come_from_one_message(self):
        n = self.inbox("alphabetical betaversions gammaradiate deltaairlines")
        self.inbox("alphabetical onlyonceonly")
        self.assertEqual(self.find(["alphabetical", "deltaairlines"]).ref, f"inbox:{n}")
        with self.assertRaises(owner_words.OwnerWordsError):
            self.find(["alphabetical", "onlyonceonly", "deltaairlines"])

    def test_empty_quote_no_session_and_unreadable_transcript(self):
        for q in ("", "  ", []):
            with self.assertRaisesRegex(owner_words.OwnerWordsError, "quote of the owner's words"):
                self.find(q)
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "no session id"):
            owner_words.find(self.conn, "x y z", None)
        os.makedirs(os.path.join(self.proj, "p", f"{OTHER}.jsonl"))                         # exists, can't be read
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "can't read the transcript"):
            self.find("x y z", session=OTHER)

    def test_a_quote_is_matched_on_word_boundaries_and_needs_a_minimum(self):
        self.inbox("we decided: keeping the titles unchanged, thanks")
        self.find("keeping the titles")                                                  # 3 words
        self.find("unchanged, thanks")                                                   # 17 characters
        for short in ("titles", "the titles", "yes", "keeping"):
            with self.assertRaisesRegex(owner_words.OwnerWordsError, "too short"):
                self.find(short)
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "too short"):
            self.find(["keeping the titles", "titles"])                                  # every quote counts
        for inside in ("keeping the tit", "eping the titles", "decided: keeping the titles un"):
            with self.assertRaisesRegex(owner_words.OwnerWordsError, "none of the owner's messages"):
                self.find(inside)                                                        # not on word boundaries

    def test_word_and_since(self):
        self.inbox("please confirm D-123 now")
        with self.assertRaises(owner_words.OwnerWordsError):
            self.find("D-12", word=True)                                                  # not inside D-123
        self.assertTrue(self.find("D-123", word=True).ref.startswith("inbox:"))
        with self.assertRaisesRegex(owner_words.OwnerWordsError, "none of the owner's messages"):
            self.find("D-123", word=True, since=datetime(2999, 1, 1, tzinfo=timezone.utc))


class Write(Env):
    def do(self, name, *, actor="cli", via="cli", autonomous=False, **params):
        return actions.perform(self.conn, name, params, actor=actor, via=via, autonomous=autonomous)

    def record(self, quotes="the exact words", **kw):
        kw.setdefault("session", SID)
        return self.do("decision.add", project="none", title="Said in chat", topics=["chat"], author="owner", words=quotes,
                       autonomous=True, **kw)

    def propose(self, title="Reworded", **kw):
        """A task-manager entry that changes an owner's one (D-322: only that waits as a proposal)."""
        if "supersedes" not in kw:
            kw["supersedes"] = [self.do("decision.add", project="none", title=f"Base of {title}", topics=["t"], author="owner",
                                        words="anything at all")["id"]]
        return self.do("decision.add", project="none", title=title, topics=["t"], author="task-manager", **kw)

    def count(self):
        return self.conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]

    def test_an_autonomous_session_records_against_an_inbox_message(self):
        n = self.inbox("the owner says: the exact words, verbatim")
        r = self.record("the exact words,   verbatim")
        d = store.get_decision_entry(self.conn, r["id"])
        self.assertEqual((d["state"], d["author"], d["words"]), ("active", "owner", "the exact words, verbatim"))
        self.assertEqual(d["date"], datetime.now(owner_words.BERLIN).strftime("%Y-%m-%d %H:%M"))   # the message's time
        self.assertTrue(d["source"].startswith(f"inbox #{n} "), d["source"])
        a = [x for x in store.audit_log(self.conn, 10, target_type="decision") if x["action"] == "decision.add"][0]
        self.assertEqual(a["after"]["evidence"], f"inbox:{n}")

    def option_row(self, text="Forecast design chats again", session=SID, origin="option"):
        q = store.ask_question(self.conn, "Which way?", None, session, "Which way", [text, "Leave it"])
        m = store.add_inbox(self.conn, text, session, "owner", question_id=q["id"], origin=origin)
        self.conn.commit()
        return q["id"], m["id"]

    def test_the_owners_click_on_an_answer_button_is_recorded_with_its_exact_text(self):
        qid, n = self.option_row()
        r = self.record("Forecast design chats   again", ref=f"inbox:{n}")
        d = store.get_decision_entry(self.conn, r["id"])
        self.assertEqual((d["state"], d["author"], d["words"]), ("active", "owner", "Forecast design chats again"))
        self.assertEqual(d["source"], f'option "Forecast design chats again" of question #{qid} (inbox #{n})')
        a = [x for x in store.audit_log(self.conn, 10, target_type="decision") if x["action"] == "decision.add"][0]
        self.assertEqual(a["after"]["evidence"], f"inbox:{n}")

    def test_a_click_is_not_free_speech(self):
        qid, n = self.option_row()
        for words in ("Forecast design chats", "design chats again", "Leave it", "Forecast design chats again, please",
                      ["Forecast design chats again", "and more"]):
            with self.assertRaisesRegex(actions.Forbidden, f"click on an answer button of question #{qid}"):
                self.record(words, ref=f"inbox:{n}")
        with self.assertRaisesRegex(actions.Forbidden, "none of the owner's messages"):        # no --from: no match
            self.record("Forecast design chats again")
        with self.assertRaisesRegex(actions.Forbidden, "none of the owner's messages"):        # not even a part of it
            self.record("design chats", ref=None)
        self.assertEqual(self.count(), 0)

    def test_a_clicked_suggested_answer_of_a_reply_counts_the_same_way(self):
        root = store.add_inbox(self.conn, "Should the switch go?", SID, "owner").get("id")
        n = store.add_inbox(self.conn, "Yes, remove the switch", SID, "owner", parent_id=root, origin="option")["id"]
        self.conn.commit()
        with self.assertRaisesRegex(actions.Forbidden, f"answer button of the task-manager's reply in the thread of inbox #{root}"):
            self.record("remove the switch", ref=f"inbox:{n}")
        with self.assertRaisesRegex(actions.Forbidden, "none of the owner's messages"):        # never without --from
            self.record("Yes, remove the switch")
        d = store.get_decision_entry(self.conn, self.record("Yes, remove the switch", ref=f"inbox:{n}")["id"])
        self.assertEqual(d["source"], 'clicked suggested answer "Yes, remove the switch" of the task-manager\'s reply '
                                      f'in the thread of inbox #{root} (inbox #{n})')

    def test_only_a_real_option_answer_of_this_session_counts(self):
        _, edit = self.option_row("The summary the owner rewrote", origin="edit")
        with self.assertRaisesRegex(actions.Forbidden, "no such owner message"):
            self.record("The summary the owner rewrote", ref=f"inbox:{edit}")
        _, other = self.option_row("An option of another session", session="00000000-0000-4000-8000-0000000000f9")
        with self.assertRaisesRegex(actions.Forbidden, "no such owner message"):
            self.record("An option of another session", ref=f"inbox:{other}")
        n = self.inbox("typed: the exact words of the owner")                                     # typed rows as before
        self.assertEqual(self.record("the exact words of the owner", ref=f"inbox:{n}")["state"], "active")
        self.assertEqual(self.count(), 1)

    def test_the_date_and_source_come_from_a_transcript_message(self):
        self.transcript(entry("we decided: the exact words", uuid="m1"))
        r = self.record("the exact words", source="a note")
        self.assertEqual((r["date"], r["source"]), ("2026-10-23 16:19", f"chat {SID} 23.10. 16:19; a note"))
        self.assertEqual(r["evidence"], f"chat:{SID}:m1")
        self.assertIn("**Date:** 2026-10-23 16:19", store.get_decision_entry(self.conn, r["id"])["body"])

    def test_the_mcp_actor_s_session_is_the_one_searched(self):
        self.inbox("the exact words")
        self.managed(SID)
        r = self.do("decision.add", project="none", title="T", topics=["t"], author="owner", words="the exact words", actor=f"task-manager:{SID}",
                    via="mcp", autonomous=True)                                          # no `session` parameter
        self.assertEqual(r["evidence"].split(":")[0], "inbox")
        self.managed(OTHER)
        with self.assertRaisesRegex(actions.Forbidden, "no stored|none of the owner's messages"):
            self.do("decision.add", project="none", title="T", topics=["t"], author="owner", words="the exact words",
                    actor=f"task-manager:{OTHER}", via="mcp", autonomous=True)

    def test_an_autonomous_session_without_evidence_is_refused_and_nothing_is_written(self):
        self.inbox("something else entirely")
        for kw, msg in (({"quotes": "never ever said"}, "none of the owner's messages"),
                        ({"session": None}, "no session id"),
                        ({"quotes": "  "}, "quote of the owner's words"),
                        ({"quotes": None}, "quote of the owner's words")):
            with self.assertRaisesRegex(actions.Forbidden, msg):
                self.record(**kw)
        self.assertEqual(self.count(), 0)

    def test_several_matches_need_from_and_the_date_is_not_passed(self):
        a = self.inbox("the exact words, once")
        b = self.inbox("the exact words, twice")
        with self.assertRaisesRegex(actions.Forbidden, "2 owner messages"):
            self.record("the exact words")
        self.assertEqual(self.record("the exact words", ref=f"inbox:{b}")["evidence"], f"inbox:{b}")
        with self.assertRaisesRegex(ValueError, "takes its date from the owner's message"):
            self.record("the exact words", ref=f"inbox:{a}", date="2020-01-01")

    def test_repeated_quotes_all_from_one_message(self):
        self.inbox("alphabetical and betaversions, said once")
        self.inbox("gammaradiate, said elsewhere")
        r = self.record(["alphabetical", "betaversions"])
        self.assertEqual(store.get_decision_entry(self.conn, r["id"])["words"], 'alphabetical" ... "betaversions')
        with self.assertRaisesRegex(actions.Forbidden, "none of the owner's messages"):
            self.record(["alphabetical", "gammaradiate"])

    def test_the_owners_own_calls_are_unchanged(self):
        r = self.do("decision.add", project="none", title="Own", topics=["t"], author="owner", words="anything at all")
        self.assertEqual(store.get_decision_entry(self.conn, r["id"])["words"], "anything at all")
        with self.assertRaisesRegex(ValueError, "needs the owner's exact words"):
            self.do("decision.add", project="none", title="Own", topics=["t"], author="owner")
        with self.assertRaisesRegex(ValueError, "not used for the owner's own entry"):
            self.do("decision.add", project="none", title="Own", topics=["t"], author="owner", words="x", ref="inbox:1")
        self.assertEqual(self.propose()["state"], "proposed")                              # its own: no evidence

    def test_confirm_by_an_autonomous_session_needs_a_message_naming_the_id(self):
        p = self.propose()["id"]
        kw = dict(actor="cli", via="cli", session=SID, autonomous=True)
        with self.assertRaisesRegex(actions.Forbidden, "needs a message of the owner"):
            self.do("decision.confirm", decision=p, **kw)
        self.inbox(f"please confirm {p[:-1]}x and D-9{p[-1]}")                              # not the id
        with self.assertRaises(actions.Forbidden):
            self.do("decision.confirm", decision=p, **kw)
        n = self.inbox(f"Yes, {p} is fine.")
        r = self.do("decision.confirm", decision=p, **kw)
        self.assertEqual((r["state"], r["evidence"]), ("active", f"inbox:{n}"))
        a = [x for x in store.audit_log(self.conn, 10, target_type="decision") if x["action"] == "decision.confirm"][0]
        self.assertEqual(a["after"]["evidence"], f"inbox:{n}")

    def test_a_message_older_than_the_proposal_does_not_confirm_it(self):
        self.inbox("D-002 sounds good", at="2020-01-01T00:00:00.000Z")
        p = self.propose()["id"]
        self.assertEqual(p, "D-002")                                                  # D-001: the owner's it changes
        with self.assertRaisesRegex(actions.Forbidden, "none of the owner's messages"):
            self.do("decision.confirm", decision=p, actor="cli", via="cli", session=SID, autonomous=True)

    def test_a_message_older_than_the_last_edit_does_not_confirm_the_proposal(self):
        p = self.propose()["id"]
        n = self.inbox(f"{p} sounds good")
        self.conn.execute("UPDATE decisions SET updated_at = ? WHERE id = ?", ("2999-01-01T00:00:00.000Z", p))
        self.conn.commit()                                     # edited after the owner's message (as decision.edit does)
        with self.assertRaisesRegex(actions.Forbidden, "none of the owner's messages"):
            self.do("decision.confirm", decision=p, actor="cli", via="cli", session=SID, autonomous=True)
        self.conn.execute("UPDATE inbox_messages SET created_at = ? WHERE id = ?", ("2999-06-01T00:00:00.000Z", n))
        self.conn.commit()                                     # the owner says it again, after the edit
        self.assertEqual(self.do("decision.confirm", decision=p, actor="cli", via="cli", session=SID,
                                 autonomous=True)["evidence"], f"inbox:{n}")

    def test_several_messages_naming_the_id_need_from(self):
        p = self.propose()["id"]
        self.inbox(f"{p} once")
        b = self.inbox(f"{p} twice")
        with self.assertRaisesRegex(actions.Forbidden, "2 owner messages"):
            self.do("decision.confirm", decision=p, actor="cli", via="cli", session=SID, autonomous=True)
        r = self.do("decision.confirm", decision=p, actor="cli", via="cli", session=SID, autonomous=True, ref=f"inbox:{b}")
        self.assertEqual(r["evidence"], f"inbox:{b}")

    def test_the_owner_confirms_without_a_message_and_a_confirmed_one_is_a_noop(self):
        p = self.propose()["id"]
        self.assertEqual(self.do("decision.confirm", decision=p)["state"], "active")
        self.assertNotIn("evidence", self.do("decision.confirm", decision=p))
        with self.assertRaisesRegex(ValueError, "names the owner's message"):
            self.do("decision.confirm", decision=p, ref="inbox:1")

    def test_confirming_a_proposal_deletes_what_it_supersedes_atomically(self):
        a = self.do("decision.add", project="none", title="Original A", topics=["t"], author="owner", words="words of a")["id"]
        b = self.do("decision.add", project="none", title="Original B", topics=["t"], author="owner", words="words of b")["id"]
        p = self.propose(supersedes=[a, b], words="words of a")
        self.assertEqual(p["supersedes"], f"{a}, {b}")
        d = store.get_decision_entry(self.conn, p["id"])
        self.assertIn(f"**Supersedes:** {a}, {b}", d["body"])
        self.assertEqual(self.count(), 3)                                                    # still in force while waiting
        r = self.do("decision.confirm", decision=p["id"])
        self.assertEqual((r["state"], r["replaced"]), ("active", [a, b]))
        self.assertEqual([x["id"] for x in store.list_decision_entries(self.conn)], [p["id"]])
        log = [x for x in store.audit_log(self.conn, 20, target_type="decision") if x["action"] == "decision.delete"]
        self.assertEqual(sorted(x["target_id"] for x in log), [a, b])
        for x in log:
            self.assertEqual(x["after"]["reason"], f"replaced by {p['id']}")
            self.assertIn("words of", x["before"]["body"])                       # the whole old entry

    def test_the_confirm_is_refused_when_an_original_is_gone_and_nothing_changes(self):
        a = self.do("decision.add", project="none", title="Original A", topics=["t"], author="owner", words="wa")["id"]
        b = self.do("decision.add", project="none", title="Original B", topics=["t"], author="owner", words="wb")["id"]
        p = self.propose(supersedes=[a, b])["id"]
        self.do("decision.delete", decision=b, reason="gone")
        with self.assertRaisesRegex(store.NotFound, f"replaces {b}, which no longer exists"):
            self.do("decision.confirm", decision=p)
        self.assertEqual(store.get_decision_entry(self.conn, p)["state"], "proposed")
        self.assertIsNotNone(store.get_decision_entry(self.conn, a))                          # not deleted either

    def test_supersedes_is_checked_when_the_proposal_is_written(self):
        a = self.do("decision.add", project="none", title="Original", topics=["t"], author="owner", words="w")["id"]
        with self.assertRaisesRegex(store.NotFound, "no decision D-099"):
            self.propose(supersedes=["D-099"])
        with self.assertRaisesRegex(ValueError, "belongs to a task-manager proposal"):
            self.do("decision.add", project="none", title="x", topics=["t"], author="owner", words="w", supersedes=[a])

    def test_a_confirmed_proposal_edit_keeps_its_supersedes_line(self):
        a = self.do("decision.add", project="none", title="Original", topics=["t"], author="owner", words="w")["id"]
        p = self.propose(supersedes=[a])["id"]
        self.do("decision.edit", decision=p, scope="everywhere")
        self.assertIn(f"**Supersedes:** {a}", store.get_decision_entry(self.conn, p)["body"])


class Cli(Env):
    def cli(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict(os.environ, env or {}, clear=False):
            code = tasks.main(["--db", self.db, "decision", *argv])
        return code, out.getvalue(), err.getvalue()

    UNATTENDED = {"CLAUDE_GUARD_DISABLE": "1"}

    def test_an_unattended_cli_records_against_an_owner_message(self):
        self.managed(SID)
        n = self.inbox("alphabetical betaversions gammaradiate")
        add = ["add", "--project", "none", "--title", "Said", "--topic", "t", "--author", "owner"]
        code, _, err = self.cli(*add, "--words", "never ever said", env=self.UNATTENDED)
        self.assertEqual(code, 1)
        self.assertIn("none of the owner's messages", err)
        code, out, _ = self.cli(*add, "--words", "alphabetical", "--words", "gammaradiate", env=self.UNATTENDED)
        self.assertEqual(code, 0)
        self.assertIn(f"recorded against the owner's message inbox:{n}", out)
        d = store.get_decision_entry(store.connect(self.db), "D-001")
        self.assertEqual((d["words"], d["state"]), ('alphabetical" ... "gammaradiate', "active"))
        self.inbox("alphabetical betaversions gammaradiate, again")
        code, _, err = self.cli(*add, "--words", "alphabetical", env=self.UNATTENDED)
        self.assertEqual(code, 1)
        self.assertIn("--from", err)
        code, _, err = self.cli(*add, "--words", "alphabetical", "--from", f"inbox:{n}", env=self.UNATTENDED)
        self.assertIn("NOT SAVED: D-001", err)                     # D-713: recorded from that message already
        code, _, _ = self.cli(*add, "--words", "alphabetical", "--from", f"inbox:{n}", "--summary", "another point",
                              env=self.UNATTENDED)
        self.assertEqual(code, 0)

    def test_the_owners_own_cli_needs_no_message(self):
        code, _, _ = self.cli("add", "--project", "none", "--title", "Said", "--topic", "t", "--author", "owner", "--words", "anything")
        self.assertEqual(code, 0)

    def test_confirm_and_supersedes_from_the_cli(self):
        self.cli("add", "--project", "none", "--title", "Original", "--topic", "t", "--author", "owner", "--words", "w")
        self.cli("add", "--project", "none", "--title", "Rewording", "--topic", "t", "--author", "task-manager", "--supersedes", "D-001")
        code, _, err = self.cli("confirm", "D-002", env=self.UNATTENDED)
        self.assertEqual(code, 1)
        self.assertIn("decision.confirm is not an agent's", err)
        code, out, _ = self.cli("confirm", "D-002")
        self.assertEqual(code, 0)
        self.assertIn("replaced (deleted, in the audit log): D-001", out)
        self.assertIsNone(store.get_decision_entry(store.connect(self.db), "D-001"))


class Typed(unittest.TestCase):
    """What AFClaude types into a tmux session reaches the transcript as a "human" prompt: it must start with a
    keep-alive prefix so owner_words never takes it for the owner's (D-198)."""
    def test_every_bundle_typed_into_tmux_starts_with_a_keepalive_prefix(self):
        checked = []
        for kind, b in prompts.BUNDLES.items():
            if not b.flat:
                continue                                                  # hook context or a Haiku call: not typed
            if kind == "compact":
                continue                                                  # unused since D-328: no /compact is typed
            system = {v: "x" for v in prompts.bundle_system(kind)}
            text = prompts.bundle(kind, insert="an insert", **system)
            self.assertTrue(text.lstrip().startswith(owner_words.KEEPALIVE_PREFIXES), f"{kind}: {text[:60]!r}")
            self.assertIsNone(owner_words.owner_prompt(entry(text)), kind)
            self.assertIsNone(owner_words.owner_prompt(typed_entry(text)), kind)   # as a stored bracketed paste
            checked.append(kind)
        self.assertIn("continue", checked)
        # D-328: the /clear the keep-alive types; Claude Code writes it as a command entry, never as the owner's words
        clear = f"<command-name>{keepalive.CLEAR_COMMAND}</command-name>\n<command-message>clear</command-message>"
        self.assertIsNone(owner_words.owner_prompt(entry(clear)))
        self.assertIn("inbox_now", checked)
        self.assertIn("session_end_save", checked)
        for kind in ("sprint_resume", "sprint_ping", "sprint_week_full", "sprint_end"):   # D-403: never the owner's words
            self.assertIn(kind, checked)


if __name__ == "__main__":
    unittest.main()
