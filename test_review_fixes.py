#!/usr/bin/env python3
"""The list of review fixes (D-679): docs/review_fixes.toml is well formed and every place, test and commit in it
exists (so a rename has to update the list), and change_manifest shows a fix whose protected place a branch changes."""
import io
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testenv  # noqa: E402,F401  (hermetic; before the AFClaude imports)
import change_manifest as cm  # noqa: E402
import review_fixes as rf  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def read(path: str) -> "str | None":
    try:
        with open(os.path.join(HERE, path), encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


class TheList(unittest.TestCase):
    def test_every_place_and_test_exists(self):
        fixes = rf.parse(read(rf.PATH) or "")
        self.assertTrue(fixes)
        gone = [f"{f.id}: {m}" for f in fixes for m in rf.missing(f, read, cm._symbols)]
        self.assertEqual(gone, [])

    def test_a_bad_entry_is_refused(self):
        good = ('[[fix]]\nid="RF-001"\nreview="r"\ndate="2026-01-01"\nwrong="w"\nprotects="p"\ncommit="abc"\n'
                'places=[{file="a.py", symbol="f"}]\ntests=["t.py::T.test_a"]\ndecisions=["D-1"]\n')
        self.assertEqual(len(rf.parse(good)), 1)
        for bad in (good + good, good.replace("RF-001", "X"), good.replace('symbol="f"', 'symbol="f", line="x"'),
                    good.replace("t.py::", "t.py:"), good.replace('wrong="w"', 'wrong=""'), good.replace("commit=", "c=")):
            with self.assertRaises(rf.ReviewFixError):
                rf.parse(bad)


BASE = {
    "mod.py": "LIMIT = 3\n\n\ndef guard(a):\n    return a\n\n\ndef other():\n    return 1\n",
    "run.sh": "set -e\ncd -P -- \"$d\"\necho done\n",
    "test_mod.py": "class T:\n    def test_guard(self):\n        assert True\n",
    rf.PATH: textwrap.dedent('''
        [[fix]]
        id = "RF-001"
        review = "security"
        date = "2026-01-01"
        wrong = "w"
        protects = "the guard stays"
        places = [{file = "mod.py", symbol = "guard"}]
        tests = ["test_mod.py::T.test_guard"]
        commit = "abc"
        decisions = []

        [[fix]]
        id = "RF-002"
        review = "security"
        date = "2026-01-01"
        wrong = "w"
        protects = "the real path is used"
        places = [{file = "run.sh", line = "cd -P --"}]
        tests = []
        commit = "abc"
        decisions = []
        '''),
}


class Manifest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.git("init", "-q", "-b", "main")
        self.base = self.commit(BASE)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.dir, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for path, text in files.items():
            full = os.path.join(self.dir, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            if text is None:
                os.remove(full)
            else:
                with open(full, "w", encoding="utf-8") as fh:
                    fh.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def part(self, files):
        return cm.build(self.base, self.commit(files), cwd=self.dir, decisions=[]).fixes_touched

    def test_an_unrelated_change_shows_nothing(self):
        self.assertEqual(self.part({"mod.py": BASE["mod.py"].replace("return 1", "return 2"),
                                    "run.sh": BASE["run.sh"].replace("echo done", "echo over")}), "")

    def test_a_changed_symbol_and_line_are_listed(self):
        out = self.part({"mod.py": BASE["mod.py"].replace("return a", "return None"),
                         "run.sh": BASE["run.sh"].replace("cd -P --", "cd --")})
        self.assertIn("RF-001 protects: the guard stays", out)
        self.assertIn("place mod.py::guard", out)
        self.assertIn("RF-002", out)
        self.assertIn("WARNING: place run.sh: 'cd -P --' does not exist", out)

    def test_a_line_added_next_to_a_protected_line_is_listed(self):
        self.assertIn("RF-002", self.part({"run.sh": BASE["run.sh"].replace("set -e\n", "set -e\nexit 0\n")}))

    def test_a_removed_test_and_a_dropped_entry_warn(self):
        out = self.part({"test_mod.py": "class T:\n    pass\n",
                         rf.PATH: BASE[rf.PATH].split("[[fix]]\nid = \"RF-002\"")[0]})
        self.assertIn("proving test changed or removed", out)
        self.assertIn("WARNING: test test_mod.py::T.test_guard does not exist", out)
        self.assertIn("RF-002 was removed", out)

    def test_a_removed_file_warns(self):
        out = self.part({"mod.py": None})
        self.assertIn("WARNING: place mod.py::guard does not exist", out)

    def test_lookup_by_file(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cm.main(["--fixes", "ka_resume.sh"]), 0)
        self.assertIn("ka_resume.sh", out.getvalue())


if __name__ == "__main__":
    unittest.main()
