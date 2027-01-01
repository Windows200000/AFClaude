#!/usr/bin/env python3
"""Offline tests for the host kit's second data folder and the installer's options for a same-host move (phase 5e E3, kit
version 13): host.json `data_dirs` (every entry refused as a root, config dir, launch cwd or doc dir exactly as `data` is),
`--edit-config` and the installer's --add-root / --add-data / --add-config-dir / --drop-data with the bridge key copied per
data folder, and ka_resume.sh's required --cwd and KA_TRUST_ROOT, its refusal of any data folder, its failed trust mark and
its pre-allowed `keepalive.py --rules-for`. Temporary directories only."""
import testenv  # noqa: F401  (first: hermetic env)

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import test_host_kit as thk
from test_host_kit import HERE, SID, TempDir, load_he, run_exec, write_json  # noqa: E402

KA_RESUME = os.path.join(HERE, "ka_resume.sh")
with open(thk.HOST_EXEC) as _fh:
    KIT = re.search(r'^HOST_KIT_VERSION = "(\d+)"', _fh.read(), re.M).group(1)      # the kit version under test, whatever it is
NEXT_KIT = str(int(KIT) + 1)


class SecondDataFolder(TempDir):
    """A root that holds both data folders: what a use-time check must refuse in either."""

    def setUp(self):
        super().setUp()
        self.data2 = os.path.join(self.tmp, "data2")
        os.mkdir(self.data2)
        self.write(roots=[self.tmp])

    def write(self, **kw):
        kw.setdefault("data_dirs", [self.data2])
        kw.setdefault("roots", [self.tmp])
        write_json(self.hj, self.config(**kw))

    def refused(self, why, **kw):
        self.write(**kw)
        r = run_exec("kit-version", self.hj)
        self.assertEqual(r.returncode, 126, (why, r.stderr))
        self.assertIn(b"host config", r.stderr, why)
        return r.stderr.decode()

    def test_a_config_with_data_dirs_is_read_and_answered(self):
        r = run_exec("host-config get", self.hj)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual((got["data"], got["data_dirs"]), (self.data, [self.data2]))

    def test_no_data_dirs_is_the_old_shape_and_is_not_written_back(self):
        self.write(data_dirs=[])
        got = json.loads(run_exec("host-config get", self.hj).stdout)
        self.assertNotIn("data_dirs", got)

    def test_bad_shapes_are_refused(self):
        for why, v in (("a string", self.data2), ("relative", ["data2"]), ("the same as data", [self.data]),
                       ("twice", [self.data2, self.data2]), ("not normalized", [self.data2 + "/../data2"]),
                       ("a number", [3]), ("nine", [os.path.join(self.tmp, f"d{i}") for i in range(9)])):
            self.refused(why, data_dirs=v)

    def test_everything_the_kit_trusts_is_refused_inside_the_second_data_folder_too(self):
        inside = os.path.join(self.data2, "x")
        os.mkdir(inside)
        self.assertIn("data directory", self.refused("a root", roots=[self.tmp, inside]))
        self.assertIn("config dir afc", self.refused("a config dir", config_dirs={"afc": inside}))
        self.assertIn("repo", self.refused("the repo", repo=inside))
        self.assertIn("claude", self.refused("the claude binary", claude=os.path.join(inside, "claude")))
        os.symlink(self.data2, os.path.join(self.root, "link"))           # a root that reaches the folder through a link
        self.assertIn("data directory", self.refused("a linked root", roots=[os.path.join(self.root, "link", "")[:-1]]))
        hooks = os.path.join(self.tmp, ".claude", "hooks")                 # a data folder where the kit reads hooks from
        os.makedirs(hooks)
        self.assertIn(".claude", self.refused("below a root's .claude", data_dirs=[hooks]))

    def test_a_launch_dir_and_a_doc_dir_inside_either_data_folder_are_refused(self):
        for d in (self.data, self.data2):
            sub = os.path.join(d, "proj")
            os.makedirs(sub, exist_ok=True)
            r = run_exec(f"ka_resume.sh --session {SID} --tmux afc-abc --message hi --model haiku --cwd {sub}", self.hj)
            self.assertEqual(r.returncode, 126, (d, r.stderr))
            self.assertIn(b"outside the allowed roots", r.stderr)
            with open(os.path.join(sub, "PROGRESS.md"), "w") as fh:
                fh.write("x")
            r = run_exec(f"doc-files read {sub} PROGRESS.md", self.hj)
            self.assertEqual(r.returncode, 126, (d, r.stdout, r.stderr))
        r = run_exec(f"doc-files read {self.root} PROGRESS.md", self.hj)          # outside both: not refused
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_no_session_starts_in_or_below_a_config_dir(self):
        """Kit 14 review F1: the container fills a config dir (claude-restore), and ka_resume.sh trusts the folder it starts in."""
        cdir = os.path.join(self.root, ".claude-afclaude")
        other = os.path.join(self.root, "other-config")
        home = os.path.join(self.tmp, "home")
        below = [os.path.join(cdir, "tasks", SID), os.path.join(cdir, "projects", "-x", "s", "tool-results"), os.path.join(other, "tasks")]
        for d in below:
            os.makedirs(d)
        os.symlink(cdir, os.path.join(self.root, "link"))
        self.write(config_dirs={"afc": cdir, "b": other}, roots=[self.root, home])
        default = os.path.join(home, ".claude")
        os.makedirs(os.path.join(default, "tasks"), exist_ok=True)
        for cwd in (cdir, other, *below, os.path.join(self.root, "link", "tasks"), default, os.path.join(default, "tasks")):
            r = run_exec(f"ka_resume.sh --session {SID} --tmux afc-abc --message hi --model haiku --cwd {cwd}", self.hj, home=home)
            self.assertEqual(r.returncode, 126, (cwd, r.stderr))
            self.assertIn(b"in a Claude config dir", r.stderr, cwd)
        he = load_he(self.hj)
        self.assertFalse(he.in_config_dir(cdir + "-not"))
        self.assertFalse(he.in_config_dir(self.root))

    def test_in_data_covers_every_folder_and_nothing_else(self):
        he = load_he(self.hj)
        self.assertTrue(he.in_data(os.path.realpath(self.data2)))
        self.assertTrue(he.in_data(os.path.join(os.path.realpath(self.data2), "a", "b")))
        self.assertTrue(he.in_data(os.path.realpath(self.data)))
        self.assertFalse(he.in_data(os.path.realpath(self.root)))
        self.assertFalse(he.in_data(os.path.realpath(self.data2) + "-not"))
        self.assertEqual(he.data_folders(he.cfg()), [self.data, self.data2])


