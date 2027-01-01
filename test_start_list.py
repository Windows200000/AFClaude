#!/usr/bin/env python3
"""Offline tests for start_list.py: what a cleared session gets of the owner's decisions at its start (D-702,
D-704, D-705), the hand-off's categories, and the reminder for a category that is not loaded."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402  (hermetic: a temp DB, config and data dir; before the AFClaude imports)
import decisions as dec  # noqa: E402
import start_list as sl  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
