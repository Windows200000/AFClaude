"""tools/throwaway_login.py: which of two folders ends up with a borrowed login (made-up ones only; the driver's use of it, with every way a
rehearsal can end, is in test_cutover_5e.RehearseTest)."""
import testenv  # noqa: F401  (first: the hermetic DB and data dirs)
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import throwaway_login as tl  # noqa: E402

FAR = 4_000_000_000_000


class ThrowawayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="throwaway-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src, self.dst = os.path.join(self.tmp, "src"), os.path.join(self.tmp, "dst")
        os.mkdir(self.src, 0o700)
        os.mkdir(self.dst, 0o700)
        self.said, self.busy, self.t = [], [], 0.0
        self.th = tl.Throwaway(os.path.join(self.tmp, "journal.json"), self.said.append, users=lambda p: list(self.busy), sleep=self.sleep,
                               clock=lambda: self.t)

    def sleep(self, sec):
        self.t += sec

    def login(self, folder, name, expires=FAR):
        with open(os.path.join(folder, ".credentials.json"), "w") as fh:
            json.dump({"claudeAiOauth": {"accessToken": name and "a" + name, "refreshToken": name and "r" + name, "expiresAt": expires if name else 0}}, fh)
        os.chmod(os.path.join(folder, ".credentials.json"), 0o600)

    def has(self, folder):
        try:
            with open(os.path.join(folder, ".credentials.json")) as fh:
                return json.load(fh)["claudeAiOauth"]["accessToken"][1:]
        except FileNotFoundError:
            return None

    def lent(self):
        self.th.note(tl.REHEARSAL, self.src, self.dst)

    def test_there_and_back(self):
        self.login(self.src, "x")
        self.assertEqual(self.th.problems(self.src, self.dst, [], []), [])
        self.th.lend(self.src, self.dst)
        self.assertEqual((self.has(self.src), self.has(self.dst)), (None, "x"))
        with self.assertRaises(tl.LoginError):
            self.th.lend(self.src, self.dst)
        self.assertTrue(self.th.give_back())
        self.assertEqual((self.has(self.src), self.has(self.dst)), ("x", None))
        self.assertFalse(self.th.give_back())
        self.assertNotIn("ax", "".join(self.said))

    def test_who_wins_after_an_interruption(self):
        dead = ""
        for what, here, there, left in (
                ("before the rename away", ("x", 5), None, "x"), ("after it", None, ("x", 5), "x"), ("both, the rehearsal's newer", ("old", 5), ("new", 6), "new"),
                ("both, the folder's newer", ("new", 6), ("old", 5), "new"), ("the same age: what is home stays", ("x", 5), ("y", 5), "x"),
                ("a dead one with the rehearsal", ("x", 5), (dead, 0), "x"), ("a dead one at home", (dead, 0), ("x", 5), "x")):
            with self.subTest(what):
                for folder, state in ((self.src, here), (self.dst, there)):
                    if state is not None:
                        self.login(folder, *state)
                    elif self.has(folder) is not None:
                        os.unlink(os.path.join(folder, ".credentials.json"))
                self.lent()
                self.assertTrue(self.th.give_back())
                self.assertEqual((self.has(self.src), self.has(self.dst)), (left, None))
                self.assertIsNone(self.th.lent())

    def test_an_error_between_the_journal_and_the_rename_is_settled(self):
        self.login(self.src, "x")
        with mock.patch.object(os, "rename", side_effect=OSError("no")), self.assertRaises(OSError):
            self.th.lend(self.src, self.dst)
        self.assertIsNotNone(self.th.lent())
        self.assertTrue(self.th.give_back())
        self.assertEqual(self.has(self.src), "x")

    def test_a_login_that_is_lost_is_said_once(self):
        for there in ("", None):
            with self.subTest(there):
                if there is not None:
                    self.login(self.dst, there)
                self.lent()
                with self.assertRaises(tl.LoginLost) as e:
                    self.th.give_back()
                self.assertIn("claude auth login", str(e.exception))
                self.assertFalse(self.th.give_back())
                self.assertIsNone(self.has(self.dst))

    def test_an_unreadable_file_or_journal_is_never_taken_for_no_login(self):
        self.login(self.src, "x")
        with open(os.path.join(self.dst, ".credentials.json"), "w") as fh:
            fh.write('{"claudeAiOauth": {"accessToken": "secr')
        self.lent()
        with self.assertRaises(tl.LoginError) as e:
            self.th.give_back()
        self.assertNotIn("secr", str(e.exception))
        self.assertIsNotNone(self.th.lent())
        with open(self.th.journal, "w") as fh:
            fh.write("{}")
        with self.assertRaises(tl.LoginError):
            self.th.lent()

    def test_a_rehearsal_folder_that_already_has_a_login_is_left_alone(self):
        self.login(self.src, "x")
        self.login(self.dst, "y")
        with self.assertRaises(tl.LoginError):
            self.th.lend(self.src, self.dst)
        self.assertEqual((self.has(self.src), self.has(self.dst)), ("x", "y"))
        self.assertIsNone(self.th.lent())

    def test_a_folder_somebody_started_to_use_since_the_preflight_is_left_alone(self):
        self.login(self.src, "x")
        self.busy = [77]
        with self.assertRaisesRegex(tl.LoginError, "77"):
            self.th.lend(self.src, self.dst)
        self.assertEqual((self.has(self.src), self.has(self.dst)), ("x", None))
        self.assertIsNone(self.th.lent())

    def test_it_waits_for_a_claude_that_still_uses_the_folder_and_says_so_when_it_stays(self):
        self.login(self.src, "x")
        self.th.lend(self.src, self.dst)
        self.busy = [77]
        with self.assertRaises(tl.LoginError) as e:
            self.th.give_back()
        self.assertIn("77", str(e.exception))
        self.assertGreaterEqual(self.t, tl.QUIET_WAIT)
        self.assertEqual(self.has(self.src), "x")                     # home all the same
        self.assertTrue(any("still uses" in p for p in self.th.problems(self.src, self.dst, [], [])))

    def test_another_file_system_is_refused(self):
        self.login(self.src, "x")
        with mock.patch.object(tl, "device", side_effect=lambda p: 1 if p == self.src else 2):
            self.assertIn("another file system", self.th.problems(self.src, self.dst, [], [])[0])

    def test_users_of_finds_a_process_by_its_config_folder(self):
        with mock.patch.object(os, "listdir", return_value=["self", "4", "5", str(os.getpid())]), \
                mock.patch("builtins.open", side_effect=[mock.mock_open(read_data=b"A=1\0CLAUDE_CONFIG_DIR=/x/y/\0")(), PermissionError()]):
            self.assertEqual(tl.users_of("/x/y"), [4])


if __name__ == "__main__":
    unittest.main()