class WorkingRootAgainstHostJson(unittest.TestCase):
    """The container's own check of a working root against the installed host.json sees every data folder."""

    CONF = {"data": "/v/old/data", "data_dirs": ["/v/new-data"], "repo": "/v/old/repo", "roots": ["/v/old", "/v/new-root"]}

    def test_a_root_holding_or_inside_a_second_data_folder_is_refused(self):
        import workroot
        workroot.check_ancestors("/v/new-root", self.CONF)                       # listed already: fine
        workroot.check_ancestors("/w/fresh", self.CONF)
        for root in ("/v", "/v/new-data/work", "/v/new-data"):
            with self.assertRaises(ValueError, msg=root):
                workroot.check_ancestors(root, {**self.CONF, "roots": ["/v/old"]})
        old_shape = {k: v for k, v in self.CONF.items() if k != "data_dirs"}
        workroot.check_ancestors("/v/new-data/work", old_shape)                  # (without data_dirs nothing names it)

    def test_the_checkout_may_lie_inside_the_root_and_nothing_else_may(self):
        """D-396: the data folder and the working folder are siblings, AFClaude's own checkout is a project in the working folder."""
        import workroot
        real = {"data": "/v/AFClaude-data", "repo": "/v/AFClaude-work/AFClaude", "roots": ["/v/AFClaude-work"]}
        workroot.check_ancestors("/v/AFClaude-work", real)
        workroot.check_ancestors("/v/AFClaude-work", {**real, "roots": ["/v/old", "/v/AFClaude-work"], "data_dirs": ["/v/old-data"]})
        workroot.check_ancestors("/v/AFClaude-wor", {**real, "roots": []})                  # a name's prefix is not a parent folder
        for root, conf, why in (
                ("/v/AFClaude-work/AFClaude", {**real, "roots": []}, "inside, AFClaude's checkout"),
                ("/v/AFClaude-work/AFClaude/work", {**real, "roots": []}, "inside, AFClaude's checkout"),
                ("/v", {**real, "roots": []}, "must not be, or hold, '/v/AFClaude-data'"),
                ("/v/AFClaude-work", {**real, "data": "/v/AFClaude-work/AFClaude/data"}, "must not be, or hold"),
                ("/v/AFClaude-work", {**real, "data_dirs": ["/v/AFClaude-work/data"]}, "must not be, or hold"),
                ("/v/AFClaude-work", {**real, "roots": ["/v/AFClaude-work", "/v/AFClaude-work/other"]}, "must not be, or hold"),
                ("/v/AFClaude-work", {**real, "roots": ["/v/AFClaude-work", "/v"]}, "must not be inside '/v'"),
                ("/v/AFClaude-data/work", real, "must not be inside '/v/AFClaude-data'")):
            with self.subTest(root=root, conf=conf), self.assertRaises(ValueError) as cm:
                workroot.check_ancestors(root, conf)
            self.assertIn(why, str(cm.exception))


