#!/usr/bin/env python3
"""Offline tests for start_list.py: what a cleared session gets of the owner's decisions at its start (D-702,
D-704, D-705), the hand-off's categories, and the reminder for a category that is not loaded."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import actions  # noqa: E402
import decisions as dec  # noqa: E402
import identity  # noqa: E402
import identity_hook  # noqa: E402
import start_list as sl  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402

SID = "abcdef01-2345-4678-9abc-def012345678"


def entry(n, topics, words="w" * 50, keywords=("k1", "k2")):
    return {"id": f"D-{n:03d}", "topics": list(topics), "words": f'"{words}"' if words else None,
            "effective_keywords": list(keywords)}


def built(entries, categories=(), of=12, **kw):
    return sl.build(entries, {d["id"]: f"{d['id']} Title {d['id']}" for d in entries}, categories, of, **kw)


def lines(got):
    return [x for p in got.parts for x in p]


def line_of(got, did):
    return next(x for x in lines(got) if x.startswith(did + " "))


class Build(unittest.TestCase):
    def test_every_decision_has_number_title_and_keywords(self):
        got = built([entry(n, ["db"], keywords=[f"kw{n}"]) for n in range(1, 400)], of=12)
        for n in range(1, 400):
            self.assertTrue(line_of(got, f"D-{n:03d}").startswith(f"D-{n:03d} Title D-{n:03d} | kw{n} | "))

    def test_whole_words_up_to_the_limit_the_shortest_first(self):
        es = [entry(n, ["db"], words=f"<{n}" + "x" * (n * 10) + ">") for n in range(1, 150)]
        with mock.patch.object(sl, "WORDS_MAX", 5_000):
            got = built(es)
        shown = [d for d in es if f'"{sl.words_of(d)}"' in line_of(got, d["id"])]
        self.assertEqual(shown, es[:len(shown)])                          # the longest are the ones left out
        self.assertLessEqual(got.words, 5_000)
        self.assertGreater(got.words + len(sl.words_of(es[len(shown)])), 5_000)     # not one more would fit
        for d in es[len(shown):]:                                         # marked, and nothing of the words is there
            self.assertTrue(line_of(got, d["id"]).endswith(sl.TITLE_ONLY))
            self.assertNotIn(f"<{d['id']}", line_of(got, d["id"]))

    def test_an_entry_without_words_is_marked(self):
        self.assertTrue(line_of(built([entry(1, ["db"], words=None)]), "D-001").endswith("| (title only)"))

    def test_the_pages_decisions_come_with_their_category_only(self):
        es = [entry(1, ["dashboard", "db"], "page rule"), entry(2, ["ui"], "colour rule"), entry(3, ["db"], "db rule")]
        got = built(es)
        self.assertTrue(line_of(got, "D-001").endswith(sl.TITLE_ONLY))
        self.assertTrue(line_of(got, "D-002").endswith(sl.TITLE_ONLY))
        self.assertIn('"db rule"', line_of(got, "D-003"))
        got = built(es, ["dashboard"])
        self.assertIn('"page rule"', line_of(got, "D-001"))
        self.assertEqual(got.loaded, ["dashboard"])
        self.assertIn("Categories loaded here in full: dashboard.", got.parts[0])

    def test_a_category_in_work_is_whole_even_past_the_limit(self):
        es = [entry(n, ["sprint"], "s" * 400) for n in range(1, 30)] + [entry(n, ["db"], "d" * 30) for n in range(30, 60)]
        with mock.patch.object(sl, "WORDS_MAX", 5_000):
            got = built(es, ["sprint"])
        self.assertEqual(got.loaded, ["sprint"])
        for n in range(1, 30):
            self.assertIn("s" * 400, line_of(got, f"D-{n:03d}"))
        self.assertTrue(line_of(got, "D-030").endswith(sl.TITLE_ONLY))   # the limit is used up

    def test_no_category_orders_to_load_one(self):
        got = built([entry(1, ["db"])], why="there is no hand-off")
        self.assertIn("NO CATEGORY IS LOADED (there is no hand-off). Before you start on anything, load at least one",
                      got.parts[0][0])
        self.assertIn("decision area TOPIC", got.parts[0][0])
        self.assertIn("NO CATEGORY IS LOADED", built([entry(1, ["db"])], ["gone-topic"]).parts[0][0])

    def test_each_part_stays_under_the_cap(self):
        got = built([entry(n, ["db"], "w" * (n % 700 + 5)) for n in range(1, 600)], ["db"], of=40)
        for i, p in enumerate(got.parts, 1):
            self.assertLess(len(sl.text(p, i, 40)), dec.HOOK_CONTEXT_CAP)
        self.assertEqual([x.split(" ", 1)[0] for x in lines(got) if x.startswith("D-")],
                         [f"D-{n:03d}" for n in range(1, 600)])              # all, once, in order

    def test_words_give_way_when_the_parts_are_full_and_it_says_so(self):
        es = [entry(n, ["db"], "w" * 200) for n in range(1, 150)]
        got = built(es, of=3)
        self.assertEqual(len([x for x in lines(got) if x.startswith("D-")]), 149)
        left = [d for d in es if line_of(got, d["id"]).endswith(sl.TITLE_ONLY)]
        self.assertTrue(left)
        self.assertIn(f"START LIST FULL: {len(left)} more decisions", "\n".join(got.parts[0]))

    def test_a_category_that_does_not_fit_is_not_called_loaded(self):
        es = [entry(n, ["big"], "b" * 900) for n in range(1, 60)] + [entry(n, ["small"], "s" * 50) for n in range(60, 70)]
        got = built(es, ["big", "small"], of=3)
        self.assertEqual((got.loaded, got.left_out), (["small"], ["big"]))
        first = "\n".join(got.parts[0])
        self.assertIn("Categories loaded here in full: small.", first)
        self.assertIn("Categories in work that did NOT fit here: big. Load them now: `python3 tasks.py decision area big`",
                      first)

    def test_titles_that_do_not_fit_are_named(self):
        got = built([entry(n, ["db"]) for n in range(1, 900)], of=2)
        self.assertRegex(got.parts[0][0], r"^START LIST CUT: \d+ more decisions \(D-\d+ \.\. D-899\)")
        self.assertEqual(got.cut + len([x for x in lines(got) if x.startswith("D-")]), 899)
        for i, p in enumerate(got.parts, 1):
            self.assertLess(len(sl.text(p, i, 2)), dec.HOOK_CONTEXT_CAP)

    def test_the_header_asks_for_keyword_corrections(self):
        head = sl.text([], 1, 12)
        self.assertIn("Keywords missing or wrong? Correct them as soon as you see it: `python3 tasks.py decision "
                      "keywords D-NNN add|remove KW...`", head)
        self.assertIn("never the rule", head)


class Db(unittest.TestCase):
    """The hook, the hand-off's field and the reminder against a database."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="afc-startlist-")
        self.db = os.path.join(self.tmp, "afclaude.db")
        self.conn = store.connect(self.db, create=True)
        self.addCleanup(self.conn.close)
        testenv.no_decision_gate(self)
        store.add_project(self.conn, "p", path=dec.HERE)
        store.update_project(self.conn, "p", manager_session=SID)
        for title, topics, words in (("Clear point", ["compaction", "keep-alive"], "clear at its own point"),
                                     ("Tile colour", ["dashboard"], "the tile is red at the point"),
                                     ("Backup place", ["backup"], "backups go to the block volume")):
            actions.perform(self.conn, "decision.add", dict(title=title, topics=topics, words=words, author="owner",
                                                            keywords=[title.split()[0].lower()], project="p"),
                            actor="cli", via="cli")
        self.path = os.path.join(self.tmp, "t.jsonl")
        self.says()

    def says(self, *texts):
        """The session's transcript: these texts as tool results."""
        with open(self.path, "w") as f:
            for t in texts:
                f.write(json.dumps(t if isinstance(t, dict) else {"type": "user", "message": {"content": [
                    {"type": "tool_result", "content": t}]}}) + "\n")
        import keepalive
        p = mock.patch.object(keepalive, "transcript_path", lambda sid, conn=None: self.path)
        p.start()
        self.addCleanup(p.stop)

    def handoff(self, **kw):
        return store.add_handoff(self.conn, SID, dict({"summary": "s", "working_notes": ["tests: none"]}, **kw))

    def start(self, part=1, of=12):
        got = dec.hook_output(part, of, {"source": "clear", "cwd": dec.HERE}, self.db)
        return got and got["hookSpecificOutput"]["additionalContext"]

    def note(self, decisions=(), topics=(), session=SID, agent=None):
        return sl.category_note(self.conn, session, agent, [store.get_decision_entry(self.conn, d) for d in decisions],
                                topics)

    def test_the_start_loads_the_hand_offs_categories(self):
        self.handoff(categories=["dashboard"])
        text = self.start()
        self.assertIn("Categories loaded here in full: dashboard.", text)
        self.assertIn('D-002 Tile colour | tile | "the tile is red at the point"', text)
        self.assertNotIn("NO CATEGORY", text)

    def test_the_start_without_a_hand_off_orders_to_load_one(self):
        text = self.start()
        self.assertIn("NO CATEGORY IS LOADED (there is no hand-off)", text)
        self.assertIn("D-002 Tile colour | tile | (title only)", text)
        self.assertIn('D-003 Backup place | backup | "backups go to the block volume"', text)

    def test_a_hand_off_must_name_a_category_in_use(self):
        for bad in ({}, {"categories": []}):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "categories needs at least one"):
                self.handoff(**bad)
        with self.assertRaisesRegex(ValueError, "no decision has the category dashbord"):
            self.handoff(categories=["dashbord"])
        h = self.handoff(categories=["Backup"])
        self.assertEqual(h["body"]["categories"], ["backup"])
        self.assertIn("Decision categories in work: (1) backup", store.render_handoff(h))

    def test_a_project_without_decisions_needs_none(self):
        store.add_project(self.conn, "other", path=self.tmp)
        h = store.add_handoff(self.conn, SID, {"summary": "s", "working_notes": ["tests: none"]}, "other")
        self.assertEqual(h["body"]["categories"], [])

    def test_the_reminder_names_a_category_once(self):
        n = self.note(["D-001"])
        self.assertEqual(n, "Categories not loaded in this session: compaction. You are touching them now: load each once "
                            "before you go on, `python3 tasks.py decision area compaction` (D-705).")
        self.says(n)
        self.assertIsNone(self.note(["D-001"]))                      # said once
        self.assertIn("session: dashboard.", self.note(["D-001", "D-002"]))

    def test_what_is_loaded_is_not_named(self):
        entries = store.list_decision_entries(self.conn)
        self.says(dec.area_text(entries, ["keep-alive", "backup"]))
        self.assertIsNone(self.note(["D-001", "D-003"]))             # one of its categories is loaded
        self.assertIn("session: compaction.", self.note(topics=["compaction", "keep-alive"]))    # written into
        self.handoff(categories=["dashboard"])
        self.says({"type": "attachment", "attachment": {"content": [self.start()]}})
        self.assertIsNone(self.note(["D-002"]))

    def test_a_compaction_starts_anew(self):
        area = dec.area_text(store.list_decision_entries(self.conn), ["backup"])
        self.says(area, {"type": "system", "subtype": "compact_boundary"})
        self.assertIn("session: backup.", self.note(["D-003"]))

    def test_workers_and_other_sessions_get_none(self):
        self.assertIsNone(self.note(["D-001"], agent="a1"))
        self.assertIsNone(self.note(["D-001"], session="0" * 8 + SID[8:]))
        self.assertIsNone(self.note(["D-001"], session=None))

    def test_a_transcript_that_cannot_be_read_is_said(self):
        os.unlink(self.path)
        self.assertIn("Could not check which decision categories", self.note(["D-001"]))

    def test_a_text_that_names_decisions(self):
        self.assertIn("session: compaction, backup.", sl.note_for_text(self.conn, SID, None, "merge (D-001, D-003, D-999)"))
        self.assertIsNone(sl.note_for_text(self.conn, SID, None, "no decision here"))

    def cli(self, *argv):
        out = io.StringIO()
        who = identity.Identity("task-manager:" + SID, "task-manager", session=SID)
        with contextlib.redirect_stdout(out), mock.patch.object(tasks, "who", lambda conn: who):
            self.assertEqual(tasks.main(["--db", self.db, "decision", *argv]), 0)
        return out.getvalue()

    def test_the_commands_say_it(self):
        self.assertIn("Categories not loaded in this session: backup.", self.cli("show", "D-003"))
        self.assertIn("Categories not loaded in this session: dashboard.", self.cli("find", "tile"))
        out = self.cli("add", "--title", "Backup hour", "--topic", "backup", "--topic", "scheduling", "--author",
                       "task-manager", "--none-touch", "another thing", "--shown", "D-003")
        self.assertIn("Categories not loaded in this session: backup, scheduling.", out)
        self.says(self.cli("area", "backup"))
        self.assertNotIn("Categories not loaded", self.cli("show", "D-003"))

    def test_the_mcp_tool_says_it(self):
        import mcp_server as ms
        who = identity.Identity("task-manager:" + SID, "task-manager", session=SID)
        with mock.patch.object(ms, "who", lambda conn: who):
            d = [store.get_decision_entry(self.conn, "D-003")]
            self.assertIn("session: backup.", ms.touched(self.conn, d))


