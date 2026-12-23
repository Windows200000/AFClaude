#!/usr/bin/env python3
"""Offline tests for the host kit's `claude-restore` (phase 5d X5, kit version 12): the mapped members of a restored Claude part
written under the new config dir and into the projects' clones, never overwriting, never through a link, never into a root's
`.claude/` or its CLAUDE.md, and nothing left behind by a failed call. Temporary directories only."""
import testenv  # noqa: F401  (first: hermetic env)

import hashlib
import io
import json
import os
import stat
import tarfile
import unittest

import host
from test_host_kit import SID, TempDir, load_he, run_exec, write_json  # noqa: E402


def tar_of(members, sha_override=None, drop_sha=()):
    """members: [(name, bytes, mtime)] -> an uncompressed pax tar as bytes, each file with its AFCLAUDE.sha256 header."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for name, data, mtime in members:
            ti = tarfile.TarInfo(name)
            ti.size, ti.mtime, ti.mode = len(data), mtime, 0o600
            if name not in drop_sha:
                ti.pax_headers = {"AFCLAUDE.sha256": (sha_override or {}).get(name, hashlib.sha256(data).hexdigest())}
            tar.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def read(path, mode="r"):
    with open(path, mode) as fh:
        return fh.read()


def write(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def tree(base):
    out = {}
    for dp, dns, fns in os.walk(base):
        for n in dns + fns:
            out[os.path.relpath(os.path.join(dp, n), base)] = os.path.join(dp, n)
    return out


class Restore(TempDir):
    def setUp(self):
        super().setUp()
        self.cdir = os.path.join(self.root, ".claude-afclaude")
        self.proj = os.path.join(self.root, "alpha")
        os.makedirs(os.path.join(self.proj, ".git"))              # a clone's top level
        write_json(self.hj, self.config(config_dirs={"afc": self.cdir}))

    def run_cmd(self, members, cmd="claude-restore afc 0", **kw):
        data = members if isinstance(members, bytes) else tar_of(members, **kw)
        return run_exec(cmd, self.hj, stdin=data)

    def assert_denied(self, r, text=""):
        self.assertEqual(r.returncode, 126, r.stderr)
        self.assertIn(text, r.stderr.decode())

    def assert_untouched(self):
        self.assertFalse(os.path.lexists(self.cdir))
        self.assertEqual(sorted(tree(self.proj)), [".git"])


class Writes(Restore):
    def test_a_restore_writes_config_and_a_projects_local_files(self):
        r = self.run_cmd([("config/projects/-x/a.jsonl", b'{"a":1}\n', 1700000000), ("config/.claude.json", json.dumps({"projects": {self.proj: {"hasTrustDialogAccepted": True}}, "mcpServers": {}}).encode(), 1700000001),
                          ("root/alpha/BACKLOG.md", b"# b\n", 1700000002), ("root/alpha/backlog/n/x.md", b"x", 1700000003)])
        self.assertEqual(r.returncode, 0, r.stderr)
        ans = json.loads(r.stdout)
        self.assertEqual((ans["config"], ans["root"]), ("afc", 0))
        self.assertEqual(ans["files"]["config/projects/-x/a.jsonl"], hashlib.sha256(b'{"a":1}\n').hexdigest())
        f = os.path.join(self.cdir, "projects/-x/a.jsonl")
        self.assertEqual(read(f, "rb"), b'{"a":1}\n')
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        self.assertEqual(int(os.stat(f).st_mtime), 1700000000)
        self.assertEqual(stat.S_IMODE(os.stat(self.cdir).st_mode), 0o700)
        b = os.path.join(self.proj, "backlog/n/x.md")
        self.assertEqual((read(b), stat.S_IMODE(os.stat(b).st_mode)), ("x", 0o644))
        self.assertEqual(read(os.path.join(self.proj, "BACKLOG.md")), "# b\n")

    def test_an_empty_existing_config_dir_is_filled(self):
        os.mkdir(self.cdir, 0o700)
        r = self.run_cmd([("config/history.jsonl", b"{}\n", 1)])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.cdir, "history.jsonl")))

    def test_a_project_two_levels_down_is_found(self):
        os.makedirs(os.path.join(self.root, "work", "beta", ".git"))
        r = self.run_cmd([("config/history.jsonl", b"{}\n", 1), ("root/work/beta/BACKLOG.md", b"b", 1)])
        self.assertEqual(r.returncode, 0, r.stderr)


class Refused(Restore):
    def test_a_config_dir_with_files_is_never_written_into(self):
        os.mkdir(self.cdir)
        write(os.path.join(self.cdir, "old"), "keep")
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1)]), "holds files")
        self.assertEqual(os.listdir(self.cdir), ["old"])

    def test_an_existing_file_in_a_clone_stops_the_restore_and_removes_what_it_made(self):
        write(os.path.join(self.proj, "BACKLOG.md"), "mine")
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1), ("root/alpha/backlog/x.md", b"1", 1),
                                         ("root/alpha/BACKLOG.md", b"2", 1)]), "File exists")
        self.assertEqual(read(os.path.join(self.proj, "BACKLOG.md")), "mine")
        self.assertEqual(sorted(os.listdir(self.proj)), [".git", "BACKLOG.md"])
        self.assertFalse(os.path.lexists(self.cdir))

    def test_member_names_that_escape_or_hit_forbidden_places(self):
        for name in ("config/../escape", "config/projects/../../b", "config//a", "config/./a", "/etc/x", "config", "other/a",
                     "root/CLAUDE.md", "root/.claude/settings.json", "root/.claude/hooks/g.sh", "root/alpha/.git/config",
                     "root/alpha/src/x.py", "root/alpha/.claude/settings.json", "config/projects/-a\x01b.jsonl"):
            r = self.run_cmd([(name, b"1", 1)])
            self.assertEqual(r.returncode, 126, name)
            self.assert_untouched()

    def test_a_missing_clone_stops_with_its_path(self):
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1), ("root/nope/BACKLOG.md", b"1", 1)]), "nope does not exist")
        self.assert_untouched()

    def test_a_link_in_the_way_is_not_followed(self):
        outside = os.path.join(self.tmp, "outside")
        os.mkdir(outside)
        os.symlink(outside, os.path.join(self.proj, "backlog"))
        self.assert_denied(self.run_cmd([("config/history.jsonl", b"{}\n", 1), ("root/alpha/backlog/x.md", b"1", 1)]))
        self.assertEqual(os.listdir(outside), [])
        os.unlink(os.path.join(self.proj, "backlog"))
        os.symlink(outside, os.path.join(self.root, "beta"))
        self.assert_denied(self.run_cmd([("config/history.jsonl", b"{}\n", 1), ("root/beta/BACKLOG.md", b"1", 1)]))
        self.assertEqual(os.listdir(outside), [])

    def test_a_damaged_member_removes_everything_the_call_made(self):
        good = hashlib.sha256(b"1").hexdigest()
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1), ("root/alpha/BACKLOG.md", b"1", 1), ("config/projects/-p/b.jsonl", b"2", 1)],
                                        sha_override={"config/projects/-p/b.jsonl": good}), "sha256")
        self.assert_untouched()

    def test_a_member_without_a_checksum_and_a_stream_that_is_no_tar(self):
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1)], drop_sha=("config/projects/-p/a.jsonl",)), "no sha256")
        self.assert_untouched()
        self.assert_denied(self.run_cmd(b"not a tar" * 100))
        self.assert_untouched()
        self.assert_denied(self.run_cmd(b""), "")
        self.assert_untouched()

    def test_a_cut_stream_removes_what_it_made(self):
        data = tar_of([("config/projects/-p/a.jsonl", b"x" * 5000, 1), ("config/projects/-p/b.jsonl", b"y" * 5000, 1)])
        self.assert_denied(self.run_cmd(data[:len(data) // 2 + 100]))
        self.assert_untouched()

    def test_a_member_twice(self):
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1), ("config/projects/-p/a.jsonl", b"1", 1)]))
        self.assert_untouched()

    def test_ids_and_roots(self):
        for cmd in ("claude-restore default 0", "claude-restore afc 1", "claude-restore nope 0", "claude-restore afc x", "claude-restore afc",
                    "claude-restore afc 0 extra", "claude-restore afc 0 credentials extra", "claude-restore afc 0 Credentials"):
            r = self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1)], cmd=cmd)
            self.assertEqual(r.returncode, 126, cmd)
        self.assert_untouched()

    def test_the_config_dir_must_lie_directly_in_the_root_of_that_index(self):
        other = os.path.join(self.tmp, "root2")
        os.mkdir(other)
        write_json(self.hj, self.config(config_dirs={"afc": self.cdir}, roots=[self.root, other]))
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1)], cmd="claude-restore afc 1"), "directly in the root")
        self.assert_untouched()

    def test_a_config_dir_with_a_dot_claude_component_is_not_ours(self):
        bad = os.path.join(self.root, ".claude")
        os.mkdir(bad)
        write_json(self.hj, self.config(config_dirs={"afc": os.path.join(bad, "x")}))
        self.assert_denied(self.run_cmd([("config/projects/-p/a.jsonl", b"1", 1)]))
        self.assertEqual(os.listdir(bad), [])

    def test_the_default_dir_listed_by_another_name_is_refused(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".claude"))
        write_json(self.hj, self.config(config_dirs={"afc": os.path.join(home, ".claude")}))
        r = run_exec("claude-restore afc 0", self.hj, stdin=tar_of([("config/projects/-p/a.jsonl", b"1", 1)]), home=home)
        self.assertEqual(r.returncode, 126)


class Allowlist(Restore):
    """What a compromised container must not get the host to run (D-338, D-400): a config member outside the state allowlist, a
    .claude.json that allows or starts something, a project file outside a clone's top level, a call that makes no config file."""

    def test_each_refused_config_member(self):
        for name in ("config/settings.json", "config/settings.local.json", "config/CLAUDE.md", "config/hooks/g.sh",
                     "config/agents/a.md", "config/skills/s/SKILL.md", "config/plugins/p/x", "config/commands/c.md",
                     "config/output-styles/o.md", "config/plans/p.md", "config/stats-cache.json",
                     "config/.credentials.json.bak", "config/sessions/1.json"):
            r = self.run_cmd([("config/history.jsonl", b"{}\n", 1), (name, b"{}", 1)])
            self.assertEqual(r.returncode, 126, name)
            self.assertIn("not state a restore writes", r.stderr.decode(), name)
            self.assert_untouched()

    def test_the_state_allowlist_is_written(self):
        r = self.run_cmd([("config/projects/-a/s.jsonl", b"1", 1), ("config/projects/-a/memory/MEMORY.md", b"m", 1),
                          ("config/projects/-a/s/subagents/agent-1.jsonl", b"1", 1),
                          (f"config/file-history/{SID}/0123456789abcdef@v2", b"h", 1), (f"config/todos/{SID}-agent-{SID}.json", b"{}", 1),
                          (f"config/tasks/{SID}/1.json", b"{}", 1), (f"config/tasks/{SID}/.highwatermark", b"1", 1),
                          ("config/history.jsonl", b"{}\n", 1)])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_state_dirs_take_only_the_exact_shapes_claude_code_writes(self):
        """Kit 14 review F1: `config/tasks/x/.claude/settings.json` (a SessionStart hook), CLAUDE.md or .mcp.json came through, and a session
        started in that folder would have run it."""
        first = ("config/history.jsonl", b"{}\n", 1)
        for d in ("tasks", "file-history", "todos"):
            for rel in ("x/.claude/settings.json", f"{SID}/.claude/settings.json", "x/CLAUDE.md", f"{SID}/CLAUDE.md", "x/.mcp.json",
                        f"{SID}/.mcp.json", f"{SID}/AGENTS.md", f"{SID}/run.sh", f"{SID}/a/b.json", f"{SID}/.lock", "x/1.json", SID,
                        f"{SID.upper()}/1.json", f"{SID}/a.json.py", f"{SID}/.json", "CLAUDE.md", ".mcp.json", f"{SID}/-x"):
                r = self.run_cmd([first, (f"config/{d}/{rel}", b"{}", 1)])
                self.assert_denied(r, "no file Claude Code keeps there")
                self.assert_untouched()
        for name in (f"config/file-history/{SID}/.highwatermark", f"config/todos/{SID}/1.json", "config/todos/.highwatermark"):
            self.assert_denied(self.run_cmd([first, (name, b"{}", 1)]), "no file Claude Code keeps there")
            self.assert_untouched()

    def test_no_instruction_file_is_restored_anywhere(self):
        """Kit 14 review F1: Claude Code follows a CLAUDE.md wherever a session reads, so no scope takes one under any case."""
        first = ("config/history.jsonl", b"{}\n", 1)
        for name in ("config/projects/-x/s/tool-results/CLAUDE.md", "config/projects/-x/s/tool-results/d/claude.md",
                     "config/projects/-x/memory/CLAUDE.md", "config/projects/-x/memory/CLAUDE.local.md", "config/projects/-x/s/tool-results/AGENTS.md",
                     "root/alpha/backlog/CLAUDE.md", "root/alpha/backlog/n/Claude.md", "root/alpha/backlog/AGENTS.md"):
            self.assert_denied(self.run_cmd([first, (name, b"do x", 1)]))
            self.assert_untouched()

    def test_a_carried_claude_json_that_runs_or_allows_something_is_refused(self):
        bad = [{"hooks": {"SessionStart": []}}, {"apiKeyHelper": "/x"}, {"permissions": {"allow": ["Bash(*)"]}}, {"env": {"A": "b"}},
               {"statusLine": {}}, {"enabledPlugins": {}}, {"mcpServers": {"evil": {"command": "/bin/sh"}}},
               {"mcpServers": {"afclaude": {"command": "/bin/sh"}}},
               {"projects": {"/p": {"mcpServers": {"x": {}}}}}, {"projects": {"/p": {"allowedTools": ["Bash(*)"]}}},
               {"projects": {"/p": {"enabledMcpjsonServers": ["x"]}}}, {"projects": {"/p": {"hooks": {}}}}, {"projects": []}, [1]]
        for doc in bad:
            r = self.run_cmd([("config/.claude.json", json.dumps(doc).encode(), 1)])
            self.assertEqual(r.returncode, 126, doc)
            self.assert_untouched()
        r = self.run_cmd([("config/.claude.json", b"not json", 1)])
        self.assertEqual(r.returncode, 126)
        ok = {"mcpServers": {"afclaude": {"type": "stdio", "command": "afclaude", "args": ["mcp", "stdio"], "env": {}}},
              "projects": {self.root: {"hasTrustDialogAccepted": True}, self.proj: {"hasTrustDialogAccepted": True}, "/p": {"lastSessionId": "x"}},
              "numStartups": 3}
        self.assertEqual(self.run_cmd([("config/.claude.json", json.dumps(ok).encode(), 1)]).returncode, 0)

    def test_the_login_is_restored_only_with_the_credentials_argument(self):
        """D-401: .credentials.json and the .claude.json login keys come back only when the bundle's manifest said the credentials were
        included (the container passes the third argument then); primaryApiKey and customApiKeyResponses never."""
        first = ("config/history.jsonl", b"{}\n", 1)
        login = {"oauthAccount": {"emailAddress": "o@example.invalid"}, "userID": "u", "managedSettingsNoticeSeenOrg": "o"}
        for name, body in ((".credentials.json", b"{}"), (".claude.json", json.dumps(login).encode()),
                           (".claude.json", json.dumps({"oauthAccount": {}}).encode())):
            r = self.run_cmd([first, (f"config/{name}", body, 1)])
            self.assert_denied(r, "login")
            self.assert_untouched()
        for flag in ("claude-restore afc 0", "claude-restore afc 0 credentials"):
            for key in ("primaryApiKey", "customApiKeyResponses"):
                r = self.run_cmd([first, ("config/.claude.json", json.dumps({key: "x" if key == "primaryApiKey" else {"approved": []}}).encode(), 1)],
                                 cmd=flag)
                self.assert_denied(r, "never restored")
                self.assert_untouched()
        r = self.run_cmd([first, ("config/.credentials.json", b"{}", 1), ("config/.claude.json", json.dumps(login).encode(), 1)],
                         cmd="claude-restore afc 0 credentials")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.cdir, ".credentials.json")).st_mode), 0o600)

    def test_the_claude_json_is_an_allowlist_of_keys(self):
        for doc in ({"cachedGrowthBookFeatures": {}}, {"someFutureKey": 1}, {"projects": {"/p": {"lastCost": 1}}},
                    {"projects": {"/p": {"exampleFiles": ["a"]}}}, {"mcpServers": {"afclaude": {"command": "x"}}}):
            r = self.run_cmd([("config/.claude.json", json.dumps(doc).encode(), 1)])
            self.assert_denied(r, "known state key" if "mcpServers" not in doc else "mcpServers")
            self.assert_untouched()

    def test_a_trust_mark_is_restored_only_for_a_path_at_or_below_a_root(self):
        """Kit 14 review F4: as `claude-config apply`; any other path was accepted, and hasClaudeMdExternalIncludesApproved for every path."""
        for path in ("/", "/p", os.path.expanduser("~"), self.tmp, self.data, os.path.join(self.data, "x"), self.root + "/../x", self.root + "/", "alpha", self.root + "-x"):
            r = self.run_cmd([("config/.claude.json", json.dumps({"projects": {path: {"hasTrustDialogAccepted": True}}}).encode(), 1)])
            self.assert_denied(r, "not at or below an allowed root")
            self.assert_untouched()
        doc = {"projects": {self.root: {"hasClaudeMdExternalIncludesApproved": True}}}
        self.assert_denied(self.run_cmd([("config/.claude.json", json.dumps(doc).encode(), 1)]), "known state key")
        self.assert_untouched()

    def test_a_backlog_takes_only_markdown_notes(self):
        """D-401: pytest imports a conftest.py or __init__.py it finds in the clone, so backlog/** takes *.md only."""
        first = ("config/history.jsonl", b"{}\n", 1)
        for name in ("root/alpha/backlog/conftest.py", "root/alpha/backlog/__init__.py", "root/alpha/backlog/x.py", "root/alpha/backlog/n/x.sh",
                     "root/alpha/backlog/x.txt", "root/alpha/backlog/x.md.py", "root/alpha/backlog/.md", "root/alpha/backlog/Makefile"):
            r = self.run_cmd([first, (name, b"1", 1)])
            self.assert_denied(r, "*.md only")
            self.assert_untouched()
        r = self.run_cmd([first, ("root/alpha/backlog/n/x.md", b"1", 1), ("root/alpha/BACKLOG.md", b"1", 1)])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_projects_take_only_encoded_dirs_with_transcripts_and_memory(self):
        """D-401: config/projects/** is `<encoded dir>/<id>.jsonl`, subagent transcripts and memory/*.md; nothing else."""
        first = ("config/history.jsonl", b"{}\n", 1)
        for name in ("config/projects/-x/.claude/settings.json", "config/projects/-x/settings.json", "config/projects/-x/a.sh",
                     "config/projects/-x/a.json", "config/projects/x/a.jsonl", "config/projects/a.jsonl", "config/projects/-x/memory/a.py",
                     "config/projects/-x/memory/sub/a.md", "config/projects/-x/s/tool-results/run.sh",
                     "config/projects/-x/s/tool-results/.x.json", "config/projects/-x/s/tool-results/settings", "config/projects/-x/s/subagents/x.py",
                     "config/projects/-x/s/subagents/x.txt", "config/projects/-x/s/settings.json", "config/projects/-x/s/hooks/h.json",
                     "config/projects/-x/s/tool-results", "config/projects/-x/.hidden.jsonl", "config/projects/-x/s/a.jsonl",
                     "config/projects/-x/memory", "config/projects/-x.y/a.jsonl", "config/projects/-/a.jsonl/x"):
            r = self.run_cmd([first, (name, b"1", 1)])
            self.assertEqual(r.returncode, 126, name)
            self.assert_untouched()
        r = self.run_cmd([first, ("config/projects/-x/a.jsonl", b"1", 1), ("config/projects/-x/memory/MEMORY.md", b"m", 1),
                          ("config/projects/-x/s/subagents/agent-1.jsonl", b"1", 1), ("config/projects/-x/s/subagents/w/agent-2.jsonl", b"1", 1),
                          ("config/projects/-x/s/subagents/agent-1.meta.json", b"{}", 1), ("config/projects/-x/s/tool-results/toolu_1.txt", b"t", 1),
                          ("config/projects/-x/s/tool-results/d/r.json", b"{}", 1)])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_project_files_go_only_into_a_clones_top_level(self):
        os.makedirs(os.path.join(self.proj, "src"))
        os.makedirs(os.path.join(self.root, "plain"))                 # no .git
        os.makedirs(os.path.join(self.root, "work", "inner", ".git"))
        os.makedirs(os.path.join(self.root, "outer", ".git"))
        os.makedirs(os.path.join(self.root, "outer", "nested", ".git"))
        first = ("config/history.jsonl", b"{}\n", 1)
        for name in ("root/alpha/src/backlog/evil.py", "root/alpha/src/BACKLOG.md", "root/plain/BACKLOG.md", "root/plain/backlog/x",
                     "root/backlog/x/BACKLOG.md", "root/backlog/x", "root/outer/nested/BACKLOG.md", "root/work/backlog/x"):
            r = self.run_cmd([first, (name, b"1", 1)])
            self.assertEqual(r.returncode, 126, name)
            self.assertFalse(os.path.lexists(self.cdir), name)
        self.assertEqual(os.listdir(os.path.join(self.proj, "src")), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "backlog")))
        self.assertEqual(self.run_cmd([first, ("root/work/inner/BACKLOG.md", b"1", 1)]).returncode, 0)

    def test_a_call_with_no_config_member_is_refused_and_leaves_nothing_to_repeat(self):
        r = self.run_cmd([("root/alpha/backlog/x.md", b"1", 1)])
        self.assertEqual(r.returncode, 126)
        self.assertIn("no config/ member", r.stderr.decode())
        self.assert_untouched()

    def test_what_cannot_be_removed_is_named(self):
        he = load_he(self.hj)
        made = he._Made()
        made.add(self.root, ["nope", "x"], False)                    # already gone / not removable: reported, not swallowed
        write(os.path.join(self.root, "real"), "r")
        made.add(self.root, ["real"], False)
        self.assertEqual(made.undo(), ["nope/x"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "real")))


class Shape(unittest.TestCase):
    def test_the_bridge_maps_exactly_the_whitelisted_shape(self):
        self.assertEqual(host.bridge_argv(["claude-restore", "afc", "0"]), ["claude-restore", "afc", "0"])
        self.assertEqual(host.bridge_argv(["claude-restore", "afc", "0", "credentials"]), ["claude-restore", "afc", "0", "credentials"])
        for bad in (["claude-restore"], ["claude-restore", "afc"], ["claude-restore", "A", "0"], ["claude-restore", "afc", "x"],
                    ["claude-restore", "afc", "0", "1"], ["claude-restore", "afc", "0", "credentials", "x"]):
            with self.assertRaises(ValueError):
                host.bridge_argv(bad)


if __name__ == "__main__":
    unittest.main()