class Repos(TempDir):
    """host.json `repos` (D-406): the kit works on the checkout the container names with `--repo`, only if host.json lists it."""

    def setUp(self):
        super().setUp()
        self.old = os.path.join(self.tmp, "old-repo")
        self.new = os.path.join(self.tmp, "new-repo")
        os.mkdir(self.old)
        os.mkdir(self.new)
        self.write()

    def write(self, **kw):
        kw.setdefault("repo", self.old)
        kw.setdefault("repos", [self.new])
        kw.setdefault("roots", [self.tmp])
        write_json(self.hj, self.config(**kw))

    def test_the_config_is_read_answered_and_written_back_only_when_there(self):
        got = json.loads(run_exec("host-config get", self.hj).stdout)
        self.assertEqual((got["repo"], got["repos"]), (self.old, [self.new]))
        self.write(repos=[])
        self.assertNotIn("repos", json.loads(run_exec("host-config get", self.hj).stdout))

    def test_bad_shapes_and_a_checkout_in_a_data_folder_are_refused(self):
        for why, v in (("a string", self.new), ("relative", ["new"]), ("the same as repo", [self.old]),
                       ("twice", [self.new, self.new]), ("nine", [os.path.join(self.tmp, f"r{i}") for i in range(9)]),
                       ("in the data folder", [os.path.join(self.data, "clone")])):
            self.write(repos=v)
            r = run_exec("kit-version", self.hj)
            self.assertEqual(r.returncode, 126, (why, r.stderr))

    def test_append_note_and_doc_files_follow_the_named_checkout_and_only_a_listed_one(self):
        for repo, other in ((self.new, self.old), (self.old, self.new)):
            r = run_exec(f"--repo {repo} append-note PROGRESS.md", self.hj, stdin=b"hello\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(os.path.join(repo, "PROGRESS.md")) as fh:
                self.assertEqual(fh.read(), "hello\n")
            self.assertFalse(os.path.exists(os.path.join(other, "PROGRESS.md")))
            os.unlink(os.path.join(repo, "PROGRESS.md"))
        r = run_exec(f"append-note PROGRESS.md", self.hj, stdin=b"default\n")       # none named: `repo`
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.old, "PROGRESS.md")))
        self.assertFalse(os.path.exists(os.path.join(self.new, "PROGRESS.md")))
        for bad in (os.path.join(self.tmp, "elsewhere"), self.data, self.new + "/", self.new + "/../new-repo", "relative"):
            r = run_exec(f"--repo {bad} append-note PROGRESS.md", self.hj, stdin=b"x")
            self.assertEqual(r.returncode, 126, bad)
            self.assertIn(b"not one of host.json", r.stderr)
        for cmd in ("--repo", f"--repo {self.new}"):
            self.assertEqual(run_exec(cmd, self.hj).returncode, 126, cmd)
        with open(os.path.join(self.new, "GOALS.md"), "w") as fh:
            fh.write("g")
        os.mkdir(os.path.join(self.tmp, "x"))
        r = run_exec(f"--repo {self.new} doc-files read {self.new} GOALS.md", self.hj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("GOALS.md", r.stdout.decode())

    def test_a_checkout_that_is_not_a_root_is_read_only_through_doc_files_when_named(self):
        """The repo is allowed as a doc dir because it is the named one; an unnamed second checkout outside the roots is not."""
        self.write(roots=[self.root])
        with open(os.path.join(self.new, "GOALS.md"), "w") as fh:
            fh.write("g")
        r = run_exec(f"doc-files read {self.new} GOALS.md", self.hj)
        self.assertEqual(r.returncode, 126)
        r = run_exec(f"--repo {self.new} doc-files read {self.new} GOALS.md", self.hj)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_kit_passes_the_named_checkout_to_ka_resume(self):
        kit = os.path.join(self.tmp, "kit")
        os.mkdir(kit)
        shutil.copy(thk.HOST_EXEC, os.path.join(kit, "host_exec.py"))
        out = os.path.join(self.tmp, "env.txt")
        write_json(os.path.join(kit, "ka_resume.sh"), f'#!/bin/sh\nprintf "%s" "$KA_REPO" > {out}\n', 0o755)
        env = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
        env.update(AFCLAUDE_HOST_JSON=self.hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull)
        for named, want in ((f"--repo {self.new} ", self.new), ("", self.old)):
            r = subprocess.run([sys.executable, os.path.join(kit, "host_exec.py"), "--run",
                                f"{named}ka_resume.sh --session {SID} --tmux afc-t --message hi --model haiku --cwd {self.tmp}"],
                               env=env, capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out) as fh:
                self.assertEqual(fh.read(), want)

    def test_the_image_names_its_checkout_for_the_commands_that_use_one(self):
        import host
        from unittest import mock
        env = {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": self.new}
        with mock.patch.dict(os.environ, env):
            for remote, prefixed in ((["append-note", "PROGRESS.md"], True), (["doc-files", "read", "/x", "GOALS.md"], True),
                                     (["df"], True), (["ka_resume.sh", "--session", SID], True), (["kit-version"], False),
                                     (["host-config", "get"], False), (["tmux-has", "afc-a"], False), (["clock"], False)):
                want = ["--repo", self.new, *remote] if prefixed else remote
                self.assertEqual(host.repo_prefixed(remote), want, remote)
            seen = []

            def fake(argv, **kw):
                seen.append(argv)
                return subprocess.CompletedProcess(argv, 0, json.dumps({"kit_version": host.HOST_KIT_VERSION, "commands": []}), "")
            with mock.patch.object(host.subprocess, "run", fake):
                host.run_on_host(["append-note", "PROGRESS.md"], input="x")
            self.assertIn("--repo " + self.new + " append-note PROGRESS.md", " ".join(seen[-1]))

    def test_check_host_accepts_the_container_checkout_when_it_is_listed_anywhere(self):
        import host
        from unittest import mock
        info = {"kit_version": host.HOST_KIT_VERSION, "commands": [], "files": host.kit_source_hashes()}
        for conf, ok in (({"repo": "/srv/old", "repos": ["/srv/new"]}, True), ({"repo": "/srv/new"}, True),
                         ({"repo": "/srv/old"}, False), ({"repo": "/srv/old", "repos": ["/srv/else"]}, False),
                         ({"repos": ["/srv/new"]}, True)):
            with mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": "/srv/new"}), \
                    mock.patch.object(host, "check_kit", return_value=info), mock.patch.object(host, "host_config", return_value=conf):
                if ok:
                    self.assertEqual(host.check_host(), info, conf)
                else:
                    with self.assertRaises(host.HostKitError, msg=conf):
                        host.check_host()


class EditRepos(TempDir):
    def setUp(self):
        super().setUp()
        self.root2 = os.path.join(self.tmp, "newroot")           # does not exist yet: the clone goes there later
        self.new = os.path.join(self.root2, "AFClaude")

    def edit(self, *args):
        return subprocess.run([sys.executable, thk.HOST_EXEC, "--edit-config", self.hj, *args], capture_output=True, text=True,
                              timeout=60)

    def conf(self):
        with open(self.hj) as fh:
            return json.load(fh)

    def test_add_accepts_a_checkout_that_does_not_exist_yet_and_keeps_the_old_one(self):
        before = self.conf()
        for dry in (["--dry-run"], []):
            r = self.edit(*dry, "--add-repo", self.new)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.new))                  # nothing is made
        after = self.conf()
        self.assertEqual((after["repo"], after["repos"]), (before["repo"], [self.new]))
        r = self.edit("--add-repo", self.new)                      # again: nothing changes
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(self.conf(), after)

    def test_bad_checkouts_change_nothing(self):
        with open(self.hj) as fh:
            before = fh.read()
        for why, a in {"in a data folder": ("--add-repo", self.data + "/clone"), "relative": ("--add-repo", "rel"),
                       "in a dot dir of the home": ("--add-repo", os.path.expanduser("~/.afc/clone")),
                       "no folder above": ("--add-repo", "/nonexistent-top/x/clone"),
                       "not listed": ("--drop-repo", self.new), "the only one": ("--drop-repo", thk.HERE),
                       "added and dropped": ("--add-repo", self.new, "--drop-repo", self.new)}.items():
            r = self.edit("--add-root", self.root, *a)
            self.assertNotEqual(r.returncode, 0, why)
            with open(self.hj) as fh:
                self.assertEqual(fh.read(), before, why)

    def test_drop_promotes_the_first_extra_checkout(self):
        self.assertEqual(self.edit("--add-repo", self.new).returncode, 0)
        r = self.edit("--drop-repo", thk.HERE)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.conf()
        self.assertEqual(got["repo"], self.new)
        self.assertNotIn("repos", got)


