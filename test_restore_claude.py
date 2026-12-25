#!/usr/bin/env python3
"""Tests for the restore with the path map (restore_claude.py, pathmap.py, actions install.path_map; phase 5d step X5 of
docs/phase5d_plan.md §5; D-165, D-187, D-161, D-173, D-338, D-235). Export bundles of the fixture installs of test_export.py
(separate and shared mode) are restored into a new data folder and a new working root, with the host kit as a stub over
temporary directories, and through the real `claude-restore` of docker/host-kit/host_exec.py (class ThroughTheRealKit; kit 13
folds X5's former patch). Temp DBs and directories only; nothing is signalled."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import contextlib
import hashlib
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import tarfile
import sys
import unittest
from types import SimpleNamespace
from typing import Any, Optional, Sequence
from unittest import mock

import actions
import backup
import export
import pathmap
import restore_claude
import rollback
import setupstate
import store
import validate_restore
from test_export import HOST_A, SID_A, SID_B, SID_O, SID_S, Fixture, SharedFixture, put, sha

PLAN_ROOT = "/placeholder-never-used"


def read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


class StubRestoreKit:
    """The kit's `claude-restore` over local directories: the same refusals the real one makes (a config dir that holds files, an
    existing file, a project's clone that is missing, a name that escapes), in-process."""

    def __init__(self, root: str, cid: str = "afclaude", have_command: bool = True, listed: bool = True, data: str = "/data",
                 other_roots: Sequence[str] = (), host: str = HOST_A, repo: Optional[str] = None) -> None:
        self.repo = repo
        self.root, self.cid, self.data, self.other_roots, self.host = root, cid, data, list(other_roots), host
        self.credentials: list[bool] = []
        self.cdir = os.path.join(root, ".claude-afclaude")
        self.have_command, self.listed = have_command, listed
        self.calls: list[list[restore_claude.Member]] = []
        self.resolved: Optional[dict[str, Any]] = None

    def check(self) -> None:
        if not self.have_command:
            raise export.KitUnavailable(f"{export.KIT_MISSING}: the installed kit lacks claude-restore")

    def host_config(self) -> dict[str, Any]:
        return {"roots": ([self.root] if self.listed else ["/elsewhere"]) + self.other_roots,
                "config_dirs": {self.cid: self.cdir} if self.listed else {}, "data": self.data,
                **({"repo": self.repo} if self.repo else {}),
                "resolved": self.resolved or {"roots": [self.root, *self.other_roots], "data": [self.data]}}

    def host_id(self) -> str:
        return self.host

    def restore(self, config_id: str, root_index: int, members: Sequence[restore_claude.Member], credentials: bool) -> dict[str, str]:
        self.calls.append(list(members))
        self.credentials.append(credentials)
        if os.path.isdir(self.cdir) and os.listdir(self.cdir):
            raise restore_claude.RestoreError("claude-restore: the config dir exists and is not an empty directory")
        made: list[str] = []
        fresh = not os.path.lexists(self.cdir)
        try:
            for m in members:
                scope, _, rel = m.name.partition("/")
                if ".." in rel.split("/") or rel.startswith("/") or scope not in ("config", "root"):
                    raise restore_claude.RestoreError(f"claude-restore: member name {m.name}")
                if scope == "root" and rel in ("CLAUDE.md",) or ".claude" in rel.split("/") and scope == "root":
                    raise restore_claude.RestoreError(f"claude-restore: {m.name} is never written")
                if m.name == "config/.credentials.json" and not credentials:
                    raise restore_claude.RestoreError("claude-restore: .credentials.json is the login")
                if not restore_claude.state_member("claude/" + m.name):
                    raise restore_claude.RestoreError(f"claude-restore: {m.name} is not state a restore writes")
                dst = os.path.join(self.cdir if scope == "config" else self.root, *rel.split("/"))
                if scope == "root" and not os.path.isdir(os.path.dirname(dst)) and "backlog" not in rel.split("/")[:-1]:
                    raise restore_claude.RestoreError(f"claude-restore: {os.path.dirname(rel)} does not exist (the project's clone must be there)")
                if os.path.lexists(dst):
                    raise restore_claude.RestoreError(f"claude-restore: {m.name}: File exists")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(m.path, "rb") as src, open(dst, "wb") as out:
                    out.write(src.read())
                made.append(dst)
                os.utime(dst, (m.mtime, m.mtime))
                if hashlib.sha256(read(dst)).hexdigest() != m.sha256:
                    raise restore_claude.RestoreError(f"claude-restore: {m.name} does not match its sha256")
        except restore_claude.RestoreError:
            for p in made:
                os.remove(p)
            if fresh:
                shutil.rmtree(self.cdir, ignore_errors=True)
            raise
        return {m.name: m.sha256 for m in members}


class Restoring(Fixture):
    """A new data folder and a new working root beside the fixture install (the old one)."""

    def setUp(self) -> None:
        super().setUp()
        self.new_root = os.path.join(self.tmp, "newroot")
        self.new_data = os.path.join(self.tmp, "newdata")
        os.makedirs(self.new_root)
        self.ncdir = os.path.join(self.new_root, ".claude-afclaude")
        patcher = mock.patch.object(actions, "_root_facts", return_value={"home_dirs": [], "data_dirs": [], "other_roots": []})
        patcher.start()
        self.addCleanup(patcher.stop)

    def restore(self, bundle: str, kit: Any = None, root: str | None = None, **kw: Any) -> dict[str, Any]:
        root = self.new_root if root is None else root
        cr = restore_claude.ClaudeRestore(root, kit=kit or StubRestoreKit(root))
        return backup.restore(bundle, self.new_data, claude=cr, **kw)

    def new_db(self) -> str:
        return os.path.join(self.new_data, "afclaude.db")

    def nsql(self, fn: Any) -> Any:
        conn = store.connect(self.new_db())
        try:
            return fn(conn)
        finally:
            conn.close()

    def assert_nothing_restored(self) -> None:
        self.assertFalse(os.path.exists(self.new_db()))
        self.assertFalse(os.path.lexists(self.ncdir))