class Hook(unittest.TestCase):
    """identity_hook.py: a brief or a merge that names decisions."""
    def test_which_calls_are_looked_at(self):
        text = identity_hook.named_decisions
        self.assertEqual(text({"tool_name": "Bash", "tool_input": {"command": "git merge x -m 'Merge x (D-701)'"}}),
                         "git merge x -m 'Merge x (D-701)'")
        self.assertIsNotNone(text({"tool_name": "Bash", "tool_input": {"command": "cat > /d/briefs/x.md <<E\nD-701\nE"}}))
        self.assertIsNotNone(text({"tool_name": "Agent", "tool_input": {"prompt": "build D-701"}}))
        self.assertIsNotNone(text({"tool_name": "Write", "tool_input": {"file_path": "/d/briefs/x.md", "content": "D-701"}}))
        for name, inp in (("Bash", {"command": "git log --grep D-701"}), ("Bash", {"command": "git merge x"}),
                          ("Write", {"file_path": "/d/notes.md", "content": "D-701"}), ("Agent", {"prompt": "no id"}),
                          ("Bash", {"command": None}), ("Read", {"file_path": "D-701"})):
            with self.subTest(name, inp=inp):
                self.assertIsNone(text({"tool_name": name, "tool_input": inp}))
        self.assertIsNone(text({"tool_name": "Agent", "agent_id": "a1", "tool_input": {"prompt": "build D-701"}}))

    def test_the_note_is_context_and_decides_nothing(self):
        pay = {"tool_name": "Agent", "session_id": SID, "tool_input": {"prompt": "build D-701"}}
        with mock.patch.object(identity_hook, "_category_note", lambda sid, words: f"note {sid[:4]} {words}"):
            self.assertEqual(identity_hook.brief_output(pay), {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "additionalContext": "note abcd build D-701"}})
            out = identity_hook.bash_output({"tool_name": "Bash", "session_id": SID,
                                             "tool_input": {"command": "git merge x -m D-701"}})
            self.assertEqual(set(out["hookSpecificOutput"]), {"hookEventName", "additionalContext"})
        with mock.patch.object(identity_hook, "_category_note", lambda sid, words: None):
            self.assertIsNone(identity_hook.brief_output(pay))


if __name__ == "__main__":
    unittest.main()