class EditConfig(TempDir):
    """`host_exec.py --edit-config`: all or nothing, the other keys as they are."""

    def setUp(self):
        super().setUp()
        self.root2 = os.path.join(self.tmp, "root2")
        self.data2 = os.path.join(self.tmp, "data2")
        os.mkdir(self.root2)
        os.mkdir(self.data2)
        write_json(self.hj, self.config(config_dirs={"afclaude": os.path.join(self.root, ".claude-afclaude")},
                                        claude_config_mode="shared", claude_config_shared_until="as it stands"))

    def edit(self, *args):
        return subprocess.run([sys.executable, thk.HOST_EXEC, "--edit-config", self.hj, *args], capture_output=True, text=True,
                              timeout=60)

    def conf(self):
        with open(self.hj) as fh:
            return json.load(fh)

    def test_adds_keep_every_other_key(self):
        before = self.conf()
        r = self.edit("--add-root", self.root2, "--add-data", self.data2, "--add-config-dir",
                      f"afc={os.path.join(self.root2, '.claude-afclaude')}")
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.conf()
        self.assertEqual(after["roots"], [self.root, self.root2])
        self.assertEqual((after["data"], after["data_dirs"]), (self.data, [self.data2]))
        self.assertEqual(after["config_dirs"], {"afc": os.path.join(self.root2, ".claude-afclaude"),
                                                "afclaude": os.path.join(self.root, ".claude-afclaude")})
        for k in ("format", "repo", "claude", "claude_config_mode", "claude_config_shared_until"):
            self.assertEqual(after[k], before[k], k)
        self.assertEqual(stat.S_IMODE(os.stat(self.hj).st_mode), 0o600)
        self.assertIn(f"root {self.root2} added", r.stdout)

    def test_the_same_arguments_again_change_nothing(self):
        args = ("--add-root", self.root2, "--add-data", self.data2, "--add-config-dir", f"afc={self.root2}/.claude-a")
        self.assertEqual(self.edit(*args).returncode, 0)
        with open(self.hj) as fh:
            first = fh.read()
        r = self.edit(*args)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        with open(self.hj) as fh:
            self.assertEqual(fh.read(), first)

    def test_a_bad_entry_changes_nothing_not_even_the_good_ones(self):
        with open(self.hj) as fh:
            before = fh.read()
        inside = os.path.join(self.data2, "root3")
        os.mkdir(inside)
        cases = {
            "a root inside the new data folder": ("--add-data", self.data2, "--add-root", inside),
            "a missing root": ("--add-root", os.path.join(self.tmp, "nope", "deeper")),
            "a relative root": ("--add-root", "relative"),
            "the default id": ("--add-config-dir", f"default={self.root}/.c"),
            "a config dir not directly in a root": ("--add-config-dir", f"afc={self.tmp}/elsewhere/.c"),
            "a config dir inside a data folder": ("--add-root", self.root2, "--add-data", self.root2 + "/d",
                                                  "--add-config-dir", f"afc={self.root2}/d"),
            "an id for another dir": ("--add-config-dir", f"afclaude={self.root}/.other"),
            "no =": ("--add-config-dir", "afc"),
            "a folder that is not listed": ("--drop-data", self.data2),
            "the only data folder": ("--drop-data", self.data),
            "added and dropped": ("--add-data", self.data2, "--drop-data", self.data2),
            "an unknown option": ("--bogus", "x"),
        }
        for why, a in cases.items():
            r = self.edit("--add-root", self.root2, *a)                 # a good first entry rides along
            self.assertNotEqual(r.returncode, 0, why)
            with open(self.hj) as fh:
                self.assertEqual(fh.read(), before, why)
        os.chmod(self.hj, 0o644)                                       # not a 0600 file of this user
        self.assertNotEqual(self.edit("--add-root", self.root2).returncode, 0)
        os.chmod(self.hj, 0o600)

    def test_dry_run_writes_nothing_and_accepts_a_folder_that_does_not_exist_yet(self):
        with open(self.hj) as fh:
            before = fh.read()
        new = os.path.join(self.tmp, "newdata")
        r = self.edit("--dry-run", "--add-data", new)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(new))
        with open(self.hj) as fh:
            self.assertEqual(fh.read(), before)
        self.assertNotEqual(self.edit("--add-data", new).returncode, 0)        # for real it must exist: the install makes it first
        self.assertEqual(self.edit("--dry-run", "--add-data", os.path.join(new, "a", "b")).returncode, 0)   # (the install makes them)

    def test_drop_promotes_the_first_extra_folder_and_keeps_at_least_one(self):
        self.assertEqual(self.edit("--add-data", self.data2).returncode, 0)
        r = self.edit("--drop-data", self.data)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.conf()
        self.assertEqual(got["data"], self.data2)
        self.assertNotIn("data_dirs", got)
        self.assertTrue(os.path.isdir(self.data))                              # nothing on disk is touched
        self.assertNotEqual(self.edit("--drop-data", self.data2).returncode, 0)
        data3 = os.path.join(self.tmp, "data3")
        os.mkdir(data3)
        self.assertEqual(self.edit("--add-data", data3, "--add-data", self.data).returncode, 0)
        self.assertEqual(self.edit("--drop-data", data3).returncode, 0)
        self.assertEqual((self.conf()["data"], self.conf()["data_dirs"]), (self.data2, [self.data]))

    def test_check_config_takes_any_listed_data_folder(self):
        self.assertEqual(self.edit("--add-data", self.data2).returncode, 0)
        for d, rc in ((self.data, 0), (self.data2, 0), (self.root, 1)):
            r = subprocess.run([sys.executable, thk.HOST_EXEC, "--check-config", self.hj, "--data", d], capture_output=True)
            self.assertEqual(r.returncode, rc, (d, r.stderr))

    def test_not_over_ssh(self):
        env = dict(os.environ, SSH_ORIGINAL_COMMAND="x", AFCLAUDE_HOST_EXEC_LOG=os.devnull)
        r = subprocess.run([sys.executable, thk.HOST_EXEC, "--edit-config", self.hj, "--add-root", self.root2], env=env,
                           capture_output=True)
        self.assertEqual(r.returncode, 126)
        self.assertNotIn(self.root2, json.dumps(self.conf()))