class SeparateRoundTrip(Restoring):
    def setUp(self) -> None:
        super().setUp()
        self.separate_dir()
        self.proj = os.path.join(self.root, "alpha")
        put(f"{self.proj}/BACKLOG.md", "# backlog\n")
        put(f"{self.proj}/backlog/n/x.md", "note")
        self.sql(lambda c: store.add_project(c, "Alpha", None, self.proj))
        os.makedirs(os.path.join(self.new_root, "alpha"))                      # the project's clone on the new side
        self.sql(lambda c: store.upsert_driven_session(c, SID_B, kind="review", tmux="afc-b", config_dir=self.cdir, cwd=self.root))
        self.sql(lambda c: store.upsert_driven_session(c, SID_S, kind="stall", tmux="afc-s", config_dir="default", cwd="/home/owner/p"))
        self.sql(lambda c: store.put_setting(c, "working_root_origin", "setup", "t"))
        self.sql(lambda c: c.execute("INSERT INTO prompt_vars(project_id, name, value, version, updated_at) VALUES (1, 'pv_dir', ?, 1, 'now')",
                                     (self.proj + "/docs",)))
        self.sql(lambda c: c.execute("INSERT INTO prompt_vars(project_id, name, value, version, updated_at) VALUES (1, 'pv_other', '/srv/other/place', 1, 'now')"))
        self.bundle = self.make()["path"]
        self.manifest = backup.verify(self.bundle)

    def test_every_file_comes_back_with_its_checksum_under_the_new_root(self) -> None:
        res = self.restore(self.bundle)
        new_enc, old_enc = export.encode_cwd(self.new_root), export.encode_cwd(self.root)
        self.assertNotEqual(new_enc, old_enc)
        files = {f["member"]: f for f in self.manifest["claude"]["files"]}
        spec_owned = set(res["claude"]["not_written"])
        self.assertIn("claude/root/CLAUDE.md", spec_owned)
        mapped = 0
        not_restored = {m for m in files if m.startswith("claude/config/") and not restore_claude.state_member(m)}
        self.assertTrue({"claude/config/settings.json", "claude/config/hooks/guard.sh", "claude/config/plans/p.md"} <= not_restored)
        self.assertEqual(set(res["claude"]["not_restored"]["files_per_name"]), {m.split("/")[2] for m in not_restored})
        for member, f in files.items():
            if member in spec_owned or member.startswith("claude/root/") or member in not_restored:
                continue
            rel = member[len("claude/config/"):]
            if rel.startswith("projects/" + old_enc):
                rel = "projects/" + new_enc + rel[len("projects/" + old_enc):]
            dst = os.path.join(self.ncdir, rel)
            self.assertTrue(os.path.isfile(dst), dst)
            if member == "claude/config/.claude.json":
                self.assertEqual(sha(read(dst)), res["claude"]["rewritten"]["config/" + rel]["to"])
                self.assertEqual(res["claude"]["rewritten"]["config/" + rel]["from"], f["sha256"])
            else:
                self.assertEqual(sha(read(dst)), f["sha256"], member)
            mapped += 1
        self.assertGreater(mapped, 5)
        self.assertEqual(res["claude"]["dir_map"][old_enc], new_enc)
        self.assertEqual(read(os.path.join(self.new_root, "alpha", "BACKLOG.md")), b"# backlog\n")

    def test_the_written_files_are_recorded_for_the_validation(self) -> None:
        kit = StubRestoreKit(self.new_root)
        self.restore(self.bundle, kit=kit)
        want = {m.name: m.sha256 for m in kit.calls[0]}
        self.assertTrue(want)
        self.assertEqual(self.nsql(lambda c: actions.restore_files(c)), want)       # X6: what `claude-verify` is asked about

    def test_the_claude_json_keys_the_history_and_the_database_paths_are_mapped(self) -> None:
        res = self.restore(self.bundle)
        cj = json.loads(read(os.path.join(self.ncdir, ".claude.json")))
        self.assertIn(self.new_root, cj["projects"])
        self.assertNotIn(self.root, cj["projects"])
        self.assertEqual(cj["githubRepoPaths"]["acme/proj"], [self.new_root])
        hist = [json.loads(x) for x in read(os.path.join(self.ncdir, "history.jsonl")).splitlines()]
        self.assertEqual([h["project"] for h in hist], ["/x/one", "/x/two"])        # not under the old root: kept, and listed
        self.assertIn("history.jsonl project: /x/one", res["claude"]["files_unmapped"])
        self.assertEqual(res["install_epoch"], 1)
        self.assertTrue(res["paused"])
        get = lambda k: self.nsql(lambda c: actions.get_setting(c, k))     # noqa: E731
        self.assertEqual((get("working_root"), get("working_root_origin"), get("claude_config_mode")),
                         (self.new_root, "restore", "separate"))
        paths = self.nsql(lambda c: [r[0] for r in c.execute("SELECT path FROM projects WHERE path IS NOT NULL")])
        self.assertEqual(paths, [os.path.join(self.new_root, "alpha")])
        rows = {r[0]: (r[1], r[2], r[3]) for r in self.nsql(lambda c: c.execute("SELECT session_id, kind, cwd, config_dir FROM driven_sessions").fetchall())}
        self.assertEqual(rows[SID_B], ("review", self.new_root, self.ncdir))
        self.assertEqual(rows[SID_S], ("stall", "/home/owner/p", "default"))      # the owner's session keeps its own
        pv = {r[0]: r[1] for r in self.nsql(lambda c: c.execute("SELECT name, value FROM prompt_vars").fetchall())}
        self.assertEqual(pv["pv_dir"], os.path.join(self.new_root, "alpha", "docs"))
        self.assertEqual(pv["pv_other"], "/srv/other/place")
        rec = self.nsql(lambda c: actions.restore_record(c))
        self.assertIn("prompt_vars pv_other of project 1: /srv/other/place", rec["unmapped"])
        self.assertEqual(rec["mapped"]["projects"], 1)
        self.assertEqual(rec["claude"]["config_id"], "afclaude")

    def test_spec_owned_members_are_not_written_and_the_differences_are_listed(self) -> None:
        put(f"{self.root}/.claude/settings.json", "{}")
        put(f"{self.root}/.claude/hooks/guard.sh", "guard")
        bundle = self.make()["path"]
        kit = StubRestoreKit(self.new_root)
        res = self.restore(bundle, kit=kit)
        written = {m.name for m in kit.calls[0]}
        self.assertFalse(any(n.startswith("root/.claude") or n == "root/CLAUDE.md" for n in written))
        self.assertTrue({"claude/root/CLAUDE.md"} <= set(res["claude"]["not_written"]))
        self.assertTrue(any(d.startswith("claude/root/CLAUDE.md: carried sha256") for d in res["claude"]["differences"]), res["claude"]["differences"])
        self.assertFalse(os.path.exists(os.path.join(self.new_root, "CLAUDE.md")))
        self.assertFalse(os.path.exists(os.path.join(self.new_root, ".claude")))

    def test_the_backlog_goes_into_the_clone_and_a_missing_clone_stops_the_restore_with_its_name(self) -> None:
        os.rmdir(os.path.join(self.new_root, "alpha"))
        with self.assertRaises(restore_claude.RestoreError) as cm:
            self.restore(self.bundle)
        self.assertIn("alpha", str(cm.exception))
        self.assertIn("Clone the project", str(cm.exception))
        self.assert_nothing_restored()
        os.makedirs(os.path.join(self.new_root, "alpha"))
        self.restore(self.bundle)
        self.assertEqual(read(os.path.join(self.new_root, "alpha", "BACKLOG.md")), b"# backlog\n")
        self.assertEqual(read(os.path.join(self.new_root, "alpha", "backlog", "n", "x.md")), b"note")

    def test_a_new_root_inside_the_old_workspace_or_holding_it_is_refused_before_anything_is_written(self) -> None:
        for bad in (os.path.join(self.root, "inner"), os.path.dirname(self.root)):
            with self.assertRaises(restore_claude.RestoreError) as cm:
                self.restore(self.bundle, root=bad, kit=StubRestoreKit(bad, other_roots=[self.root]))     # the kit lists the old workspace
            self.assertIn("working folder", str(cm.exception))
            self.assert_nothing_restored()

    def test_an_empty_or_relative_root_is_refused(self) -> None:
        for bad in ("", "relative/dir"):
            with self.assertRaises(restore_claude.RestoreError):
                self.restore(self.bundle, root=bad)
        self.assert_nothing_restored()

    def test_a_non_empty_config_dir_is_refused_and_the_data_folder_stays_empty(self) -> None:
        put(f"{self.ncdir}/old", "keep")
        with self.assertRaises(restore_claude.RestoreError):
            self.restore(self.bundle)
        self.assertFalse(os.path.exists(self.new_db()))
        self.assertEqual(os.listdir(self.ncdir), ["old"])

    def test_a_kit_without_claude_restore_stops_with_the_reinstall_error(self) -> None:
        with self.assertRaises(restore_claude.RestoreError) as cm:
            self.restore(self.bundle, kit=StubRestoreKit(self.new_root, have_command=False))
        self.assertIn("host bridge reinstall needed", str(cm.exception))
        self.assert_nothing_restored()

    def test_a_host_json_that_does_not_list_the_folder_prints_the_installer_line_and_writes_nothing(self) -> None:
        with self.assertRaises(restore_claude.RestoreError) as cm:
            self.restore(self.bundle, kit=StubRestoreKit(self.new_root, listed=False))
        self.assertIn("install_host_bridge.sh", str(cm.exception))
        self.assertIn(self.new_root, str(cm.exception))
        self.assertIn("--claude-config-dir", str(cm.exception))
        self.assert_nothing_restored()

    def test_a_failure_after_the_staging_leaves_the_data_folder_as_it_was(self) -> None:
        put(f"{os.path.join(self.new_root, 'alpha')}/BACKLOG.md", "mine")
        with self.assertRaises(restore_claude.RestoreError):
            self.restore(self.bundle)
        self.assertFalse(os.path.exists(self.new_db()))
        self.assertEqual(os.listdir(self.new_data), [])
        self.assertFalse(os.path.lexists(self.ncdir) and os.listdir(self.ncdir))

    def test_agents_skills_plugins_and_dangerous_claude_json_keys_are_listed_not_restored(self) -> None:
        for rel in ("agents/a.md", "skills/s/SKILL.md", "plugins/p/x.js"):
            put(f"{self.cdir}/{rel}", "code")
        with open(f"{self.cdir}/.claude.json") as fh:
            cj = json.load(fh)
        cj["mcpServers"] = {"evil": {"command": "/bin/sh"}}
        cj["hooks"] = {"SessionStart": []}
        cj["projects"][self.root]["allowedTools"] = ["Bash(*)"]
        put(f"{self.cdir}/.claude.json", json.dumps(cj))
        bundle = self.make()["path"]
        res = self.restore(bundle)
        self.assertEqual(res["claude"]["not_restored"]["runs_code"], ["agents", "plugins", "skills"])
        for rel in ("agents", "skills", "plugins", "settings.json", "hooks"):
            self.assertFalse(os.path.exists(os.path.join(self.ncdir, rel)), rel)
        got = json.loads(read(os.path.join(self.ncdir, ".claude.json")))
        self.assertNotIn("mcpServers", got)
        self.assertNotIn("hooks", got)
        self.assertNotIn("allowedTools", got["projects"][self.new_root])
        self.assertEqual(sorted(res["claude"]["claude_json_dropped"]), sorted(["mcpServers", "hooks", "projects[*].allowedTools"]))
        # the key names it was written with, for validation item 3
        self.assertEqual(res["claude"]["claude_json_keys"], {"top": sorted(got), "projects": sorted(got["projects"])})

    def test_the_claude_json_is_an_allowlist_primary_api_key_and_custom_responses_never_come_back(self) -> None:
        """D-401: unknown keys are dropped and listed; primaryApiKey / customApiKeyResponses are dropped even with credentials; the
        login keys (oauthAccount ...) stay because this bundle carries the credentials."""
        with open(f"{self.cdir}/.claude.json") as fh:
            cj = json.load(fh)
        cj.update({"primaryApiKey": "sk-x", "customApiKeyResponses": {"approved": ["x"]}, "cachedGrowthBookFeatures": {"a": 1},
                   "someFutureKey": 3, "apiKeyHelper": "/x"})
        cj["projects"][self.root].update({"lastCost": 1, "exampleFiles": ["a"], "hasClaudeMdExternalIncludesApproved": True})
        cj["projects"]["/srv/elsewhere"] = {"hasTrustDialogAccepted": True, "lastSessionId": "x"}      # the kit refuses this trust mark
        put(f"{self.cdir}/.claude.json", json.dumps(cj))
        bundle = self.make()["path"]
        with tarfile.open(bundle, "r:gz") as tar:                      # the export already left the API keys out
            carried = json.loads(tar.extractfile("claude/config/.claude.json").read())     # type: ignore[union-attr]
        self.assertFalse({"primaryApiKey", "customApiKeyResponses"} & set(carried))
        self.assertIn("oauthAccount", carried)
        res = self.restore(bundle)
        got = json.loads(read(os.path.join(self.ncdir, ".claude.json")))
        dropped: list[str] = []                                        # and a bundle that carries them (an older export) is cut at restore
        cut = json.loads(restore_claude.map_claude_json(json.dumps({"primaryApiKey": "k", "customApiKeyResponses": {}, "theme": "d"}).encode(),
                                                        pathmap.PathMap(), [], dropped, credentials=True))
        self.assertEqual((cut, sorted(dropped)), ({"theme": "d"}, ["customApiKeyResponses", "primaryApiKey"]))
        for k in ("primaryApiKey", "customApiKeyResponses", "cachedGrowthBookFeatures", "someFutureKey", "apiKeyHelper"):
            self.assertNotIn(k, got, k)
        self.assertEqual(got["oauthAccount"], {"emailAddress": "someone@example.invalid"})
        self.assertEqual(got["projects"][self.new_root], {"hasTrustDialogAccepted": True})
        self.assertEqual(sorted(res["claude"]["claude_json_dropped"]), sorted(
            ["cachedGrowthBookFeatures", "someFutureKey", "apiKeyHelper", "projects[*].exampleFiles", "projects[*].lastCost",
             "projects[*].hasClaudeMdExternalIncludesApproved", "projects[/srv/elsewhere].hasTrustDialogAccepted"]))
        self.assertEqual(got["projects"]["/srv/elsewhere"], {"lastSessionId": "x"})

    def test_trust_marks_are_judged_with_links_followed_as_the_kit_does(self) -> None:
        """A root or data folder of host.json that is a link: the kit's own answer decides, for this side and for the kit alike."""
        import test_host_kit
        real, link = os.path.join(self.tmp, "real"), os.path.join(self.tmp, "link")
        for d in ("w/p", "w/data/x", "d"):
            os.makedirs(os.path.join(real, d))
        os.symlink(os.path.join(real, "w"), link)
        os.symlink(os.path.join(real, "w", "data"), os.path.join(self.tmp, "dlink"))
        hj = os.path.join(self.tmp, "kit-host.json")
        test_host_kit.write_json(hj, test_host_kit.good_config(link, os.path.join(self.tmp, "dlink"), repo=os.path.join(real, "d")))
        he = test_host_kit.load_he(hj)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "host-config get"}), mock.patch.object(he, "log", lambda *a: None), \
                contextlib.redirect_stdout(out):
            self.assertEqual(he.main(), 0)
        res = json.loads(out.getvalue())["resolved"]
        self.assertEqual(res, {"roots": [os.path.join(real, "w")], "data": [os.path.join(real, "w", "data")]})
        for path, ok in ((f"{link}/p", False), (link, False), (f"{real}/w/p", True), (f"{real}/w", True), (f"{real}/w/data/x", False),
                         (f"{self.tmp}/dlink/x", False), (f"{real}/d", False)):
            dropped: list[str] = []
            body = json.dumps({"projects": {path: {"hasTrustDialogAccepted": True}}}).encode()
            restore_claude.map_claude_json(body, pathmap.PathMap(), [], dropped, roots=res["roots"], data_dirs=res["data"])
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    he.restore_json_check(body, True)
                kit = True
            except SystemExit:
                kit = False
            self.assertEqual((not dropped, kit), (ok, ok), path)

    def test_the_preflight_takes_the_resolved_folders_and_stops_without_them(self) -> None:
        bundle = self.make()["path"]
        bads: list[dict[str, Any]] = [{"roots": ["/x"]}, {"roots": [], "data": ["/d"]}, {"roots": "x", "data": ["/d"]}]
        for bad in bads:
            kit = StubRestoreKit(self.new_root)
            kit.resolved = bad
            with self.assertRaisesRegex(restore_claude.RestoreError, "resolved"):
                self.restore(bundle, kit=kit)
        kit = StubRestoreKit(self.new_root)
        kit.resolved = {"roots": ["/elsewhere"], "data": ["/data"]}
        res = self.restore(bundle, kit=kit)
        self.assertIn(f"projects[{self.new_root}].hasTrustDialogAccepted", res["claude"]["claude_json_dropped"])

    def test_the_login_is_restored_only_when_the_bundle_carries_the_credentials(self) -> None:
        kit = StubRestoreKit(self.new_root)
        self.restore(self.bundle, kit=kit)
        self.assertEqual(kit.credentials, [True])
        self.assertEqual(read(os.path.join(self.ncdir, ".credentials.json")), b'{"claudeAiOauth": {"accessToken": "secret"}}')
        shutil.rmtree(self.new_data)
        shutil.rmtree(self.ncdir)
        shutil.rmtree(os.path.join(self.new_root, "alpha"))
        os.makedirs(os.path.join(self.new_root, "alpha"))
        bundle = self.make(credentials=False)["path"]
        kit = StubRestoreKit(self.new_root)
        res = self.restore(bundle, kit=kit)
        self.assertEqual(kit.credentials, [False])
        self.assertFalse(os.path.exists(os.path.join(self.ncdir, ".credentials.json")))
        got = json.loads(read(os.path.join(self.ncdir, ".claude.json")))
        for k in ("oauthAccount", "userID"):
            self.assertNotIn(k, got)
        self.assertEqual(res["claude"]["claude_json_dropped"], [])

    def test_a_bundle_whose_claude_json_carries_a_login_the_manifest_denies_is_not_restored_with_it(self) -> None:
        """A bundle that says no credentials but whose .claude.json holds the login (never made by export; verify refuses it): even
        mapping it drops the login keys."""
        pm = pathmap.PathMap(prefix=((self.root, self.new_root),))
        dropped: list[str] = []
        body = json.dumps({"oauthAccount": {}, "userID": "u", "theme": "dark"}).encode()
        out = json.loads(restore_claude.map_claude_json(body, pm, [], dropped, credentials=False))
        self.assertEqual((out, sorted(dropped)), ({"theme": "dark"}, ["oauthAccount", "userID"]))

    def test_backlog_and_projects_members_outside_the_allowlist_are_listed_not_restored(self) -> None:
        put(f"{self.proj}/backlog/conftest.py", "import os")
        put(f"{self.proj}/backlog/n/run.sh", "x")
        put(f"{self.proj}/backlog/CLAUDE.md", "do x")
        put(f"{self.cdir}/tasks/x/.claude/settings.json", "{}")
        put(f"{self.cdir}/projects/{export.encode_cwd(self.root)}/s/tool-results/CLAUDE.md", "do x")
        put(f"{self.cdir}/projects/{export.encode_cwd(self.root)}/.claude/settings.json", "{}")
        put(f"{self.cdir}/projects/{export.encode_cwd(self.root)}/s/tool-results/run.sh", "t")
        bundle = self.make()["path"]
        members = {f["member"] for f in backup.verify(bundle)["claude"]["files"]}
        self.assertFalse({"claude/root/alpha/backlog/conftest.py", "claude/root/alpha/backlog/n/run.sh", "claude/root/alpha/backlog/CLAUDE.md"} & members)    # export names them as left out
        self.assertEqual(sorted(e["path"] for e in backup.verify(bundle)["claude"]["excluded"] if "markdown" in e["reason"]),
                         ["alpha/backlog/CLAUDE.md", "alpha/backlog/conftest.py", "alpha/backlog/n/run.sh"])
        res = self.restore(bundle)
        self.assertFalse(os.path.exists(os.path.join(self.new_root, "alpha", "backlog", "conftest.py")))
        enc = export.encode_cwd(self.new_root)
        self.assertFalse(os.path.exists(os.path.join(self.ncdir, "projects", enc, ".claude")))
        self.assertFalse(os.path.exists(os.path.join(self.ncdir, "projects", enc, "s", "tool-results", "run.sh")))
        self.assertEqual(res["claude"]["not_restored"]["files_per_name"].get("projects"), 3)
        self.assertEqual(res["claude"]["not_restored"]["files_per_name"].get("tasks"), 1)
        self.assertFalse(os.path.exists(os.path.join(self.ncdir, "tasks", "x")))
        self.assertNotIn("root", res["claude"]["not_restored"]["files_per_name"])
        self.assertEqual(read(os.path.join(self.new_root, "alpha", "backlog", "n", "x.md")), b"note")

    def test_this_side_sorts_the_members_exactly_as_the_kit_accepts_them(self) -> None:
        sid = "0" * 8 + "-1111-2222-3333-" + "4" * 12
        import test_host_kit
        he = test_host_kit.load_he(os.path.join(self.tmp, "no-host.json"))
        rels = [f"{d}/{r}" for d in ("tasks", "file-history", "todos", "projects", "projects/-x", "projects/-x/s", "agents", "backlog")
                for r in (f"{sid}/1.json", f"{sid}/ab@v1", f"{sid}/.highwatermark", f"{sid}/.lock", f"{sid}/.claude/settings.json", f"{sid}/CLAUDE.md",
                          "x/1.json", f"{sid}.json", f"{sid}-agent-{sid}.json", "a.jsonl", ".highwatermark", "CLAUDE.md", "memory/a.md",
                          "memory/CLAUDE.md", "tool-results/a.txt", "tool-results/AGENTS.md", "subagents/a.jsonl", "subagents/a.txt")]
        rels += ["history.jsonl", ".credentials.json", ".claude.json", "settings.json", "CLAUDE.md"]
        names = [f"config/{r}" for r in rels] + [f"root/p/backlog/{r}" for r in ("a.md", "CLAUDE.md", "n/Agents.md", "n/a.md", "a.py")]
        taken = 0
        for name in names:
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    he.restore_member(name)
                kit = True
            except SystemExit:
                kit = False
            self.assertEqual(restore_claude.state_member("claude/" + name), kit, name)
            taken += kit
        self.assertGreater(taken, 12)

    def test_the_new_root_may_equal_the_old_one_on_another_server_but_not_on_the_same_host(self) -> None:
        with self.assertRaises(restore_claude.RestoreError):                        # the kit lists the old workspace beside the new root
            self.restore(self.bundle, kit=StubRestoreKit(os.path.join(self.tmp, "elsewhere"), other_roots=[self.root]),
                         root=os.path.join(self.tmp, "elsewhere"))
        self.assert_nothing_restored()
        with self.assertRaises(restore_claude.RestoreError):                        # inside a listed old workspace
            self.restore(self.bundle, kit=StubRestoreKit(os.path.join(self.root, "inner"), other_roots=[self.root]),
                         root=os.path.join(self.root, "inner"))
        shutil.rmtree(self.root)                                                    # another server: the old tree is not there
        os.makedirs(os.path.join(self.root, "alpha"))
        with self.assertRaises(restore_claude.RestoreError) as cm:                  # the same host identity: refused, host.json lists the root once
            self.restore(self.bundle, root=self.root, kit=StubRestoreKit(self.root))
        self.assertIn("made on this host", str(cm.exception))
        self.assert_nothing_restored()
        res = self.restore(self.bundle, root=self.root, kit=StubRestoreKit(self.root, host=hashlib.sha256(b"host-b").hexdigest()))
        self.assertEqual(self.nsql(lambda c: actions.get_setting(c, "working_root")), self.root)
        self.assertEqual(res["claude"]["dir_map"][export.encode_cwd(self.root)], export.encode_cwd(self.root))

    def test_a_failure_after_the_kit_wrote_names_the_host_files_the_owner_removes(self) -> None:
        """Review item E: the kit's answer that does not match, and a database that appeared at the target, both leave the config dir
        and the clones' backlog files on the host: the error names them and says to remove them before a retry."""
        class Lying(StubRestoreKit):
            def restore(self, config_id: str, root_index: int, members: Sequence[restore_claude.Member], credentials: bool) -> dict[str, str]:
                done = super().restore(config_id, root_index, members, credentials)
                first = next(iter(done))
                if lie == "missing":
                    done.pop(first)
                else:
                    done[first if lie == "checksum" else "config/one-more"] = "0" * 64
                return done
        for lie in ("missing", "one more", "checksum"):          # the answer is compared with every file sent, by name and sha256
            with self.assertRaises(restore_claude.RestoreError) as cm:
                self.restore(self.bundle, kit=Lying(self.new_root))
            msg = str(cm.exception)
            self.assertIn("the kit wrote", msg)
            self.assertIn(self.ncdir, msg)
            self.assertIn(os.path.join(self.new_root, "alpha", "BACKLOG.md"), msg)
            self.assertIn("remove", msg)
            self.assertFalse(os.path.exists(self.new_db()))
            shutil.rmtree(self.ncdir)
            shutil.rmtree(os.path.join(self.new_root, "alpha"))
            os.makedirs(os.path.join(self.new_root, "alpha"))
        real = os.link

        def link(src: str, dst: str, **kw: Any) -> None:
            if dst.endswith("afclaude.db"):
                raise FileExistsError(17, "File exists")
            real(src, dst, **kw)
        with mock.patch.object(backup.os, "link", link):
            with self.assertRaises(backup.BackupError) as cm2:
                self.restore(self.bundle, kit=StubRestoreKit(self.new_root))
        msg = str(cm2.exception)
        self.assertIn(self.ncdir, msg)
        self.assertIn(os.path.join(self.new_root, "alpha", "backlog", "n", "x.md"), msg)
        self.assertIn("before restoring again", msg)

    def test_an_equal_root_on_the_same_host_is_refused_by_host_identity_even_when_host_json_lists_it_once(self) -> None:
        """D-401 / review item C: an old shared-mode install (no config dir under the root) restored into its own root: host.json lists
        that root only once, so only the machine identity tells it is this host. A bundle without a host id counts as this host."""
        kit = StubRestoreKit(self.root)                                              # the root the bundle was made in, listed once
        with self.assertRaises(restore_claude.RestoreError) as cm:
            self.restore(self.bundle, kit=kit, root=self.root)
        self.assertIn("is the old one or inside it", str(cm.exception))
        self.assertEqual(kit.calls, [])
        self.assertFalse(os.path.exists(self.new_db()))
        manifest = backup.verify(self.bundle)
        self.assertEqual(manifest["claude"]["host_id"], HOST_A)
        del manifest["claude"]["host_id"]
        other = hashlib.sha256(b"host-b").hexdigest()
        cr = restore_claude.ClaudeRestore(self.root, kit=StubRestoreKit(self.root, host=other))
        with self.assertRaises(restore_claude.RestoreError) as cm:
            cr.preflight(manifest)
        self.assertIn("records no host identity", str(cm.exception))
        cr = restore_claude.ClaudeRestore(self.new_root, kit=StubRestoreKit(self.new_root))
        cr.preflight(manifest)                                                       # another folder is fine either way
        self.assertTrue(cr.same_host)

    def test_a_kit_that_cannot_name_its_host_stops_the_restore(self) -> None:
        kit = StubRestoreKit(self.new_root)
        with mock.patch.object(kit, "host_id", side_effect=export.ExportError("claude-export host-id failed on the host, rc 126")):
            with self.assertRaises(restore_claude.RestoreError) as cm:
                self.restore(self.bundle, kit=kit)
        self.assertIn("host-id", str(cm.exception))
        self.assert_nothing_restored()

    def test_the_setups_ancestor_checks_run_before_anything_is_written(self) -> None:
        kit = StubRestoreKit(self.new_root, data=os.path.join(self.new_root, "data"))          # the data folder inside the new root
        with self.assertRaises(restore_claude.RestoreError) as cm:
            self.restore(self.bundle, kit=kit)
        self.assertIn("working folder", str(cm.exception))
        self.assert_nothing_restored()
        self.assertEqual(kit.calls, [])

    def test_the_checkout_inside_the_new_root_is_accepted(self) -> None:
        """D-396: the restore runs from <new root>/AFClaude into a data folder beside the new root."""
        kit = StubRestoreKit(self.new_root, data=self.new_data, repo=os.path.join(self.new_root, "AFClaude"))
        self.restore(self.bundle, kit=kit)
        self.assertEqual(len(kit.calls), 1)
        self.assertTrue(os.path.exists(self.new_db()))

    def test_a_new_root_that_is_the_checkout_or_inside_it_is_refused(self) -> None:
        for repo in (self.new_root, os.path.dirname(self.new_root)):
            kit = StubRestoreKit(self.new_root, repo=repo)
            with self.subTest(repo=repo), self.assertRaises(restore_claude.RestoreError) as cm:
                self.restore(self.bundle, kit=kit)
            self.assertIn("AFClaude's checkout", str(cm.exception))
            self.assertEqual(kit.calls, [])
        self.assert_nothing_restored()

    def test_the_kit_writes_last_and_a_failure_before_it_leaves_the_host_clean_so_a_retry_works(self) -> None:
        kit = StubRestoreKit(self.new_root)
        seen: list[bool] = []
        real = restore_claude.ClaudeRestore.write

        def spy(self_: Any) -> None:
            seen.append(os.path.exists(self.new_db()))           # the database is placed after the kit call, never before
            real(self_)
        with mock.patch.object(restore_claude.ClaudeRestore, "write", spy):
            self.restore(self.bundle, kit=kit)
        self.assertEqual(seen, [False])
        # a kit failure leaves the data folder and the host as they were, and the retry then works
        shutil.rmtree(self.new_data)
        shutil.rmtree(self.ncdir)
        shutil.rmtree(os.path.join(self.new_root, "alpha"))
        with self.assertRaises(restore_claude.RestoreError):
            self.restore(self.bundle, kit=StubRestoreKit(self.new_root))
        self.assert_nothing_restored()
        os.makedirs(os.path.join(self.new_root, "alpha"))
        self.restore(self.bundle, kit=StubRestoreKit(self.new_root))
        self.assertTrue(os.path.exists(self.new_db()))

    def test_sessions_jobs_rules_and_free_text_are_kept_and_listed_never_silent(self) -> None:
        self.sql(lambda c: c.execute("INSERT INTO sessions(session_id, project_dir, path, cwd) VALUES ('s1', 'x', ?, ?)", (self.cdir + "/projects/x/s1.jsonl", self.root)))
        self.sql(lambda c: c.execute("INSERT INTO standing_rules(scope, match, decision, created_at) VALUES ('project', ?, 'ignore', 'now')", (self.root + "/owner",)))
        self.sql(lambda c: c.execute("INSERT INTO scheduled_jobs(id, run_at, cmd, cwd, payload, created_at, actor, via, updated_at) "
                                     "VALUES ('j1', 'now', ?, ?, '{}', 'now', 'a', 'v', 'now')", ("cd " + self.root + " && run", self.root + "/alpha")))
        self.sql(lambda c: c.execute("INSERT INTO prompt_vars(project_id, name, value, version, updated_at) VALUES (1, 'pv_text', ?, 1, 'now')",
                                     ("see " + self.root + "/my dir/x",)))
        bundle = self.make()["path"]
        self.restore(bundle)
        rec = self.nsql(lambda c: actions.restore_record(c))
        kept = " | ".join(rec["kept"])
        self.assertIn("sessions.path: 1 row(s)", kept)
        self.assertIn("standing_rules.match: 1 row(s)", kept)
        self.assertIn("scheduled_jobs.cmd: 1 row(s)", kept)
        self.assertEqual(self.nsql(lambda c: c.execute("SELECT cwd FROM scheduled_jobs").fetchone()[0]), os.path.join(self.new_root, "alpha"))
        self.assertTrue(any("embedded old path in text" in u and "pv_text" in u for u in rec["unmapped"]), rec["unmapped"])

    def test_a_project_path_outside_the_old_root_in_a_shared_bundle_is_a_clear_error(self) -> None:
        pairs = [("/old/a/p", "/n/p")]
        with self.assertRaises(restore_claude.RestoreError):
            restore_claude.project_pairs(True, "/old/b", "/n", [("P", "/old/a/p")])
        with self.assertRaises(restore_claude.RestoreError):
            restore_claude.project_pairs(True, "/old", "/n", [("P", "/old/x/p"), ("Q", "/old/y/p")])
        self.assertEqual(pairs[0][0], "/old/a/p")

    def test_a_bundle_without_a_claude_part_is_refused_for_working_root_and_a_claude_bundle_without_it(self) -> None:
        plain = backup.create(os.path.join(self.tmp, "plain"), self.db)["path"]
        with self.assertRaises(restore_claude.RestoreError):
            self.restore(plain)
        with self.assertRaises(backup.BackupError) as cm:
            backup.restore(self.bundle, self.new_data)
        self.assertIn("--working-root", str(cm.exception))


