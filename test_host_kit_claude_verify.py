#!/usr/bin/env python3
"""Offline tests for the host kit's `claude-verify` (phase 5d X6, kit version 14): a read-only check that the files a restore wrote are
there with their checksums, confined like `claude-restore` (same member allowlist, O_NOFOLLOW from the resolved base), and nothing
written or created by the call. Temporary directories only."""
import testenv  # noqa: F401  (first: hermetic env)

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from test_host_kit import HERE, TempDir, load_he, run_exec, write_json  # noqa: E402


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def snapshot(base):
    out = {}
    for dp, dns, fns in os.walk(base):
        for n in dns + fns:
            p = os.path.join(dp, n)
            st = os.lstat(p)
            out[os.path.relpath(p, base)] = (st.st_mode, st.st_size, st.st_mtime_ns)
    return out


class Verify(TempDir):
    def setUp(self):
        super().setUp()
        self.cdir = os.path.join(self.root, ".claude-afclaude")
        self.proj = os.path.join(self.root, "alpha")
        os.makedirs(os.path.join(self.proj, ".git"))
        write(os.path.join(self.cdir, "projects/-x/a.jsonl"), b'{"a":1}\n')
        write(os.path.join(self.cdir, "history.jsonl"), b"{}\n")
        write(os.path.join(self.proj, "BACKLOG.md"), b"# b\n")
        write_json(self.hj, self.config(config_dirs={"afc": self.cdir}))
        self.files = {"config/projects/-x/a.jsonl": sha(b'{"a":1}\n'), "config/history.jsonl": sha(b"{}\n"),
                      "root/alpha/BACKLOG.md": sha(b"# b\n")}

    def verify(self, files=None, cmd="claude-verify afc 0", raw=None):
        data = raw if raw is not None else json.dumps(self.files if files is None else files).encode()
        return run_exec(cmd, self.hj, stdin=data)

    def answer(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def assert_denied(self, r, text=""):
        self.assertEqual(r.returncode, 126, r.stderr)
        self.assertIn(text, r.stderr.decode())


class Findings(Verify):
    def test_every_file_present_with_its_checksum_is_ok(self):
        a = self.answer(self.verify())
        self.assertEqual((a["config"], a["root"], a["checked"], a["ok"]), ("afc", 0, 3, 3))
        self.assertEqual((a["missing"], a["mismatch"], a["bad"]), ([], [], []))

    def test_a_missing_file_is_named(self):
        os.unlink(os.path.join(self.cdir, "history.jsonl"))
        a = self.answer(self.verify())
        self.assertEqual((a["ok"], a["missing"], a["missing_count"]), (2, ["config/history.jsonl"], 1))

    def test_session_data_files_of_a_project_dir_are_verified(self):
        data = b"out"
        write(os.path.join(self.cdir, "projects/-x/sid/tool-results/t.txt"), data)
        write(os.path.join(self.cdir, "projects/-x/sid/subagents/agent-1.jsonl"), data)
        a = self.answer(self.verify(dict(self.files, **{"config/projects/-x/sid/tool-results/t.txt": sha(data),
                                                        "config/projects/-x/sid/subagents/agent-1.jsonl": sha(data)})))
        self.assertEqual((a["checked"], a["ok"]), (5, 5))

    def test_login_files_are_verified_when_the_restore_wrote_them(self):
        write(os.path.join(self.cdir, ".credentials.json"), b"{}")
        a = self.answer(self.verify(dict(self.files, **{"config/.credentials.json": sha(b"{}")})))
        self.assertEqual((a["checked"], a["ok"]), (4, 4))

    def test_a_missing_project_dir_is_a_missing_file(self):
        a = self.answer(self.verify(dict(self.files, **{"config/projects/-gone/x.jsonl": sha(b"1")})))
        self.assertEqual(a["missing"], ["config/projects/-gone/x.jsonl"])

    def test_a_wrong_checksum_is_named(self):
        write(os.path.join(self.cdir, "projects/-x/a.jsonl"), b"changed\n")
        a = self.answer(self.verify())
        self.assertEqual((a["ok"], a["mismatch"], a["mismatch_count"]), (2, ["config/projects/-x/a.jsonl"], 1))

    def test_a_link_is_bad_not_followed(self):
        outside = os.path.join(self.tmp, "outside")
        write(outside, b"{}\n")
        os.unlink(os.path.join(self.cdir, "history.jsonl"))
        os.symlink(outside, os.path.join(self.cdir, "history.jsonl"))
        a = self.answer(self.verify())
        self.assertEqual((a["ok"], a["bad_count"], a["bad"][0]["member"]), (2, 1, "config/history.jsonl"))

    def test_a_link_in_the_path_is_bad(self):
        outside = os.path.join(self.tmp, "outdir")
        write(os.path.join(outside, "a.jsonl"), b'{"a":1}\n')
        os.rename(os.path.join(self.cdir, "projects/-x"), os.path.join(self.tmp, "moved"))
        os.symlink(outside, os.path.join(self.cdir, "projects/-x"))
        a = self.answer(self.verify())
        self.assertEqual(a["bad_count"], 1)

    def test_a_fifo_is_bad_and_never_opened(self):
        os.unlink(os.path.join(self.cdir, "history.jsonl"))
        os.mkfifo(os.path.join(self.cdir, "history.jsonl"))
        a = self.answer(self.verify())
        self.assertEqual((a["bad_count"], a["bad"][0]["why"]), (1, "not a regular file"))

    def test_a_request_over_the_size_limit_is_denied_by_size(self):
        self.assert_denied(self.verify(raw=b" " * (64 * 1024 * 1024 + 1)), "bytes")

    def test_a_directory_in_place_of_a_file_is_bad(self):
        os.unlink(os.path.join(self.cdir, "history.jsonl"))
        os.mkdir(os.path.join(self.cdir, "history.jsonl"))
        a = self.answer(self.verify())
        self.assertEqual((a["bad_count"], a["bad"][0]["why"]), (1, "not a regular file"))

    def test_lists_are_capped_and_the_counts_are_whole(self):
        many = {f"config/projects/-x/f{i}.jsonl": sha(b"1") for i in range(60)}
        a = self.answer(self.verify(many))
        self.assertEqual((a["missing_count"], len(a["missing"])), (60, 50))

    def test_the_call_changes_nothing(self):
        before = (snapshot(self.cdir), snapshot(self.proj))
        os.unlink(os.path.join(self.cdir, "history.jsonl"))
        before = (snapshot(self.cdir), snapshot(self.proj))
        self.answer(self.verify(dict(self.files, **{"config/projects/-q/z.jsonl": sha(b"1")})))
        self.assertEqual((snapshot(self.cdir), snapshot(self.proj)), before)

    def test_no_content_leaves_the_host(self):
        r = self.verify()
        self.assertNotIn(b'{"a":1}', r.stdout)


class Refused(Verify):
    def test_a_config_dir_that_is_not_there_is_a_denial(self):
        import shutil
        shutil.rmtree(self.cdir)
        self.assert_denied(self.verify(), "does not exist")
        self.assertFalse(os.path.lexists(self.cdir))

    def test_the_default_config_dir_is_never_read(self):
        self.assert_denied(self.verify(cmd="claude-verify default 0"), "claude-verify: the default config dir is never")

    def test_an_unknown_config_id_is_a_denial(self):
        self.assert_denied(self.verify(cmd="claude-verify nope 0"))

    def test_a_root_index_out_of_range_is_a_denial(self):
        self.assert_denied(self.verify(cmd="claude-verify afc 7"), "root index")

    def test_the_restore_allowlist_applies(self):
        for name in ("config/settings.json", "config/CLAUDE.md", "config/hooks/x.sh", "config/agents/a.md", "root/CLAUDE.md",
                     "root/.claude/settings.json", "root/alpha/README.md", "config/../x", "/etc/passwd", "config/projects//x"):
            self.assert_denied(self.verify({name: sha(b"1")}), "claude-verify")

    def test_a_bad_request_is_a_denial(self):
        for raw in (b"not json", b"[]", b"{}", json.dumps({"config/history.jsonl": "xyz"}).encode(),
                    json.dumps({"config/history.jsonl": 5}).encode()):
            self.assert_denied(self.verify(raw=raw))

    def test_the_shape_is_checked(self):
        for cmd in ("claude-verify afc", "claude-verify afc 0 x", "claude-verify afc -1", "claude-verify AFC 0"):
            self.assertNotEqual(self.verify(cmd=cmd).returncode, 0)


SID = "abcdef01-0000-4000-8000-000000000002"


class NoTools(TempDir):
    """`ka_resume.sh --no-tools` (the resume turn of `afclaude validate --resume-turn` must run with no tool and no MCP server: the
    resumed task-manager's project settings allow tasks.py, deploy and the afclaude MCP tools): the kit takes the flag, the run script
    carries `--tools '' --strict-mcp-config`, and nothing else changes without it."""

    def setUp(self):
        super().setUp()
        self.d = os.path.realpath(tempfile.mkdtemp(prefix="ka-notools-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        shutil.copy(os.path.join(HERE, "ka_resume.sh"), self.d)
        os.makedirs(os.path.join(self.d, "bin"))
        tmux = os.path.join(self.d, "bin", "tmux")
        with open(tmux, "w") as fh:
            fh.write('#!/bin/sh\ncase "$1" in has-session) exit 1;; esac\nexit 0\n')
        os.chmod(tmux, 0o755)
        self.cwd = os.path.join(self.d, "root", "p")
        os.makedirs(self.cwd)
        with open(os.path.join(self.d, ".claude.json"), "w") as fh:
            json.dump({"projects": {}}, fh)

    def run_script(self, *extra):
        env = dict(os.environ, PATH=os.path.join(self.d, "bin") + ":" + os.environ["PATH"], HOME=self.d,
                   KA_TRUST_ROOT=os.path.join(self.d, "root"))
        r = subprocess.run(["bash", os.path.join(self.d, "ka_resume.sh"), "--session", SID, "--tmux", "afc-notools-test",
                            "--message", "go", "--cwd", self.cwd, "--model", "haiku", *extra], env=env, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.d, "run", "afc-notools-test.sh")) as fh:
            return [ln for ln in fh.read().splitlines() if "env -i" in ln][0]

    def test_no_tools_starts_claude_with_no_tool_and_no_mcp_server(self):
        line = self.run_script("--no-tools")
        self.assertIn("--tools ''", line)
        self.assertIn("--strict-mcp-config", line)
        self.assertIn("--resume " + SID, line)
        self.assertLess(line.index("--tools"), line.index("--permission-mode"))

    def test_without_it_nothing_changes(self):
        line = self.run_script()
        self.assertNotIn("--tools", line)
        self.assertNotIn("--strict-mcp-config", line)

    def test_the_kit_accepts_the_flag_and_passes_it_on(self):
        he = load_he(self.hj)
        args = he.check_ka_resume(["--session", SID, "--tmux", "afc-notools-test", "--message", "go", "--cwd", self.root,
                                   "--model", "haiku", "--no-tools"])
        self.assertIn("--no-tools", args)
        with self.assertRaises(SystemExit):
            he.check_ka_resume(["--session", SID, "--tmux", "afc-notools-test", "--message", "go",
                                "--model", "haiku", "--tools", "x"])


if __name__ == "__main__":
    unittest.main()