class Install(thk.InstallScript):
    """docker/install_host_bridge.sh with the move options, run for real with a temporary HOME."""

    def setUp(self):
        super().setUp()
        self.root2 = os.path.join(self.tmp, "newroot")           # not made: the install makes it
        self.data2 = os.path.join(self.tmp, "newdata")
        self.cdir2 = os.path.join(self.root2, ".claude-afclaude")
        self.move = ["--add-root", self.root2, "--add-data", self.data2, "--add-config-dir", f"afc={self.cdir2}"]

    def conf_text(self):
        with open(os.path.join(self.share, "host.json")) as fh:
            return fh.read()

    def key2(self):
        return os.path.join(self.data2, "bridge", "host_bridge_ed25519")

    def assert_nothing_changed(self, ak_before, why):
        self.assertEqual(self.lines(), ak_before, why)
        self.assertFalse(os.path.exists(os.path.join(self.share, "host-kit", "current")), why)

    def test_a_new_install_with_the_move_options_writes_everything_and_copies_the_key_per_data_folder(self):
        r = self.run_install(*self.move)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        conf = self.host_json()
        self.assertEqual(conf["roots"], [self.root, self.root2])
        self.assertEqual((conf["data"], conf["data_dirs"]), (self.data, [self.data2]))
        self.assertEqual(conf["config_dirs"], {"afc": self.cdir2})
        for key in (self.bridge_key(), self.key2()):
            self.assertEqual(stat.S_IMODE(os.stat(key).st_mode), 0o600, key)
            self.assertEqual(self.derived(key), self.derived(self.host_key()), key)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(key)).st_mode), 0o700, key)
        self.assertTrue(os.path.isdir(self.root2))
        self.assertIn("are in (the other keys unchanged)", r.stdout)
        self.assertEqual(os.listdir(self.data2), ["bridge"])                     # the cut-over's check allows only this in it
        self.assertEqual([n for n in os.listdir(os.path.dirname(os.path.join(self.share, "host.json"))) if ".new." in n], [])

    def test_a_kept_host_json_gets_the_options_in_one_step_and_a_rerun_changes_nothing(self):
        self.assertEqual(self.run_install("--claude-config-dir", os.path.join(self.root, ".claude-afclaude"),
                                          "--claude-config-mode", "shared").returncode, 0)
        before = self.host_json()
        r = self.run_install(*self.move, args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        after = self.host_json()
        self.assertEqual(after["roots"], [self.root, self.root2])
        self.assertEqual(after["data_dirs"], [self.data2])
        self.assertEqual(after["config_dirs"], {"afclaude": before["config_dirs"]["afclaude"], "afc": self.cdir2})
        for k in ("format", "repo", "claude", "data", "claude_config_mode", "claude_config_shared_until"):
            self.assertEqual(after[k], before[k], k)
        text = self.conf_text()
        r = self.run_install(*self.move, args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.conf_text(), text)
        self.assertEqual(self.derived(self.key2()), self.derived(self.host_key()))

    def test_a_bad_entry_stops_the_install_before_anything_changes(self):
        self.assertEqual(self.run_install().returncode, 0)
        text, ak = self.conf_text(), self.lines()
        os.unlink(os.path.join(self.share, "host-kit", "current"))      # (so a changed link would show)
        os.unlink(self.bridge_key())
        self.patch_kit(f'HOST_KIT_VERSION = "{KIT}"', f'HOST_KIT_VERSION = "{NEXT_KIT}"')        # a new kit version: its stage must be cleaned
        for why, a in {"a root inside the new data folder": ["--add-data", self.data2, "--add-root", self.data2 + "/r"],
                       "a config dir not in a root": ["--add-config-dir", f"afc={self.tmp}/elsewhere/.c"],
                       "an id with no dir": ["--add-config-dir", "afc"],
                       "a relative data folder": ["--add-data", "newdata"],
                       "a folder that is not listed": ["--drop-data", self.data2],
                       "the folder this run installs for": ["--drop-data", self.data]}.items():
            r = self.run_install(*a, args=["--data", self.data])
            self.assertNotEqual(r.returncode, 0, why)
            self.assertEqual(self.conf_text(), text, why)
            self.assertEqual(self.lines(), ak, why)
            self.assertFalse(os.path.lexists(os.path.join(self.share, "host-kit", "current")), why)
            self.assertFalse(os.path.exists(self.bridge_key()), why)             # no key was published
            self.assertFalse(os.path.exists(self.data2), why)                    # no folder was made
            self.assertFalse(os.path.exists(self.root2), why)
            self.assertEqual([n for n in os.listdir(os.path.join(self.share, "host-kit")) if n != KIT], [], why)

    def test_a_bad_entry_on_a_new_install_writes_no_host_json(self):
        r = self.run_install("--add-data", self.data2, "--add-root", self.data2 + "/r")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.share))
        self.assertFalse(os.path.exists(self.data2))
        self.assertEqual(self.lines(), [self.OTHER, self.OLD])

    def test_a_failure_after_the_edit_is_undone_like_any_other_late_failure(self):
        self.assertEqual(self.run_install().returncode, 0)
        before, link = self.lines(), os.readlink(os.path.join(self.share, "host-kit", "current"))
        self.patch_kit(f'HOST_KIT_VERSION = "{KIT}"', 'HOST_KIT_VERSION = "99"')
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real = shutil.which("python3")
        write_json(os.path.join(stub, "python3"),            # the real edit (after the link switch) fails; the dry run does not
                   f'#!/bin/sh\ncase "$*" in *--dry-run*) ;; *--edit-config*) exit 1;; esac\nexec {real} "$@"\n', 0o755)
        r = self.run_install(*self.move, args=["--data", self.data], path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("could not apply", r.stderr)
        self.assertIn("back as they were", r.stderr)
        self.assertEqual(self.lines(), before)
        self.assertEqual(os.readlink(os.path.join(self.share, "host-kit", "current")), link)
        self.assertNotIn("data_dirs", self.host_json())

    def test_a_failure_after_host_json_was_changed_puts_the_file_back(self):
        """The kit that is current again refuses a host.json with keys it does not know: the bridge would be down."""
        self.assertEqual(self.run_install().returncode, 0)
        before = self.conf_text()
        self.patch_kit(f'HOST_KIT_VERSION = "{KIT}"', 'HOST_KIT_VERSION = "99"')
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real = shutil.which("python3")
        write_json(os.path.join(stub, "python3"),            # the edit itself works, then reports a failure
                   f'#!/bin/sh\ncase "$*" in *--dry-run*) ;; *--edit-config*) {real} "$@"; exit 1;; esac\nexec {real} "$@"\n', 0o755)
        r = self.run_install(*self.move, args=["--data", self.data], path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("host.json", r.stderr)
        self.assertEqual(self.conf_text(), before)

    def test_the_printed_way_back_restores_the_kit_and_its_host_json(self):
        self.patch_kit(f'HOST_KIT_VERSION = "{KIT}"', 'HOST_KIT_VERSION = "8"')
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("the way back", r.stdout)                 # nothing to go back to
        before, lines = self.conf_text(), self.lines()
        self.patch_kit('HOST_KIT_VERSION = "8"', f'HOST_KIT_VERSION = "{KIT}"')
        r = self.run_install(*self.move, args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotEqual(self.conf_text(), before)
        cmd = r.stdout.split("the way back to kit 8", 1)[1].splitlines()[1]
        subprocess.run(["bash", "-c", cmd], check=True, timeout=60)
        self.assertEqual((self.conf_text(), self.lines()), (before, lines))
        self.assertEqual(os.readlink(os.path.join(self.share, "host-kit", "current")), "8")
        stop = r.stdout.split("the way back to kit 8", 1)[1].splitlines()[3].strip()      # RF-173; run, it ends only guards of this share
        self.assertEqual(stop, f"python3 {os.path.join(self.share, 'host-kit', KIT, 'guard_start.py')} stop")
        self.assertTrue(os.path.exists(stop.split()[1]))

    def test_the_backup_from_before_the_kit_change_outlives_the_re_runs_and_its_line_is_printed_again(self):
        self.patch_kit(f'HOST_KIT_VERSION = "{KIT}"', 'HOST_KIT_VERSION = "8"')
        self.assertEqual(self.run_install().returncode, 0)
        before = self.conf_text()
        self.patch_kit('HOST_KIT_VERSION = "8"', f'HOST_KIT_VERSION = "{KIT}"')
        r = self.run_install(*self.move, args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cmd = r.stdout.split("the way back to kit 8", 1)[1].splitlines()[1]
        self.assertRegex(cmd, r"host\.json\.bak-afclaude-\d{8}-\d{6}-\d+-kit8 ")
        hj = os.path.join(self.share, "host.json")
        for top in (hj, self.ak):
            for i in range(12):                                    # twelve later runs, and an older kit change
                thk.write_json(f"{top}.bak-afclaude-299901{i + 1:02d}-000000-7", "{}")
            thk.write_json(f"{top}.bak-afclaude-20200101-000000-7-kit7", "{}")
        r = self.run_install(args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.split("the way back to kit 8", 1)[1].splitlines()[1], cmd)
        for top in (hj, self.ak):
            ours = [f for f in os.listdir(os.path.dirname(top)) if f.startswith(os.path.basename(top) + ".bak-afclaude-")]
            self.assertEqual((len(ours), [f[-5:] for f in ours if "-kit" in f]), (11, ["-kit8"]))
        subprocess.run(["bash", "-c", cmd], check=True, timeout=60)
        self.assertEqual(self.conf_text(), before)

    def test_the_narrowing_drops_the_old_folder_and_leaves_its_key_and_files(self):
        self.assertEqual(self.run_install(*self.move).returncode, 0)
        marker = os.path.join(self.data, "keep-me")
        with open(marker, "w") as fh:
            fh.write("x")
        r = self.run_install("--drop-data", self.data, args=["--data", self.data2])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        conf = self.host_json()
        self.assertEqual(conf["data"], self.data2)
        self.assertNotIn("data_dirs", conf)
        self.assertTrue(os.path.exists(marker))
        self.assertTrue(os.path.exists(self.bridge_key()))
        self.assertEqual(self.derived(self.key2()), self.derived(self.host_key()))

    def test_add_repo_lists_the_new_clone_before_it_exists_and_the_narrowing_drops_the_old_one(self):
        clone = os.path.join(self.root2, "AFClaude")
        r = self.run_install(*self.move, "--add-repo", clone)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        conf = self.host_json()
        self.assertEqual((conf["repo"], conf["repos"]), (os.path.join(self.src), [clone]))
        self.assertFalse(os.path.exists(clone))                                  # the install makes no checkout
        text = self.conf_text()
        r = self.run_install(*self.move, "--add-repo", clone, args=["--data", self.data])
        self.assertEqual((r.returncode, self.conf_text()), (0, text), r.stderr)
        r = self.run_install("--drop-repo", self.src, args=["--data", self.data])    # the script's own checkout may not go
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("checkout that stays", r.stderr)
        self.assertEqual(self.conf_text(), text)
        r = self.run_install("--drop-repo", self.src, args=["--data", self.data], src=self.clone_src(clone))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.host_json()["repo"], clone)
        self.assertNotIn("repos", self.host_json())

    def clone_src(self, clone):
        """A second copy of the kit sources standing where the new clone will be: the narrowing runs from there."""
        shutil.copytree(self.src, clone, ignore=shutil.ignore_patterns("__pycache__"))
        return clone

    def test_the_kits_own_self_test_reads_host_json_with_two_data_folders(self):
        r = self.run_install(*self.move)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = subprocess.run([os.path.join(self.share, "host-kit", "current", "host_exec.py")],
                             env={"SSH_ORIGINAL_COMMAND": "host-config get", "HOME": self.home, "PATH": os.environ["PATH"]},
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["data_dirs"], [self.data2])

    def test_the_options_must_be_absolute_and_well_formed(self):
        for a in (["--add-root", "rel"], ["--add-data", "rel"], ["--drop-data", "rel"], ["--add-config-dir", "afc"],
                  ["--add-config-dir", "afc=rel"], ["--add-root"]):
            r = self.run_install(*a)
            self.assertNotEqual(r.returncode, 0, a)
            self.assertFalse(os.path.exists(os.path.join(self.share, "host.json")), a)


for _name in list(vars(thk.InstallScript)):          # only this file's tests, not the base class's again
    if _name.startswith("test_"):
        setattr(Install, _name, None)


class ReuseInstall(thk.InstallScript):
    """A re-run without --from, --bin, --data and --claude takes them from the install that is there (one line for the owner to
    paste); what can't be read, or is there twice, stops it before anything changes."""

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "own bin")            # not the default folder, found through PATH
        self.first = ["--root", self.root, "--data", self.data, "--claude", self.claude, "--from", "10.20.0.0/16", "--bin", self.bin]

    def install_first(self):
        r = self.run_install(args=self.first)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("reused", r.stdout)

    def state(self):
        out = {}
        for top in (self.home, self.data, self.bin):
            for d, _, files in os.walk(top):
                for f in [*files, "."]:
                    p = os.path.join(d, f)
                    st = os.lstat(p)
                    if os.path.islink(p):
                        out[p] = os.readlink(p)
                    elif f == ".":
                        out[p] = st.st_mtime_ns
                    else:
                        with open(p, "rb") as fh:
                            out[p] = (fh.read(), st.st_mtime_ns)
        return out

    def assert_refused(self, option, *extra, args=(), path=None):
        before = self.state()
        r = self.run_install(*extra, args=list(args), path=path or self.bin)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(option, r.stderr)
        self.assertIn("nothing was changed", r.stderr)
        self.assertEqual(self.state(), before)
        return r

    def write_lines(self, *lines):
        with open(self.ak, "w") as fh:
            fh.write("\n".join(lines) + "\n")

    def test_the_left_out_options_come_from_the_install_and_are_printed(self):
        self.install_first()
        lines, conf = self.lines(), self.host_json()
        self.patch_kit(f'HOST_KIT_VERSION = "{KIT}"', f'HOST_KIT_VERSION = "{NEXT_KIT}"')
        r = self.run_install("--add-repo", os.path.join(self.tmp, "clone"), args=[], path=self.bin)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.lines(), lines)                       # the same line and every other one, in place
        self.assertEqual(self.host_json(), {**conf, "repos": [os.path.join(self.tmp, "clone")]})
        for opt in ("--from 10.20.0.0/16 ", f"--bin {self.bin} ", f"--data {self.data} ", f"--claude {self.claude} "):
            self.assertIn("reused from the existing install: " + opt, r.stdout)
        self.assertFalse(os.path.lexists(os.path.join(self.home, ".local", "bin", "afclaude")))      # no second link in the default folder
        self.assertFalse(os.path.exists(os.path.join(self.src, "data")))                             # nor the default data folder

    def test_an_explicit_option_wins(self):
        self.install_first()
        other = os.path.join(self.tmp, "bin2")
        r = self.run_install("--from", "10.9.0.0/16", "--bin", other, args=[], path=self.bin)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('from="10.9.0.0/16",', self.lines()[-1])
        self.assertEqual(len(self.lines()), 3)
        self.assertTrue(os.path.islink(os.path.join(other, "afclaude")))
        self.assertNotIn("reused from the existing install: --from", r.stdout)
        self.assertNotIn("reused from the existing install: --bin", r.stdout)
        r = self.run_install(args=["--bin", self.bin], env_extra={"AFCLAUDE_BRIDGE_FROM": "10.8.0.0/16"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('from="10.8.0.0/16",', self.lines()[-1])
        self.assertIn("--from 10.8.0.0/16 (AFCLAUDE_BRIDGE_FROM)", r.stdout)

    def test_a_doubled_broken_or_missing_line_stops_it_and_names_from(self):
        self.install_first()
        other, old, own = self.lines()
        for why, lines in {"two lines": [own, own.replace("10.20.", "10.21.")],
                           "a second install's line": [own, own.replace(self.share, "/elsewhere/afclaude")],
                           "the key in a line of another kind": [own, own.split(",restrict ")[1].replace("afclaude-host-bridge-kit", "me")],
                           "no from=": [own.replace('from="10.20.0.0/16",', "")],
                           "a wildcard": [own.replace("10.20.0.0/16", "10.*")],
                           "one more option": [own.replace(",restrict ", ",restrict,pty ")],
                           "switched off": ["#" + own],
                           "gone": []}.items():
            with self.subTest(why):
                self.write_lines(other, old, *lines)
                self.assert_refused("give --from")
        self.write_lines(other, old, own.replace('from="10.20.0.0/16",', ""))
        r = self.run_install("--from", "10.20.0.0/16", args=[], path=self.bin)            # the option it named is enough
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.lines(), [other, old, own])

    def test_a_host_json_alone_is_an_install_too(self):
        """The line and the `current` link lost: the bridge must not come back with the default network."""
        self.install_first()
        other, old, _ = self.lines()
        self.write_lines(other, old)
        os.unlink(os.path.join(self.share, "host-kit", "current"))
        self.assert_refused("give --from")
        r = self.run_install("--from", "10.20.0.0/16", args=[], path=self.bin)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('from="10.20.0.0/16",', self.lines()[-1])
        self.assertEqual(self.host_json()["data"], self.data)

    def test_an_unreadable_authorized_keys_stops_it(self):
        self.install_first()
        os.unlink(self.ak)
        os.mkdir(self.ak)
        self.assert_refused("can't be read")

    def test_no_link_or_two_links_stop_it_and_name_bin(self):
        self.install_first()
        r = self.run_install(args=[])                                  # the folder is not on PATH
        self.assertEqual(r.returncode, 1)
        self.assertIn("give --bin", r.stderr)
        two = os.path.join(self.tmp, "bin2")
        os.mkdir(two)
        os.symlink(os.readlink(os.path.join(self.bin, "afclaude")), os.path.join(two, "afclaude"))
        self.assert_refused("give --bin", path=self.bin + ":" + two)
        os.unlink(os.path.join(two, "afclaude"))
        os.rmdir(two)
        os.symlink(self.bin, two)                                      # the same folder under two names is one
        r = self.run_install(args=[], path=self.bin + ":" + two)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_missing_or_broken_host_json_names_data_and_claude(self):
        self.install_first()
        path = os.path.join(self.share, "host.json")
        with open(path, "w") as fh:
            fh.write("{")
        r = self.assert_refused("give --data")
        self.assertIn("give --claude", r.stderr)
        os.unlink(path)
        self.assert_refused("give --data", "--root", self.root)
        r = self.run_install(args=["--root", self.root, "--data", self.data, "--claude", self.claude], path=self.bin)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('from="10.20.0.0/16",', self.lines()[-1])

    def test_a_root_or_claude_the_kept_host_json_does_not_have_is_not_ignored(self):
        self.install_first()
        self.assert_refused("--add-root", "--root", self.tmp + "/other")
        other = os.path.join(self.home, "claude2")
        write_json(other, "#!/bin/sh\n", 0o755)
        self.assert_refused("--claude " + other, "--claude", other)

    def test_a_first_install_uses_the_defaults(self):
        os.makedirs(os.path.join(self.home, ".local", "bin"))
        os.symlink(self.claude, os.path.join(self.home, ".local", "bin", "claude"))
        r = self.run_install(args=["--root", self.root])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("reused", r.stdout)
        self.assertIn('from="172.28.0.0/24",', self.lines()[-1])
        self.assertEqual(self.lines()[:2], [self.OTHER, self.OLD])
        self.assertEqual(self.host_json()["data"], os.path.join(self.src, "data"))
        self.assertTrue(os.path.islink(os.path.join(self.home, ".local", "bin", "afclaude")))


for _name in list(vars(thk.InstallScript)):
    if _name.startswith("test_"):
        setattr(ReuseInstall, _name, None)


class KaResume(unittest.TestCase):
    """ka_resume.sh run directly, as the kit runs it (HOME, tmux and the kit's environment are the test's)."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="ka-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.root = os.path.join(self.tmp, "root")
        self.data2 = os.path.join(self.tmp, "data2")
        self.run_dir = os.path.join(self.tmp, "run")
        self.bin = os.path.join(self.tmp, "bin")
        for d in (self.home, self.root, self.data2, self.bin):
            os.mkdir(d)
        tmux = os.path.join(self.bin, "tmux")        # no session yet; a new one "starts"
        write_json(tmux, '#!/bin/sh\ncase "$1" in has-session) exit 1;; new-session) exit 0;; esac\nexit 0\n', 0o755)
        self.json = os.path.join(self.home, ".claude.json")
        write_json(self.json, {})

    def run_ka(self, *args, env=None, drop=(), cwd=None):
        base = {"PATH": self.bin + ":" + os.environ["PATH"], "HOME": self.home, "USER": "tester",
                "AFCLAUDE_KIT_RUN": self.run_dir, "KA_TRUST_ROOT": self.root}
        base.update(env or {})
        for k in drop:
            base.pop(k, None)
        a = list(args) or ["--cwd", self.root]
        return subprocess.run(["bash", KA_RESUME, "--session", SID, "--tmux", "afc-t", "--message", "hi",
                               "--model", "haiku", *a], env=base, cwd=cwd,
                              capture_output=True, text=True, timeout=60)

    def script(self):
        with open(os.path.join(self.run_dir, "afc-t.sh")) as fh:
            return fh.read()

    def test_cwd_and_the_trust_root_are_required(self):
        r = self.run_ka("--name", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("need --cwd", r.stderr)
        r = self.run_ka(drop=("KA_TRUST_ROOT",))
        self.assertEqual(r.returncode, 2)
        self.assertIn("KA_TRUST_ROOT", r.stderr)
        self.assertFalse(os.path.exists(self.run_dir))
        r = self.run_ka()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("started afc-t", r.stdout)

    def test_no_module_from_the_current_folder_runs(self):
        ran = os.path.join(self.tmp, "ran")
        with open(os.path.join(self.root, "json.py"), "w") as fh:
            fh.write(f"open({ran!r}, 'w').write('x')\nraise SystemExit(0)\n")
        r = self.run_ka(cwd=self.root)
        self.assertFalse(os.path.exists(ran))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_no_baked_in_folder_is_left(self):
        with open(KA_RESUME) as fh:
            text = fh.read()
        self.assertNotIn("/mnt/", text)

    def test_a_cwd_or_config_dir_in_any_data_folder_is_refused(self):
        sub = os.path.join(self.data2, "proj")
        os.mkdir(sub)
        for flag, path in (("--cwd", sub), ("--cwd", self.data2)):
            r = self.run_ka(flag, path, env={"KA_DATA_DIRS": f"{os.path.join(self.tmp, 'other')}\n{self.data2}"})
            self.assertEqual(r.returncode, 2, (flag, path, r.stderr))
            self.assertIn("inside the container-writable data dir", r.stderr)
        r = self.run_ka("--cwd", self.root, "--config-dir", sub, env={"KA_DATA_DIRS": self.data2})
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("inside the container-writable data dir", r.stderr)
        r = self.run_ka("--cwd", self.root, env={"KA_DATA_DIRS": self.data2})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_trust_mark_that_cannot_be_written_stops_the_launch_in_the_default_dir_too(self):
        os.unlink(self.json)                                   # no ~/.claude.json: the account is not set up
        r = self.run_ka()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("not started", r.stderr)
        self.assertFalse(os.path.exists(self.run_dir))
        write_json(self.json, {})
        r = self.run_ka("--cwd", self.tmp)                    # outside the trust root
        self.assertEqual(r.returncode, 1)
        self.assertIn("not started", r.stderr)
        write_json(self.json, "{not json")
        r = self.run_ka()
        self.assertEqual(r.returncode, 1)
        self.assertFalse(os.path.exists(self.run_dir))
        write_json(self.json, {})
        self.assertEqual(self.run_ka().returncode, 0)
        with open(self.json) as fh:
            self.assertTrue(json.load(fh)["projects"][self.root]["hasTrustDialogAccepted"])

    def test_the_standing_rules_command_is_pre_allowed_for_the_kits_repo_only(self):
        repo = os.path.join(self.tmp, "afclaude-checkout")
        r = self.run_ka(env={"KA_REPO": repo})
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.script()
        text = text.replace("\\", "")
        self.assertIn(f"Bash(python3 {repo}/keepalive.py --rules-for:*)", text)
        self.assertIn("claude agents:*", text)
        self.assertEqual(text.count("--rules-for"), 1)
        self.assertIn(f"python3 {repo}/permission_prompt.py", text)      # the refusing hook (D-424) is the repo's too

    def test_without_KA_REPO_it_is_the_scripts_own_dir_and_a_path_the_rule_syntax_cannot_hold_is_refused(self):
        self.assertEqual(self.run_ka().returncode, 0)
        self.assertIn(f"Bash(python3 {os.path.dirname(KA_RESUME)}/keepalive.py --rules-for:*)", self.script().replace("\\", ""))
        for bad in ("relative", "/a,b", "/a(b", "/a)b"):
            r = self.run_ka(env={"KA_REPO": bad})
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn("KA_REPO", r.stderr)

    def test_the_kit_passes_both_through_to_the_script(self):
        """host_exec.py's environment for a launch: the trust root, every data folder and the repo (stubbed script)."""
        tmp = self.tmp
        kit = os.path.join(tmp, "kit")
        os.mkdir(kit)
        shutil.copy(thk.HOST_EXEC, os.path.join(kit, "host_exec.py"))
        out = os.path.join(tmp, "env.txt")
        write_json(os.path.join(kit, "ka_resume.sh"), f'#!/bin/sh\nprintf "%s\\n--\\n%s\\n--\\n%s\\n" "$KA_TRUST_ROOT" "$KA_DATA_DIRS" '
                                                       f'"$KA_REPO" > {out}\n', 0o755)
        data = os.path.join(tmp, "data")
        os.mkdir(data)
        hj = os.path.join(tmp, "host.json")
        write_json(hj, thk.good_config(self.root, data, data_dirs=[self.data2], roots=[self.root]))
        env = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
        env.update(AFCLAUDE_HOST_JSON=hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull)
        r = subprocess.run([sys.executable, os.path.join(kit, "host_exec.py"), "--run",
                            f"ka_resume.sh --session {SID} --tmux afc-t --message hi --model haiku --cwd {self.root}"],
                           env=env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out) as fh:
            trust, dirs, repo = (p.strip() for p in fh.read().split("--\n"))
        self.assertEqual((trust, dirs.split("\n"), repo), (self.root, [data, self.data2], thk.HERE))

    def test_a_launch_in_any_allowed_root_is_trusted_and_never_meets_the_prompt(self):
        """The real kit with the real script: the trust root is the allowed root the launch dir is in, so a folder in the second root
        is marked trusted before claude starts; one outside every root is denied, nothing marked or started."""
        kit = os.path.join(self.tmp, "share", "host-kit", "1")
        os.makedirs(kit)
        for f in (thk.HOST_EXEC, KA_RESUME):
            shutil.copy(f, kit)
        second, outside, data = (os.path.join(self.tmp, n) for n in ("second", "outside", "data"))
        for d in (os.path.join(second, "p"), outside, data, os.path.join(self.home, ".local", "bin")):
            os.makedirs(d)
        started = os.path.join(self.tmp, "started")
        write_json(os.path.join(self.home, ".local", "bin", "tmux"),          # first on the kit's own PATH
                   f'#!/bin/sh\ncase "$1" in has-session) exit 1;; new-session) echo x >> {started};; esac\nexit 0\n', 0o755)
        hj = os.path.join(self.tmp, "host.json")
        write_json(hj, thk.good_config(self.root, data, roots=[self.root, second]))
        env = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
        env.update(AFCLAUDE_HOST_JSON=hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull, HOME=self.home)
        for cwd, rc in ((os.path.join(second, "p"), 0), (outside, 126)):
            r = subprocess.run([sys.executable, os.path.join(kit, "host_exec.py"), "--run",
                                f"ka_resume.sh --session {SID} --tmux afc-t --message hi --model haiku --cwd {cwd}"],
                               env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, rc, r.stderr)
        with open(self.json) as fh:
            self.assertEqual(json.load(fh)["projects"], {os.path.join(second, "p"): {"hasTrustDialogAccepted": True}})
        with open(started) as fh:
            self.assertEqual(fh.read(), "x\n")


if __name__ == "__main__":
    unittest.main()