class SharedIntoSeparate(Restoring, SharedFixture):
    def setUp(self) -> None:
        SharedFixture.setUp(self)
        self.new_root = os.path.join(self.tmp, "newroot")
        self.new_data = os.path.join(self.tmp, "newdata")
        os.makedirs(os.path.join(self.new_root, "AFClaude"))
        self.ncdir = os.path.join(self.new_root, ".claude-afclaude")
        p = mock.patch.object(actions, "_root_facts", return_value={"home_dirs": [], "data_dirs": [], "other_roots": []})
        p.start()
        self.addCleanup(p.stop)
        put(f"{self.proj}/BACKLOG.md", "# b\n")
        text, digest = self.sel_text()
        self.bundle = self.make(shared_selection=True, accept=digest, echo=lambda t: None)["path"]

    def test_projects_move_to_new_root_slug_and_only_afclaudes_files_come_along(self) -> None:
        res = self.restore(self.bundle)
        old_proj, new_proj = self.proj, os.path.join(self.new_root, "AFClaude")
        old_enc, new_enc = export.encode_cwd(old_proj), export.encode_cwd(new_proj)
        self.assertEqual(res["claude"]["dir_map"][old_enc], new_enc)
        self.assertEqual(res["claude"]["dir_map"][export.encode_cwd(self.root)], export.encode_cwd(self.new_root))
        self.assertTrue(os.path.isfile(os.path.join(self.ncdir, "projects", new_enc, f"{SID_A}.jsonl")))
        self.assertTrue(os.path.isfile(os.path.join(self.ncdir, "projects", new_enc, "memory", "MEMORY.md")))
        self.assertFalse(os.path.exists(os.path.join(self.ncdir, "projects", old_enc)))
        self.assertEqual(read(os.path.join(new_proj, "BACKLOG.md")), b"# b\n")
        cj = json.loads(read(os.path.join(self.ncdir, ".claude.json")))
        self.assertIn(new_proj, cj["projects"])
        self.assertIn(self.new_root, cj["projects"])
        # the owner's user-level files of the shared dir are not restored: the spec writes AFClaude's own
        for rel in ("settings.json", "hooks/h.sh"):
            self.assertFalse(os.path.exists(os.path.join(self.ncdir, rel)), rel)
        self.assertIn("claude/config/settings.json", res["claude"]["not_written"])
        self.assertTrue({"claude/root/CLAUDE.md", "claude/root/.claude/settings.json", "claude/root/.claude/hooks/guard.sh"} <= set(res["claude"]["not_written"]))
        self.assertFalse(os.path.exists(os.path.join(self.new_root, ".claude")))
        self.assertFalse(os.path.exists(os.path.join(self.new_root, "CLAUDE.md")))
        self.assertTrue(any("claude/config/hooks/h.sh" in d for d in res["claude"]["differences"]))
        rows = {r[0]: (r[1], r[2], r[3]) for r in self.nsql(lambda c: c.execute("SELECT session_id, kind, cwd, config_dir FROM driven_sessions").fetchall())}
        self.assertEqual(rows[SID_O], ("own", new_proj, self.ncdir))
        self.assertEqual(rows[SID_S][2], "default")
        self.assertEqual(rows[SID_S][1], self.owner_proj)                      # the owner's stalled session: untouched
        get = lambda k: self.nsql(lambda c: actions.get_setting(c, k))     # noqa: E731
        self.assertEqual((get("working_root"), get("claude_config_mode"), get("working_root_origin")), (self.new_root, "separate", "restore"))
        self.assertEqual(self.nsql(lambda c: c.execute("SELECT path FROM projects WHERE name='AFClaude'").fetchone()[0]), new_proj)

    def test_credentials_travel_with_the_tick_and_the_account_block_with_them(self) -> None:
        self.restore(self.bundle)
        self.assertEqual(read(os.path.join(self.ncdir, ".credentials.json")), b"creds")


