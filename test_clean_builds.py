#!/usr/bin/env python3
"""Offline tests for tools/clean_builds.py (D-450): throwaway git repositories in a temp folder."""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import tools.clean_builds as cb

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(repo, *args):
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null",
                    *args], check=True, capture_output=True, env=ENV)


def write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class CleanBuilds(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.main_co = self.repo("AFClaude", "url:one")
        self.wt = self.worktree(self.main_co, "AFClaude-wt-a")

    def repo(self, name, url):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        git(path, "init", "-q")
        git(path, "remote", "add", "origin", url)
        write(os.path.join(path, ".gitignore"), "".join(f"dashboard/web/{n}/\n" for n in cb.NAMES))
        write(os.path.join(path, "dashboard", "web", "src.ts"))
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "init")
        return path

    def worktree(self, repo, name, builds=cb.NAMES):
        path = os.path.join(self.tmp, name)
        git(repo, "worktree", "add", "-q", "--detach", path)
        for n in builds:
            write(os.path.join(path, "dashboard", "web", n, "sub", "f"))
        return path

    def built(self, wt):
        web = os.path.join(wt, "dashboard", "web")
        return sorted(n for n in cb.NAMES if os.path.exists(os.path.join(web, n)))

    def run_tool(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = cb.main(list(argv), here=self.main_co)
        return rc, out.getvalue()

    def test_dry_run_changes_nothing(self):
        rc, out = self.run_tool()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.built(self.wt), sorted(cb.NAMES))
        self.assertIn("AFClaude-wt-a/dashboard/web/dist: would delete", out)
        self.assertIn("total to delete:", out)

    def test_apply_keep_and_named(self):
        other = self.worktree(self.main_co, "AFClaude-wt-b")
        rc, out = self.run_tool("--apply", "--keep", ".node", "AFClaude-wt-b")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.built(self.wt), [".node"])
        self.assertEqual(self.built(other), sorted(cb.NAMES))
        rc, out = self.run_tool("--apply", other)
        self.assertEqual((rc, self.built(other)), (0, []), out)
        self.assertEqual(self.built(self.wt), [".node"])
        self.assertTrue(os.path.isfile(os.path.join(other, "dashboard", "web", "src.ts")))

    def test_main_checkout_and_foreign_names_are_never_touched(self):
        for n in cb.NAMES:
            write(os.path.join(self.main_co, "dashboard", "web", n, "f"))
        other = self.worktree(self.main_co, "someone-elses")
        write(os.path.join(self.wt, ".venv", "lib", "dist", "f"))
        rc, out = self.run_tool("--apply")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.built(self.main_co), sorted(cb.NAMES))
        self.assertEqual(self.built(other), sorted(cb.NAMES))
        self.assertTrue(os.path.isfile(os.path.join(self.wt, ".venv", "lib", "dist", "f")))
        for name in ("AFClaude", "someone-elses", self.main_co):
            rc, out = self.run_tool("--apply", name)
            self.assertEqual(rc, 1)
            self.assertIn("not one of", out)

    def test_tracked_file_and_not_ignored_stay(self):
        write(os.path.join(self.wt, "dashboard", "web", "dist", "keep.txt"))
        git(self.wt, "add", "-f", "dashboard/web/dist/keep.txt")
        write(os.path.join(self.wt, ".gitignore"), "dashboard/web/dist/\ndashboard/web/.node/\n"
                                                   "dashboard/web/node_modules/\n")
        rc, out = self.run_tool("--apply")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.built(self.wt), ["dist", "dist-preview"])
        self.assertIn("dist: kept: holds tracked files", out)
        self.assertIn("dist-preview: kept: not git-ignored", out)

    def test_symlinked_folder_and_parent(self):
        outside = os.path.join(self.tmp, "outside")
        write(os.path.join(outside, "f"))
        web = os.path.join(self.wt, "dashboard", "web")
        shutil.rmtree(os.path.join(web, "dist"))
        os.symlink(outside, os.path.join(web, "dist"))
        os.symlink(outside, os.path.join(web, "node_modules", "inner"))
        rc, out = self.run_tool("--apply")
        self.assertEqual(rc, 0, out)
        self.assertIn("kept: symlink: dashboard/web/dist", out)
        self.assertTrue(os.path.isfile(os.path.join(outside, "f")))
        moved = os.path.join(self.tmp, "moved")
        other = self.worktree(self.main_co, "AFClaude-wt-b")
        os.rename(os.path.join(other, "dashboard"), moved)
        os.symlink(moved, os.path.join(other, "dashboard"))
        rc, out = self.run_tool("--apply", "AFClaude-wt-b")
        self.assertIn("kept: symlink: dashboard", out)
        self.assertTrue(os.path.isfile(os.path.join(moved, "web", "dist", "sub", "f")))
        with self.assertRaises(OSError):            # a swap after the checks
            cb.delete(other, os.path.join("dashboard", "web", "dist"))
        self.assertTrue(os.path.isfile(os.path.join(moved, "web", "dist", "sub", "f")))

    def test_other_file_system(self):
        real = cb.device
        with mock.patch.object(cb, "device", lambda p: real(p) + (os.path.basename(p) == "dist")):
            rc, out = self.run_tool("--apply")
        self.assertIn("dist: kept: another file system", out)
        self.assertEqual(self.built(self.wt), ["dist"])
        mounted = os.path.join(self.wt, "dashboard", "web", "dist", "sub")
        with mock.patch.object(cb, "mount_points", lambda proc: ["/", mounted]):
            rc, out = self.run_tool("--apply")
        self.assertIn("a mount point inside", out)
        self.assertEqual(self.built(self.wt), ["dist"])

    @contextlib.contextmanager
    def process(self, cwd, *args):
        """A child that waits on its stdin: it ends by itself when that closes, no signal."""
        p = subprocess.Popen([sys.executable, "-c", "import sys; print(1, flush=True); sys.stdin.read()", *args],
                             cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            p.stdout.readline()
            yield
        finally:
            p.communicate(timeout=30)

    def test_running_process_refuses_the_worktree(self):
        cases = (os.path.join(self.wt, "dashboard"), ()), \
                (self.tmp, (os.path.join(self.wt, "test_x.py"),)), \
                (self.tmp, (os.path.join("AFClaude-wt-a", "test_x.py"),))
        for cwd, args in cases:
            with self.subTest(args=args), self.process(cwd, *args):
                rc, out = self.run_tool("--apply", "AFClaude-wt-a")
                self.assertEqual(rc, 1, out)
                self.assertIn("refused: in use by pid", out)
                self.assertEqual(self.built(self.wt), sorted(cb.NAMES))
        self.assertEqual(self.run_tool("--apply", "AFClaude-wt-a")[0], 0)

    def test_checkout_option(self):
        old = self.repo("old", "url:one")
        old_wt = self.worktree(old, "AFClaude-wt-old")
        for n in cb.NAMES:
            write(os.path.join(old, "dashboard", "web", n, "f"))
        rc, out = self.run_tool("--apply", "--checkout", old)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.built(old_wt), [])
        self.assertEqual(self.built(old), sorted(cb.NAMES))
        self.assertEqual(self.built(self.wt), sorted(cb.NAMES))

    def test_checkout_with_foreign_origin(self):
        foreign = self.repo("foreign", "url:two")
        foreign_wt = self.worktree(foreign, "AFClaude-wt-f")
        for path in (foreign, self.tmp):
            rc, out = self.run_tool("--apply", "--checkout", path)
            self.assertEqual(rc, 1, out)
        self.assertEqual(self.built(foreign_wt), sorted(cb.NAMES))

    def test_replaced_folder_is_refused(self):
        shutil.rmtree(self.wt)
        write(os.path.join(self.wt, "dashboard", "web", "dist", "f"))
        rc, out = self.run_tool("--apply")
        self.assertIn("refused: not a linked worktree", out)
        self.assertEqual(self.built(self.wt), ["dist"])

    def test_failed_deletion_stops_the_run(self):
        with mock.patch.object(cb, "delete", side_effect=OSError("boom")) as delete:
            rc, out = self.run_tool("--apply")
        self.assertEqual((rc, delete.call_count), (1, 1))
        self.assertIn("stopped: deleting", out)


if __name__ == "__main__":
    unittest.main()