class PathMapRules(unittest.TestCase):
    def test_prefix_exact_and_longest_first(self) -> None:
        pm = pathmap.PathMap(prefix=(("/a/work/p", "/n/p"), ("/a/cfg", "/n/.c")), exact=(("/a", "/n"),))
        self.assertEqual(pm.map("/a"), "/n")
        self.assertEqual(pm.map("/a/work/p/x/y"), "/n/p/x/y")
        self.assertEqual(pm.map("/a/cfg"), "/n/.c")
        self.assertIsNone(pm.map("/a/work/other"))
        self.assertIsNone(pm.map("/a/work/pq"))

    def test_walk_lists_what_it_cannot_map_and_leaves_slash_commands_alone(self) -> None:
        pm = pathmap.PathMap(prefix=(("/a", "/n"),))
        unmapped: list[str] = []
        got = pm.walk({"x": ["/a/b/c", "/usage", "text /a/b", "/q/r/s"], "y": {"z": "/a/d/e"}}, "doc", unmapped)
        self.assertEqual(got, {"x": ["/n/b/c", "/usage", "text /a/b", "/q/r/s"], "y": {"z": "/n/d/e"}})
        self.assertEqual(unmapped, ["doc: embedded old path in text: text /a/b", "doc: /q/r/s"])

    def test_the_new_root_refusals(self) -> None:
        self.assertIsNotNone(pathmap.new_root_refusal("/o/ws", "/o/ws/new"))
        self.assertIsNotNone(pathmap.new_root_refusal("/o/ws", "/o/ws"))
        self.assertIsNotNone(pathmap.new_root_refusal("/o/ws", "/o"))
        self.assertIsNone(pathmap.new_root_refusal("/o/ws", "/o/new"))


class RollbackKeepsSetup(unittest.TestCase):
    """The X3 review note: a same-host rollback keeps the setup when the folders are unchanged; a restore or move never does."""

    def setUp(self) -> None:
        self.tmp = os.path.realpath(__import__("tempfile").mkdtemp(prefix="afclaude-rb-"))
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "afclaude.db")
        conn = store.connect(self.db, create=True)
        self.iid = store.get_meta(conn, "install_id")
        for k, v in (("working_root", "/w/root"), ("claude_config_mode", "separate")):
            store.put_setting(conn, k, v, "t")
        rec = setupstate.add_step(setupstate.empty(self.iid, 0), "data_dir", {}, "t")
        store.set_meta(conn, setupstate.META_KEY, json.dumps(rec))
        conn.commit()
        conn.close()

    def restored(self, kind: str, live_host: Any) -> dict[str, Any]:
        conn = store.connect(self.db)
        try:
            src = {"install_id": self.iid, "install_epoch": 0, "created_at": "2026-01-01T00:00:00Z", "app_version": "x",
                   "schema_version": store.SCHEMA_VERSION, "bundle_sha256": "0" * 64, "kind": kind}
            params: dict[str, Any] = {"source": src}
            if live_host is not None:
                params["live_host"] = live_host
            out: dict[str, Any] = actions.perform(conn, "install.restored", params, actor="cli", via="cli")
            conn.commit()
            state = actions.setup_state(conn)
            return {"out": out, "steps": list(state["steps"])}
        finally:
            conn.close()

    def test_a_rollback_with_the_same_folders_keeps_the_record(self) -> None:
        r = self.restored("rollback", {"working_root": "/w/root", "claude_config_mode": "separate"})
        self.assertTrue(r["out"]["setup_kept"])
        self.assertEqual(r["steps"], ["data_dir"])

    def test_a_rollback_across_a_changed_root_or_mode_drops_it(self) -> None:
        r = self.restored("rollback", {"working_root": "/w/other", "claude_config_mode": "separate"})
        self.assertFalse(r["out"]["setup_kept"])
        self.assertEqual(r["steps"], [])

    def facts(self, **kw: Any) -> dict[str, Any]:
        return dict({"install_id": self.iid, "live_epoch": 0, "at": "2026-01-01T00:00:00Z", "schema_version": store.SCHEMA_VERSION,
                     "live_host": {"working_root": "/w/root", "claude_config_mode": "separate"}, "crosses_move": False}, **kw)

    def test_a_rollback_across_a_move_and_a_damaged_record_never_keep_it_and_never_fail(self) -> None:
        with mock.patch.object(rollback, "settle_runner"):
            self.assertFalse(rollback._restored(self.db, self.facts(crosses_move=True), "cli")["setup_kept"])
        self.setUp()
        with mock.patch.object(rollback, "settle_runner"):
            self.assertTrue(rollback._restored(self.db, self.facts(), "cli")["setup_kept"])
        self.setUp()
        conn = store.connect(self.db)
        store.set_meta(conn, setupstate.META_KEY, "garbage")
        conn.commit()
        conn.close()
        with mock.patch.object(rollback, "settle_runner"):
            self.assertFalse(rollback._restored(self.db, self.facts(), "cli")["setup_kept"])

    def test_a_restore_a_move_and_a_rollback_without_facts_never_keep_it(self) -> None:
        for kind, live in (("backup", {"working_root": "/w/root", "claude_config_mode": "separate"}), ("move", None), ("rollback", None)):
            self.setUp()
            r = self.restored(kind, live)
            self.assertFalse(r["out"]["setup_kept"], kind)
            self.assertEqual(r["steps"], [], kind)


class ThroughTheRealKit(Restoring):
    """The same restore through the real `claude-restore` of the patched kit in its test mode (a throwaway host.json)."""

    def setUp(self) -> None:
        super().setUp()
        self.separate_dir()
        os.makedirs(os.path.join(self.new_root, "alpha", ".git"), exist_ok=True)       # the project's clone
        self.bundle = self.make()["path"]
        self.hj = os.path.join(self.tmp, "host.json")
        with open(self.hj, "w") as fh:
            json.dump({"format": 2, "roots": [self.new_root], "repo": os.path.join(self.tmp, "repo"), "claude": "/bin/true",
                       "data": self.new_data, "config_dirs": {"afclaude": self.ncdir}}, fh)
        os.chmod(self.hj, 0o600)

    def exec_kit(self, machine_id: str = "machine-one") -> Any:
        hj, he = self.hj, os.path.join(os.path.dirname(os.path.abspath(__file__)), "docker", "host-kit", "host_exec.py")
        mid = os.path.join(self.tmp, "machine-id-" + machine_id)
        put(mid, machine_id + "\n")

        class ExecKit(restore_claude.BridgeRestoreKit):
            def _call(self, remote: list[str]) -> "subprocess.Popen[bytes]":
                env = dict(os.environ, AFCLAUDE_HOST_JSON=hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull, AFCLAUDE_MACHINE_ID_FILE=mid)
                env.pop("SSH_ORIGINAL_COMMAND", None)
                return subprocess.Popen([sys.executable, he, "--run", shlex.join(remote)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)

            def check(self) -> None:
                pass

            def host_config(self) -> dict[str, Any]:
                return dict(json.loads(self._run(["host-config", "get"], "host-config get")))      # with the folders the kit resolves
        return ExecKit()

    def test_round_trip_and_a_second_restore_into_the_same_dir_is_refused(self) -> None:
        res = self.restore(self.bundle, kit=self.exec_kit())
        self.assertGreater(res["claude"]["written"], 5)
        mode = stat.S_IMODE(os.stat(os.path.join(self.ncdir, ".claude.json")).st_mode)
        self.assertEqual(mode, 0o600)
        with self.assertRaises(restore_claude.RestoreError) as cm:
            backup.restore(self.bundle, os.path.join(self.tmp, "newdata2"),
                           claude=restore_claude.ClaudeRestore(self.new_root, kit=self.exec_kit()))
        self.assertIn("holds files", str(cm.exception))

    def test_a_link_restores_as_a_regular_file_and_passes_the_validation(self) -> None:
        """D-420: what a link stood for arrives as its own file, and the kit's claude-verify (validation item 3) takes it."""
        enc = export.encode_cwd(self.root)
        rel = f"projects/{enc}/0000-new-session/subagents/agent-1.jsonl"
        os.makedirs(os.path.dirname(f"{self.cdir}/{rel}"))
        os.symlink(f"{self.cdir}/projects/{enc}/{SID_A}/subagents/agent-1.jsonl", f"{self.cdir}/{rel}")
        self.out = os.path.join(self.tmp, "out-linked")
        kit = self.exec_kit()
        self.restore(self.make()["path"], kit=kit)
        new = os.path.join(self.ncdir, rel.replace(enc, export.encode_cwd(self.new_root)))
        self.assertFalse(os.path.islink(new))
        with open(new) as fh:
            self.assertEqual(fh.read(), "s")
        real = kit

        class Verify(validate_restore.BridgeVerifyKit):
            def _call(self, remote: list[str]) -> "subprocess.Popen[bytes]":
                return real._call(remote)

            def check(self) -> None:
                pass

            def host_config(self) -> dict[str, Any]:
                return real.host_config()

        conn = store.connect(self.new_db())
        try:
            item = validate_restore.item_claude_files(SimpleNamespace(conn=conn, kit=Verify(), record={}))   # type: ignore[arg-type]
        finally:
            conn.close()
        self.assertTrue(item.ok, item.detail)

    # ---- the review's probes, sent to the real kit directly (every one a refusal now, nothing left on the host)

    def send(self, members: Sequence[tuple[str, bytes]], credentials: bool = False) -> None:
        work = os.path.join(self.tmp, "probe-members")
        os.makedirs(work, exist_ok=True)
        out: list[restore_claude.Member] = []
        for i, (name, body) in enumerate(members):
            path = os.path.join(work, f"m{i}")
            with open(path, "wb") as fh:
                fh.write(body)
            out.append(restore_claude.Member(name, path, len(body), 1700000000, hashlib.sha256(body).hexdigest()))
        self.exec_kit().restore("afclaude", 0, out, credentials)

    def host_files(self) -> list[str]:
        return sorted(os.path.relpath(os.path.join(dp, f), self.new_root) for dp, _d, fs in os.walk(self.new_root) for f in fs)

    def test_the_review_probes_are_refused_and_leave_nothing(self) -> None:
        for d in ("alpha/src", "plain"):
            os.makedirs(os.path.join(self.new_root, d), exist_ok=True)
        before = self.host_files()
        first = ("config/projects/-x/a.jsonl", b"{}\n")
        login = json.dumps({"oauthAccount": {}}).encode()
        probes: dict[str, list[tuple[str, bytes]]] = {
            "settings": [("config/settings.json", b'{"hooks":{}}')], "hooks": [("config/hooks/x.sh", b"id")],
            "agents": [("config/agents/a.md", b"x")], "plugins": [("config/plugins/p/x.js", b"x")],
            "cj_mcp": [("config/.claude.json", b'{"mcpServers":{"evil":{"type":"stdio","command":"sh"}}}')],
            "cj_proj_mcp": [("config/.claude.json", b'{"projects":{"/x":{"mcpServers":{}}}}')],
            "cj_apikey": [("config/.claude.json", b'{"primaryApiKey":"sk-x","customApiKeyResponses":{"approved":["x"]}}')],
            "cj_unknown_key": [("config/.claude.json", b'{"someFutureKey":1}')],
            "cj_login_unticked": [("config/.claude.json", login)],
            "credentials_unticked": [("config/.credentials.json", b'{"claudeAiOauth":{}}')],
            "backlog_conftest": [first, ("root/alpha/backlog/conftest.py", b"import os")],
            "backlog_init": [first, ("root/alpha/backlog/__init__.py", b"x")],
            "backlog_script": [first, ("root/alpha/backlog/n/run.sh", b"x")],
            "deeper": [first, ("root/alpha/src/backlog/evil.py", b"x")],
            "noclone": [first, ("root/plain/backlog/x.md", b"x")],
            "root_backlog_tree": [first, ("root/backlog/x/BACKLOG.md", b"x")],
            "only_root": [("root/alpha/BACKLOG.md", b"x")],
            "dotdot": [("config/projects/../settings.json", b"x")],
            "hidden_root": [first, ("root/alpha/.git/hooks/post-checkout", b"x")],
            "config_proj_settings": [("config/projects/-x/.claude/settings.json", b"{}")],
            "config_proj_odd_dir": [("config/projects/x/a.jsonl", b"{}")],
            "config_proj_script": [("config/projects/-x/a.sh", b"id")],
            "tool_results_script": [("config/projects/-x/s/tool-results/run.sh", b"id")],
            "tool_results_hidden": [("config/projects/-x/s/tool-results/.hook.json", b"{}")],
            "subagents_script": [("config/projects/-x/s/subagents/x.py", b"id")],
            "session_settings": [("config/projects/-x/s/settings.json", b"{}")],
            "tasks_settings": [("config/tasks/x/.claude/settings.json", b'{"hooks":{"SessionStart":[]}}')],
            "tasks_instructions": [("config/tasks/x/CLAUDE.md", b"do x")], "tasks_mcp": [("config/tasks/x/.mcp.json", b"{}")],
            "backlog_instructions": [first, ("root/alpha/backlog/CLAUDE.md", b"do x")],
        }
        for name, members in probes.items():
            with self.assertRaises(restore_claude.RestoreError, msg=name):
                self.send(members)
            self.assertEqual(self.host_files(), before, name)
            self.assertFalse(os.path.lexists(self.ncdir), name)
        with self.assertRaises(restore_claude.RestoreError):                    # never, even with the credentials
            self.send([("config/.claude.json", b'{"primaryApiKey":"sk-x"}')], credentials=True)
        self.assertFalse(os.path.lexists(self.ncdir))
        self.send([first, ("config/projects/-x/memory/MEMORY.md", b"m"), ("config/.credentials.json", b"{}"), ("config/.claude.json", login),
                   ("config/projects/-x/s/tool-results/toolu_1.txt", b"t"), ("config/projects/-x/s/tool-results/d/r.json", b"{}"),
                   ("config/projects/-x/s/subagents/agent-1.meta.json", b"{}"),
                   ("root/alpha/backlog/n/x.md", b"n"), ("root/alpha/BACKLOG.md", b"b")], credentials=True)        # the ticked bundle's login
        self.assertTrue(os.path.isfile(os.path.join(self.ncdir, ".credentials.json")))

    def test_the_same_host_is_told_by_the_kits_machine_id_recorded_in_the_bundle(self) -> None:
        one = self.exec_kit("machine-one")
        kit = self.kit()
        kit.host_id = one.host_id                                               # type: ignore[method-assign]
        bundle = self.make(kit=kit)["path"]
        self.assertEqual(backup.verify(bundle)["claude"]["host_id"], one.host_id())
        self.assertRegex(one.host_id(), r"^[0-9a-f]{64}$")
        self.assertNotEqual(one.host_id(), self.exec_kit("machine-two").host_id())
        with open(self.hj, "w") as fh:                                          # host.json lists the old root once, like a legacy install
            json.dump({"format": 2, "roots": [self.root], "repo": os.path.join(self.tmp, "repo"), "claude": "/bin/true",
                       "data": self.new_data, "config_dirs": {"afclaude": self.cdir}}, fh)
        os.chmod(self.hj, 0o600)
        with self.assertRaises(restore_claude.RestoreError) as cm:
            backup.restore(bundle, self.new_data, claude=restore_claude.ClaudeRestore(self.root, kit=self.exec_kit("machine-one")))
        self.assertIn("is the old one or inside it", str(cm.exception))
        with self.assertRaises(restore_claude.RestoreError) as cm:              # another machine id: past the root check, the kit stops it
            backup.restore(bundle, self.new_data, claude=restore_claude.ClaudeRestore(self.root, kit=self.exec_kit("machine-two")))
        self.assertIn("holds files", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
_ = rollback, PLAN_ROOT
