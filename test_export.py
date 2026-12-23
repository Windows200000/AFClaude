#!/usr/bin/env python3
"""Tests for the `claude/` part of the export bundle (export.py, phase 5d step X4 of docs/phase5d_plan.md §5; D-165, D-174,
D-161, D-181, D-235). The host kit is a stub over temporary directories (the real kit commands are tested with
test_host_kit_claude_export.py): fixture config dirs in both modes, the AFClaude sessions of the shared dir
only (a foreign session in the same project dir stays out), every exclude, credentials on and off (the account block
follows the tick), the purge cross-check (a planted unknown file, a path outside the dir), a file that changes under the
read, a symlink, the manifest, verify, the guide, and a kit that lacks the commands. Temp DBs and directories only; no
process is signalled."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import unittest
from typing import Any
from unittest import mock

import actions
import afclaude
import backup
import export
import host
import store

SID_A = "aaaaaaaa-0000-4000-8000-00000000000a"      # an AFClaude session (task-manager of the registry)
SID_B = "bbbbbbbb-0000-4000-8000-00000000000b"      # an AFClaude session (driven, kind review)
SID_F = "ffffffff-0000-4000-8000-00000000000f"      # a foreign session in the same project dir
SID_S = "55555555-0000-4000-8000-000000000005"      # the owner's stalled session
SID_N = "99999999-0000-4000-8000-000000000009"      # an AFClaude session with no transcript on the host
SID_O = "00000000-0000-4000-8000-0000000000a0"      # a driven session of kind `own` (AFClaude's)
SID_R = "22222222-0000-4000-8000-000000000002"      # another session of the owner, in the root dir
SID_L = "11111111-0000-4000-8000-0000000000a1"      # a row of a legacy kind
HOST_A = hashlib.sha256(b"host-a").hexdigest()       # the stub kit's host identity (kit 12: the hash of the machine id)
ACCOUNT = {"oauthAccount": {"emailAddress": "someone@example.invalid"}, "userID": "u" * 8}


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def put(path: str, data: Any = b"x") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())


class StubKit:
    """The host kit over two local directories: what the real kit does (list without following links, tar with the
    sha256 of each file) without ssh. `purge_extra`: more items the stub's purge plan lists (kind, path under the base)."""

    def __init__(self, config: str, root: str, cid: str = "afc", roots: list[str] | None = None, shared: bool = False) -> None:
        self.config, self.root, self.cid, self.shared = config, root, cid, shared
        self.roots = roots or [root]
        self.purge_extra: list[tuple[str, str]] = []
        self.purged: list[str] = []
        self.version = "2.1.353 (Claude Code)"
        self.checked = False

    def check(self) -> None:
        self.checked = True

    def host_config(self) -> dict[str, Any]:
        return {"roots": self.roots, "config_dirs": {} if self.shared else {self.cid: self.config}}

    def _base(self, scope: export.Scope) -> str:
        return self.root if scope.kind == "root" else self.config

    def listing(self, scope: export.Scope, prefixes: Any = ()) -> export.Listing:
        if scope.kind == "root" and not prefixes:                    # as the real kit (host_exec.export_list)
            raise export.ExportError("claude-export list root failed on the host, rc 126: a root listing needs prefixes")
        base = self._base(scope)
        if scope.kind == "json":
            p = os.path.join(base, ".claude.json")
            ents = [export.Entry(".claude.json", "f", os.path.getsize(p), int(os.path.getmtime(p)))] if os.path.exists(p) else []
            return export.Listing(base, ents)
        ents = []
        for dp, dns, fns in os.walk(base):
            for n in dns + fns:
                full = os.path.join(dp, n)
                rel = os.path.relpath(full, base)
                if prefixes and not any(rel == q or rel.startswith(q + "/") or q.startswith(rel + "/") for q in prefixes):
                    continue
                st = os.lstat(full)
                if os.path.islink(full):
                    ents.append(export.Entry(rel, "l", 0, int(st.st_mtime), os.readlink(full)))
                elif os.path.isdir(full):
                    ents.append(export.Entry(rel, "d", 0, int(st.st_mtime)))
                else:
                    ents.append(export.Entry(rel, "f", st.st_size, int(st.st_mtime)))
        return export.Listing(base, ents)

    def fetch(self, scope: export.Scope, paths: Any, dest: str) -> dict[str, export.Fetched]:
        base = self._base(scope)
        out: dict[str, export.Fetched] = {}
        os.makedirs(dest, exist_ok=True)
        for i, p in enumerate(paths):
            full = os.path.join(base, p)
            assert not os.path.islink(full), p
            with open(full, "rb") as fh:
                data = fh.read()
            local = os.path.join(dest, f"{i:07d}")
            put(local, data)
            out[p] = export.Fetched(local, sha(data), len(data), int(os.path.getmtime(full)))
        return out

    def purge_plan(self, config_id: str, path: str) -> str:
        self.purged.append(path)
        enc = export.encode_cwd(path)
        base = self.config
        items = []
        if os.path.isdir(os.path.join(base, "projects", enc)):
            items.append(("dir", f"{base}/projects/{enc}"))
            items.append(("config", f'projects["{path}"]'))
        if items and os.path.exists(os.path.join(base, "history.jsonl")):
            items.append(("filter", f"{base}/history.jsonl"))
        items += [(k, f"{base}/{p}" if not p.startswith("/") else p) for k, p in self.purge_extra]
        if not items:
            return f"No Claude Code project data found for {path} under {base}.\n"
        lines = [f"Purge plan for {path}:", ""]
        for k, t in items:
            lines += [f"  {k + ':':<7} {t}", "           something"]
        return "\n".join(lines + ["", f"Dry run: {len(items)} item(s) would be deleted.", ""])

    def claude_version(self) -> str:
        return self.version

    def host_id(self) -> str:
        return HOST_A


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="afclaude-export-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "workroot")
        self.cdir = os.path.join(self.root, ".claude-afclaude")        # separate mode's config dir
        self.out = os.path.join(self.tmp, "out")
        self.db = os.path.join(self.tmp, "data", "afclaude.db")
        os.makedirs(os.path.dirname(self.db))
        os.makedirs(self.root)
        conn = store.connect(self.db, create=True)
        try:
            actions.perform(conn, "task.add", {"title": "t", "project": "P"}, actor="cli", via="cli")
            actions.perform(conn, "setting.set", {"key": "working_root", "value": self.root}, actor="cli", via="cli")
            conn.commit()
        finally:
            conn.close()

    def sql(self, fn: Any) -> Any:
        conn = store.connect(self.db)
        try:
            r = fn(conn)
            conn.commit()
            return r
        finally:
            conn.close()

    def setting(self, key: str, value: Any) -> None:
        self.sql(lambda c: actions.perform(c, "setting.set", {"key": key, "value": value}, actor="cli", via="cli"))

    # ---- fixtures: the config dir of each mode
    def separate_dir(self) -> None:
        d = self.cdir
        enc = export.encode_cwd(self.root)
        put(f"{d}/projects/{enc}/{SID_A}.jsonl", '{"type":"user","version":"2.1.353"}\n')
        put(f"{d}/projects/{enc}/{SID_A}/subagents/agent-1.jsonl", "s")
        put(f"{d}/projects/{enc}/memory/MEMORY.md", "m")
        put(f"{d}/settings.json", '{"cleanupPeriodDays": 90}')
        put(f"{d}/history.jsonl", '{"display":"a","project":"/x/one"}\n{"display":"b","project":"/x/two"}\n')
        put(f"{d}/hooks/guard.sh", "#!/bin/sh\n")
        put(f"{d}/file-history/{SID_A}/00000000000000f1@v1", "h")
        put(f"{d}/plans/p.md", "an unknown state dir goes along by default")
        put(f"{d}/.credentials.json", '{"claudeAiOauth": {"accessToken": "secret"}}')
        put(f"{d}/.claude.json", json.dumps({**ACCOUNT, "hasCompletedOnboarding": True, "theme": "dark",
                                             "githubRepoPaths": {"acme/proj": [self.root]},
                                             "projects": {self.root: {"hasTrustDialogAccepted": True}}}))
        for ex in ("cache/c", "paste-cache/p", "image-cache/i", "shell-snapshots/s", "session-env/e/x", "debug/d", "backups/.claude.json.backup.1",
                   "statsig/s", "logs/l", "todos/t.json", "sessions/123.json", "remote-settings.json", "remote-settings.json.stamp",
                   "policy-limits.json", "stats-cache.json", "daemon.log", "plugins/x.lock", "daemon/control.key", "bridge-spawn/b",
                   "jobs/j.json"):
            put(f"{d}/{ex}", "junk")
        put(f"{self.root}/CLAUDE.md", "root rules")
        put(f"{self.root}/repo/big.txt", "a repo: never listed or copied")

    def kit(self, **kw: Any) -> StubKit:
        return StubKit(self.cdir, self.root, **kw)

    def make(self, kit: Any = None, **kw: Any) -> dict[str, Any]:
        return export.make(self.out, db=self.db, kit=kit or self.kit(), **kw)

    def members(self, bundle: str) -> dict[str, bytes]:
        with tarfile.open(bundle, "r:gz") as tar:
            return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}   # type: ignore[union-attr]


class Separate(Fixture):
    def setUp(self) -> None:
        super().setUp()
        self.separate_dir()

    def test_the_api_keys_are_never_exported_even_with_the_credentials(self) -> None:
        """D-401: primaryApiKey and customApiKeyResponses stay on the host; the login (oauthAccount) still goes with the tick."""
        put(f"{self.cdir}/.claude.json", json.dumps({**ACCOUNT, "primaryApiKey": "sk-x", "customApiKeyResponses": {"approved": ["x"]},
                                                     "projects": {self.root: {"hasTrustDialogAccepted": True}}}))
        for creds in (True, False):
            cj = json.loads(self.members(self.make(credentials=creds)["path"])["claude/config/.claude.json"])
            self.assertFalse({"primaryApiKey", "customApiKeyResponses"} & set(cj), creds)
            self.assertEqual("oauthAccount" in cj, creds)
        data = {**ACCOUNT, "primaryApiKey": "sk-x", "customApiKeyResponses": {}}
        self.assertFalse({"primaryApiKey", "customApiKeyResponses"} & set(export.transform_claude_json(data, "shared", True, [], [])))

    def test_export_with_credentials_verifies_and_the_manifest_is_complete(self) -> None:
        kit = self.kit()
        r = self.make(kit)
        self.assertTrue(kit.checked)
        self.assertIn("afclaude-export-", os.path.basename(r["path"]))
        m = backup.verify(r["path"])
        self.assertEqual((m["kind"], m["format_version"]), ("export", 3))
        c = m["claude"]
        self.assertEqual((c["mode"], c["old_config_dir"], c["old_root"], c["credentials"], c["claude_version"]),
                         ("separate", self.cdir, self.root, True, "2.1.353"))
        mem = self.members(r["path"])
        self.assertEqual(sorted(n for n in mem if n.startswith("claude/")), sorted(f["member"] for f in c["files"]))
        for f in c["files"]:
            self.assertEqual((f["sha256"], f["size"]), (sha(mem[f["member"]]), len(mem[f["member"]])), f["member"])
            self.assertEqual(m["files"][f["member"]], {k: f[k] for k in ("sha256", "size", "mtime")})
        self.assertIn("claude/config/.credentials.json", mem)
        self.assertIn("oauthAccount", json.loads(mem["claude/config/.claude.json"]))
        self.assertEqual(mem["claude/root/CLAUDE.md"], b"root rules")
        self.assertIn("claude/config/plans/p.md", mem)                       # new state goes along by default
        self.assertEqual(mem["claude/config/history.jsonl"].count(b"\n"), 2)   # separate mode: the whole prompt history (D-392)
        self.assertIn("claude/config/projects/%s/memory/MEMORY.md" % export.encode_cwd(self.root), mem)
        self.assertFalse([n for n in mem if "/repo/" in n])                  # the root is not copied, only its CLAUDE.md
        self.assertEqual(c["repos"][0]["project"] if c["repos"] else None, None)   # no registered project here
        self.assertIn("GUIDE.md", mem)
        self.assertEqual(mem["GUIDE.md"].decode(), export.guide(m))

    def test_every_exclude_is_left_out_and_each_has_its_reason(self) -> None:
        r = self.make()
        mem = self.members(r["path"])
        for ex in ("cache/", "paste-cache/", "image-cache/", "shell-snapshots/", "session-env/", "debug/", "backups/", "statsig/",
                   "logs/", "todos/", "sessions/", "remote-settings", "policy-limits", "stats-cache.json", "daemon.log", ".lock",
                   "daemon/", "bridge-spawn/", "jobs/"):
            self.assertFalse([n for n in mem if ex in n], ex)
        excl = {e["path"]: e["reason"] for e in backup.verify(r["path"])["claude"]["excluded"]}
        for top in ("cache", "sessions", "todos", "remote-settings.json", "plugins/x.lock", "daemon.log"):
            self.assertTrue(excl.get(top) or excl.get("plugins/x.lock"), top)
        self.assertTrue(all(":" in why for why in excl.values()))
        self.assertEqual(export.exclusion("plugins/deep/a.lock"), export.EXCLUDES[-1].reason)
        self.assertIsNone(export.exclusion("plans/p.md"))
        self.assertIsNone(export.exclusion("projects/x/cache/y"))          # `cache` is a top-level rule only

    def test_without_credentials_the_file_and_the_account_block_are_left_out(self) -> None:
        r = self.make(credentials=False)
        mem = self.members(r["path"])
        self.assertNotIn("claude/config/.credentials.json", mem)
        cj = json.loads(mem["claude/config/.claude.json"])
        self.assertFalse(set(export.ACCOUNT_KEYS) & set(cj))
        self.assertEqual(cj["hasCompletedOnboarding"], True)
        m = backup.verify(r["path"])
        self.assertFalse(m["claude"]["credentials"])
        self.assertIn("no credentials", export.guide(m))
        self.assertTrue(any(e["reason"] == export.UNTICKED_REASON for e in m["claude"]["excluded"]))

    def test_verify_refuses_an_account_block_in_a_no_credentials_export(self) -> None:
        r = self.make(credentials=False)
        self.assertRaises(export.ExportError, export.check_claude_json, json.dumps(ACCOUNT).encode(), False)
        export.check_claude_json(json.dumps(ACCOUNT).encode(), True)
        self.assertTrue(r)

    def test_a_symlink_that_is_not_excluded_stops_the_export_and_an_excluded_one_does_not(self) -> None:
        os.symlink("/etc", f"{self.cdir}/projects-link")
        with self.assertRaises(export.ExportError) as cm:
            self.make()
        self.assertIn("projects-link", str(cm.exception))
        self.assertIn("symlink", str(cm.exception))
        os.unlink(f"{self.cdir}/projects-link")
        os.symlink("/etc", f"{self.cdir}/cache/ext")               # inside an excluded dir: never read
        self.assertTrue(self.make()["path"])

    def test_the_cross_check_needs_a_path_for_every_project_dir_and_refuses_an_item_outside_the_dir(self) -> None:
        put(f"{self.cdir}/projects/-unknown-dir/x.jsonl", "x")
        with self.assertRaises(export.ExportError) as cm:
            self.make()
        self.assertIn("projects/-unknown-dir", str(cm.exception))
        shutil.rmtree(f"{self.cdir}/projects/-unknown-dir")
        kit = self.kit()
        kit.purge_extra = [("dir", "/somewhere/else/projects/x")]
        with self.assertRaises(export.ExportError) as cm:
            self.make(kit)
        self.assertIn("outside the config dir", str(cm.exception))
        self.assertEqual(os.listdir(self.out) if os.path.isdir(self.out) else [], [])      # nothing left behind

    def test_the_selection_is_checked_against_the_purge_plan_per_project_path(self) -> None:
        kit = self.kit()
        self.make(kit)
        self.assertEqual(kit.purged, [self.root])

    def test_live_transcripts_are_named_in_the_manifest(self) -> None:
        self.sql(lambda c: store.upsert_driven_session(c, SID_A, kind="review", tmux="afc-x", config_dir=self.cdir, cwd=self.root))
        m = backup.verify(self.make()["path"])
        self.assertEqual(m["claude"]["live_transcripts"]["sessions"], [SID_A])
        self.assertIn("mid-turn", m["claude"]["live_transcripts"]["note"])

    def test_a_working_root_that_is_not_a_host_root_is_refused(self) -> None:
        with self.assertRaises(export.ExportError) as cm:
            self.make(self.kit(roots=["/other"]))
        self.assertIn("host.json's roots", str(cm.exception))

    def test_a_config_dir_the_host_does_not_list_is_refused(self) -> None:
        kit = self.kit()
        kit.host_config = lambda: {"roots": [self.root], "config_dirs": {}}      # type: ignore[method-assign]
        with self.assertRaises(export.ExportError) as cm:
            self.make(kit)
        self.assertIn("config_dirs", str(cm.exception))

    def test_a_restore_refuses_an_export_bundle_until_the_claude_restore_exists(self) -> None:
        r = self.make()
        with self.assertRaises(backup.BackupError) as cm:
            backup.restore(r["path"], os.path.join(self.tmp, "into"))
        self.assertIn("X5", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "into", "afclaude.db")))

    def test_verify_catches_a_damaged_claude_member_and_a_forged_guide(self) -> None:
        r = self.make()
        for victim, change in (("claude/config/settings.json", b'{"cleanupPeriodDays": 1}'), ("GUIDE.md", b"# other\n")):
            bad = os.path.join(self.tmp, "bad.tar.gz")
            with tarfile.open(r["path"], "r:gz") as src, tarfile.open(bad, "w:gz") as dst:
                for mi in src.getmembers():
                    data = src.extractfile(mi).read()      # type: ignore[union-attr]
                    if mi.name == victim:
                        data = change
                    mi.size = len(data)
                    dst.addfile(mi, io.BytesIO(data))
            with self.assertRaises(backup.BackupError):
                backup.verify(bad)
            os.unlink(bad)

    def repack(self, bundle: str, member: str, data: bytes, manifest_fix: Any = None) -> str:
        """A copy of the bundle with one member replaced (manifest entries updated to match) and the manifest optionally changed."""
        out = os.path.join(self.tmp, "repacked.tar.gz")
        with tarfile.open(bundle, "r:gz") as src:
            m = json.loads(src.extractfile(backup.MANIFEST).read())      # type: ignore[union-attr]
            entry = {"sha256": sha(data), "size": len(data)}
            m["files"][member].update(entry)
            for f in m["claude"]["files"]:
                if f["member"] == member:
                    f.update(entry)
            if manifest_fix:
                manifest_fix(m)
            with tarfile.open(out, "w:gz") as dst:
                for mi in src.getmembers():
                    body = src.extractfile(mi).read()      # type: ignore[union-attr]
                    if mi.name == member:
                        body = data
                    if mi.name == backup.MANIFEST:
                        body = json.dumps(m).encode()
                    mi.size = len(body)
                    dst.addfile(mi, io.BytesIO(body))
        return out

    def test_verify_refuses_an_account_block_in_the_claude_json_of_a_no_credentials_bundle(self) -> None:
        r = self.make(credentials=False)
        mem = self.members(r["path"])
        cj = json.loads(mem["claude/config/.claude.json"])
        cj.update(ACCOUNT)
        bad = self.repack(r["path"], "claude/config/.claude.json", json.dumps(cj).encode())
        with self.assertRaises(backup.BackupError) as cm:
            backup.verify(bad)
        self.assertIn("account block", str(cm.exception))
        ok = self.make(credentials=True)
        self.assertTrue(backup.verify(ok["path"]))

    def test_a_malformed_claude_section_is_a_refusal_not_a_crash(self) -> None:
        r = self.make()
        for fix in (lambda m: m["claude"]["files"].__setitem__(0, {"member": ["x"]}),
                    lambda m: m["claude"].update(files=[1]),
                    lambda m: m["claude"].update(selection=[])):
            bad = self.repack(r["path"], "GUIDE.md", self.members(r["path"])["GUIDE.md"], fix)
            with self.assertRaises(backup.BackupError, msg=str(fix)):
                backup.verify(bad)
        self.assertRaises(export.ExportError, export.check_section, {"mode": "separate"}, {})

    def test_an_edited_guide_with_a_matching_sha_still_verifies(self) -> None:
        r = self.make()
        edited = self.repack(r["path"], "GUIDE.md", b"# a later wording\n")
        self.assertEqual(backup.verify(edited)["kind"], "export")         # the sha256 covers it; no regeneration (code may reword it later)

    def test_the_manifest_claude_section_must_match_the_files(self) -> None:
        m = backup.verify(self.make()["path"])
        files = m["files"]
        export.check_section(m["claude"], files)
        for mutate in (lambda c: c.update(credentials="yes"), lambda c: c["files"].pop(), lambda c: c.update(mode="x"),
                       lambda c: c["files"][0].update(sha256="0" * 64), lambda c: c.pop("repos")):
            c = json.loads(json.dumps(m["claude"]))
            mutate(c)
            with self.assertRaises(export.ExportError):
                export.check_section(c, files)

    def test_the_guide_renders_from_a_manifest_and_the_command_prints_it(self) -> None:
        r = self.make()
        m = backup.verify(r["path"])
        text = export.guide(m)
        for needle in ("# Reinstate guide", "2.1.353", self.root, "contains the Claude login", export.LOGIN_WARNING, "one short message", "## Steps", "9. **The install starts paused**",
                       "a bundle whose name ends in `.enc` is password-protected", "not built yet"):
            self.assertIn(needle, text.replace("A bundle", "a bundle"))
        self.assertNotIn("not password-protected yet", text)
        self.assertEqual(export.guide_of_bundle(r["path"]), text)
        with mock.patch("builtins.print") as pr:
            self.assertEqual(export.main(["guide", r["path"]]), 0)
        self.assertEqual(pr.call_args[0][0], text)
        backup_dir = os.path.join(self.tmp, "plain")
        plain = backup.create(backup_dir, self.db)
        with self.assertRaises(export.ExportError):
            export.guide_of_bundle(plain["path"])

    def test_a_daily_bundle_is_unchanged_by_the_export_code(self) -> None:
        plain = backup.create(os.path.join(self.tmp, "plain"), self.db)
        self.assertEqual((plain["manifest"]["format_version"], "claude" in plain["manifest"]), (2, False))
        self.assertEqual(backup.verify(plain["path"])["kind"], "backup")
        with self.assertRaises(backup.BackupError):
            backup.create(os.path.join(self.tmp, "plain2"), self.db, kind="export")


class Links(Fixture):
    """D-420: a link that ends at a file inside the config dir's projects/ travels as that file; every other link stops the export."""

    def setUp(self) -> None:
        super().setUp()
        self.separate_dir()
        self.enc = export.encode_cwd(self.root)
        self.sub = f"{self.cdir}/projects/{self.enc}/{SID_A}/subagents"

    def link(self, target: str, rel: str) -> str:
        path = f"{self.cdir}/{rel}"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(target, path)
        return rel

    def test_a_link_to_a_transcript_in_the_config_dir_is_carried_as_its_content(self) -> None:
        here, there = f"projects/{self.enc}/{SID_A}/subagents", f"projects/{self.enc}/0000-new-session/subagents"
        near = self.link("agent-1.jsonl", f"{here}/agent-2.jsonl")                            # same folder, relative
        far = self.link(f"{self.sub}/agent-1.jsonl", f"{there}/agent-1.jsonl")                # as Claude Code makes it after /clear
        chain = self.link(f"../../{SID_A}/subagents/agent-2.jsonl", f"{there}/agent-2.jsonl")  # a link to a link
        said: list[str] = []
        r = self.make(echo=said.append)
        mem, m = self.members(r["path"]), backup.verify(r["path"])
        rows = {f["path"]: f for f in m["claude"]["files"]}
        for rel in (near, far, chain):
            self.assertEqual(mem[f"claude/config/{rel}"], b"s")
            self.assertEqual((rows[rel]["sha256"], rows[rel]["size"]), (sha(b"s"), 1))
        target = f"{here}/agent-1.jsonl"
        for rel in (near, far, chain):
            self.assertIn(f"Link copied as a regular file: {rel} -> {target}", said)

    def test_a_link_that_leaves_projects_or_ends_at_no_file_stops_the_export(self) -> None:
        here = f"projects/{self.enc}/{SID_A}/subagents"
        self.link(f"../projects/{self.enc}/{SID_A}.jsonl", "cache/back")        # in an excluded dir: the way there leaves projects/
        for target in ("/etc/passwd", "missing.jsonl", self.sub, "agent-1.jsonl/", "../../../../history.jsonl",
                       "../../../../cache/back", "a.jsonl", f"{self.cdir}-other/projects/x.jsonl"):
            with self.subTest(target=target):
                rel = self.link(target, f"{here}/a.jsonl")
                with self.assertRaises(export.ExportError) as cm:
                    self.make()
                self.assertIn(f"config/{rel} is a symlink to {target}", str(cm.exception))
                os.unlink(f"{self.cdir}/{rel}")
        self.link("b.jsonl", f"{here}/a.jsonl")                                  # a chain whose second link leaves
        self.link("/etc/passwd", f"{here}/b.jsonl")
        with self.assertRaisesRegex(export.ExportError, "a.jsonl is a symlink to b.jsonl"):
            self.make()
        self.assertEqual(os.listdir(self.out) if os.path.isdir(self.out) else [], [])

    def test_an_unreadable_target_stops_the_export_naming_the_link(self) -> None:
        here = f"projects/{self.enc}/{SID_A}/subagents"
        self.link("agent-1.jsonl", f"{here}/agent-2.jsonl")
        kit = self.kit()
        real = kit.fetch

        def unreadable(scope: export.Scope, paths: Any, dest: str) -> dict[str, export.Fetched]:
            if f"{here}/agent-1.jsonl" in paths:
                raise export.ExportError(f"claude-export: {here}/agent-1.jsonl: Permission denied")
            return real(scope, paths, dest)

        with mock.patch.object(kit, "fetch", side_effect=unreadable):
            with self.assertRaisesRegex(export.ExportError, "Permission denied .the target of the link config/.*/agent-2.jsonl ->"):
                self.make(kit=kit)


class SharedLayout:
    """The shared default dir's fixture (a mixin: needs tmp, root, db, sql() and setting() of the class it is mixed into;
    test_move_claude.py builds the same layout under a move)."""
    tmp: str
    root: str
    db: str
    cdir: str
    sql: Any
    setting: Any
    project_name = "AFClaude"

    def build_shared(self) -> None:
        self.setting("claude_config_mode", "shared")
        self.cdir = os.path.join(self.tmp, "home", ".claude")                  # the default dir
        self.proj = os.path.join(self.root, "work", "AFClaude")
        self.owner_proj = os.path.join(self.root, "owner-proj")
        enc_root, enc_proj = export.encode_cwd(self.root), export.encode_cwd(self.proj)
        d = self.cdir
        put(f"{d}/projects/{enc_proj}/{SID_A}.jsonl", "a")
        put(f"{d}/projects/{enc_proj}/{SID_A}/subagents/agent-1.jsonl", "a-sub")
        put(f"{d}/projects/{enc_proj}/{SID_A}/tool-results/t.txt", "a-tool")
        put(f"{d}/projects/{enc_proj}/{SID_F}.jsonl", "FOREIGN")
        put(f"{d}/projects/{enc_proj}/{SID_F}/subagents/agent-2.jsonl", "FOREIGN-sub")
        put(f"{d}/projects/{enc_proj}/memory/MEMORY.md", "mem")
        put(f"{d}/projects/{enc_root}/{SID_B}.jsonl", "b")
        put(f"{d}/projects/{enc_root}/{SID_R}.jsonl", "OWNER-STALLED")
        put(f"{d}/projects/-home-owner-private/{SID_F}.jsonl", "PRIVATE")
        put(f"{d}/file-history/{SID_A}/h1", "hist-a")
        put(f"{d}/file-history/{SID_F}/h2", "FOREIGN-hist")
        put(f"{d}/todos/{SID_A}-agent-{SID_A}.json", "todo")
        put(f"{d}/settings.json", "{}")
        put(f"{d}/hooks/h.sh", "hook")
        put(f"{d}/.credentials.json", "creds")
        enc_owner = export.encode_cwd(self.owner_proj)
        put(f"{d}/projects/{enc_owner}/{SID_S}.jsonl", "OWNER-STALLED-2")
        put(f"{d}/projects/{enc_owner}/memory/MEMORY.md", "OWNER-MEMORY-2")
        put(f"{d}/projects/{enc_root}/memory/MEMORY.md", "OWNER-MEMORY-ROOT")
        put(f"{d}/projects/{enc_proj}/{SID_O}.jsonl", "own-kind")
        put(f"{d}/tasks/{SID_A}/1.json", "a-task")
        put(f"{d}/tasks/{SID_F}/1.json", "FOREIGN-task")
        put(f"{d}/history.jsonl", "".join(json.dumps({"display": t, "project": pr}) + "\n" for t, pr in (
            ("af-prompt", self.proj), ("OWNER-ROOT-PROMPT", self.root), ("OWNER-PRIVATE-PROMPT", "/home/owner/private"),
            ("OWNER-STALL-PROMPT", self.owner_proj))))
        put(f"{d}/plugins/p", "owner plugin")
        put(f"{self.tmp}/home/.claude.json", json.dumps({
            **ACCOUNT, "hasCompletedOnboarding": True, "theme": "dark", "numStartups": 5,
            "mcpServers": {"afclaude": {"command": "afclaude"}, "other": {"command": "other"}},
            "githubRepoPaths": {"acme/afclaude": [self.proj]},
            "projects": {self.proj: {"hasTrustDialogAccepted": True}, self.root: {"hasTrustDialogAccepted": True, "allowedTools": ["OWNER-ROOT-TOOL"], "lastSessionId": "OWNER-LAST"},
                         self.root + "/other": {"allowedTools": ["OWNER"]}, self.owner_proj: {"allowedTools": ["OWNER"]},
                         "/home/owner/private": {"hasTrustDialogAccepted": True}}}))
        put(f"{self.root}/CLAUDE.md", "root rules")
        put(f"{self.root}/.claude/settings.json", "{}")
        put(f"{self.root}/.claude/hooks/guard.sh", "guard")
        put(f"{self.root}/.claude/settings.local.json", "owner local")
        pid = self.sql(lambda c: store.add_project(c, self.project_name, None, self.proj)["id"])
        self.sql(lambda c: c.execute("UPDATE projects SET manager_session=? WHERE id=?", (SID_A, pid)))
        self.sql(lambda c: store.upsert_driven_session(c, SID_B, kind="review", tmux="afc-b", config_dir="default", cwd=self.root))
        self.sql(lambda c: store.upsert_driven_session(c, SID_S, kind="stall", tmux="afc-s", config_dir="default", cwd=self.owner_proj))
        self.sql(lambda c: store.upsert_driven_session(c, SID_O, kind="own", tmux="afc-o", config_dir="default", cwd=self.proj))
        self.sql(lambda c: store.upsert_driven_session(c, SID_L, kind="keepalive", config_dir="default", cwd=self.proj))
        self.sql(lambda c: store.upsert_driven_session(c, SID_N, kind="request", tmux="afc-n", config_dir="default", cwd=self.proj))

    def shared_kit(self, **kw: Any) -> StubKit:
        # the shared dir's .claude.json lives beside the dir: the stub's json scope reads <config>/../.claude.json
        k = StubKit(self.cdir, self.root, shared=True, **kw)
        base = k._base

        def b(scope: export.Scope) -> str:
            return os.path.dirname(self.cdir) if scope.kind == "json" else base(scope)
        k._base = b          # type: ignore[method-assign]
        return k



class SharedFixture(SharedLayout, Fixture):
    """The shared default dir under the export's Fixture."""

    def setUp(self) -> None:
        Fixture.setUp(self)
        self.build_shared()

    def kit(self, **kw: Any) -> StubKit:
        return self.shared_kit(**kw)

    def sel_text(self, **kw: Any) -> tuple[str, str]:
        out: list[str] = []
        with self.assertRaises(export.SelectionPending):
            self.make(shared_selection=True, echo=out.append, **kw)
        text = out[0]
        return text, text.split("digest ")[1].split("\n")[0]


class Shared(SharedFixture):
    """The shared default dir: the owner's sessions and AFClaude's side by side."""

    def test_an_unknown_driven_kind_stops_the_export(self) -> None:
        self.sql(lambda c: c.execute("UPDATE driven_sessions SET kind='mystery' WHERE session_id=?", (SID_L,)))
        with self.assertRaises(export.ExportError) as cm:
            self.make(shared_selection=True, echo=lambda t: None)
        self.assertIn("mystery", str(cm.exception))

    def test_without_the_flag_the_selection_is_shown_and_nothing_is_exported(self) -> None:
        out: list[str] = []
        with self.assertRaises(export.SelectionPending):
            self.make(echo=out.append)
        self.assertTrue(out)
        self.assertEqual(os.listdir(self.out), [])

    def test_only_afclaudes_sessions_and_projects_go_in(self) -> None:
        text, digest = self.sel_text()
        self.assertIn(SID_A, text)
        self.assertIn(SID_B, text)
        self.assertIn(f"SKIP {SID_S}", text)                   # the owner's stalled session
        self.assertIn(f"SKIP {SID_L}", text)                   # a legacy kind: explicit, not silent
        self.assertIn(f"copy {SID_O}", text)                   # kind own is AFClaude's
        self.assertIn("memory/ NOT copied", text)
        self.assertIn("no transcript found", text)             # SID_N
        r = self.make(shared_selection=True, accept=digest, echo=lambda t: None)
        m = backup.verify(r["path"])
        mem = self.members(r["path"])
        enc_proj, enc_root = export.encode_cwd(self.proj), export.encode_cwd(self.root)
        want = {f"claude/config/projects/{enc_proj}/{SID_A}.jsonl", f"claude/config/projects/{enc_proj}/{SID_A}/subagents/agent-1.jsonl",
                f"claude/config/projects/{enc_proj}/{SID_A}/tool-results/t.txt", f"claude/config/projects/{enc_proj}/memory/MEMORY.md",
                f"claude/config/projects/{enc_root}/{SID_B}.jsonl", f"claude/config/file-history/{SID_A}/h1",
                f"claude/config/projects/{enc_proj}/{SID_O}.jsonl", f"claude/config/tasks/{SID_A}/1.json",
                "claude/config/history.jsonl",
                "claude/config/settings.json", "claude/config/hooks/h.sh", "claude/config/.credentials.json",
                "claude/config/.claude.json", "claude/root/CLAUDE.md", "claude/root/.claude/settings.json",
                "claude/root/.claude/hooks/guard.sh"}
        self.assertEqual({n for n in mem if n.startswith("claude/")}, want)
        hist = mem["claude/config/history.jsonl"].decode().splitlines()
        self.assertEqual([json.loads(x)["display"] for x in hist], ["af-prompt"])       # only AFClaude's project's lines (D-392)
        blob = b"".join(mem.values())
        for secret in (b"FOREIGN", b"PRIVATE", b"OWNER", b"owner plugin", b"owner local", b"todo"):
            self.assertNotIn(secret, blob, secret)
        sec = m["claude"]
        self.assertEqual(sec["mode"], "shared")
        self.assertEqual(sec["old_config_dir"], "default")
        self.assertEqual({s["session_id"] for s in sec["selection"]["sessions"]}, {SID_A, SID_B, SID_N, SID_O})
        self.assertEqual(sec["selection"]["foreign_sessions"], 2)     # SID_F, and the owner's SID_R in the root dir
        self.assertEqual({x["session_id"] for x in sec["selection"]["skipped_sessions"]}, {SID_S, SID_L})
        self.assertEqual(sec["repos"], [{"project": "AFClaude", "path": self.proj, "remote": "acme/afclaude"}])
        self.assertIn("acme/afclaude", export.guide(m))

    def test_the_claude_json_subset(self) -> None:
        _text, digest = self.sel_text()
        mem = self.members(self.make(shared_selection=True, accept=digest, echo=lambda t: None)["path"])
        cj = json.loads(mem["claude/config/.claude.json"])
        self.assertEqual(cj["mcpServers"], {"afclaude": {"command": "afclaude"}})
        self.assertEqual(set(cj["projects"]), {self.proj, self.root})          # exact keys: not root/other, not the stalled cwd
        self.assertEqual(cj["projects"][self.root], {"hasTrustDialogAccepted": True})   # the root: trust flags only (D-392)
        self.assertNotIn("numStartups", cj)
        self.assertIn("oauthAccount", cj)
        self.assertEqual(cj["theme"], "dark")
        r = self.make(shared_selection=True, accept=self.sel_text(credentials=False)[1], credentials=False, echo=lambda t: None)
        mem = self.members(r["path"])
        self.assertFalse(set(export.ACCOUNT_KEYS) & set(json.loads(mem["claude/config/.claude.json"])))
        self.assertNotIn("claude/config/.credentials.json", mem)

    def test_a_changed_selection_or_a_wrong_digest_is_refused(self) -> None:
        with self.assertRaises(export.ExportError) as cm:
            self.make(shared_selection=True, accept="0" * 16, echo=lambda t: None)
        self.assertIn("changed since it was confirmed", str(cm.exception))
        self.assertFalse(os.path.isdir(self.out) and os.listdir(self.out))

    def test_the_prompt_confirms_the_selection(self) -> None:
        r = self.make(shared_selection=True, confirm=lambda t: True, echo=lambda t: None)
        self.assertTrue(os.path.isfile(r["path"]))
        with self.assertRaises(export.SelectionPending):
            self.make(shared_selection=True, confirm=lambda t: False, echo=lambda t: None)

    def test_the_cross_check_catches_a_planted_unknown_file(self) -> None:
        enc_proj = export.encode_cwd(self.proj)
        _text, digest = self.sel_text()
        put(f"{self.cdir}/projects/{enc_proj}/mystery.dat", "a state file a newer Claude Code writes")
        with self.assertRaises(export.ExportError) as cm:
            self.make(shared_selection=True, accept=digest, echo=lambda t: None)
        self.assertIn(f"projects/{enc_proj}/mystery.dat", str(cm.exception))
        self.assertIn("neither in the export nor on the exclude list", str(cm.exception))
        self.assertFalse(os.listdir(self.out))

    def test_a_purge_item_of_a_foreign_session_is_fine_and_one_of_ours_unselected_is_not(self) -> None:
        kit = self.kit()
        kit.purge_extra = [("dir", f"file-history/{SID_F}"), ("dir", f"todos")]
        _text, digest = self.sel_text()
        self.assertTrue(self.make(kit, shared_selection=True, accept=digest, echo=lambda t: None)["path"])
        put(f"{self.cdir}/weird/{SID_A}/t.json", "ours but not exported")
        kit2 = self.kit()
        kit2.purge_extra = [("dir", f"weird/{SID_A}")]
        _t2, d2 = self.sel_text()
        with self.assertRaises(export.ExportError) as cm:
            self.make(kit2, shared_selection=True, accept=d2, echo=lambda t: None)
        self.assertIn(f"weird/{SID_A}/t.json", str(cm.exception))

    def test_a_symlinked_transcript_stops_the_export(self) -> None:
        enc_proj = export.encode_cwd(self.proj)
        _text, digest = self.sel_text()
        os.symlink("/etc/passwd", f"{self.cdir}/projects/{enc_proj}/{SID_A}/tool-results/escape")
        with self.assertRaises(export.ExportError) as cm:
            self.make(shared_selection=True, accept=digest, echo=lambda t: None)
        self.assertIn("escape", str(cm.exception))

    def test_a_link_among_the_owners_own_sessions_does_not_stop_the_shared_export(self) -> None:
        # Claude Code links a subagent's transcript into another session's folder itself; in a session that is not carried it says nothing
        _text, digest = self.sel_text()
        foreign = f"{self.cdir}/projects/-home-someone-else/{SID_A[:-1]}f/subagents"
        os.makedirs(foreign)
        os.symlink("/etc/passwd", f"{foreign}/agent-a1.jsonl")
        os.symlink("/etc", f"{self.cdir}/projects/-linked-elsewhere")
        self.make(shared_selection=True, accept=digest, echo=lambda t: None)

    def test_a_link_in_a_carried_session_is_copied_and_listed_in_what_the_owner_confirms(self) -> None:
        enc_proj = export.encode_cwd(self.proj)
        put(f"{self.cdir}/projects/{enc_proj}/{SID_A}/subagents/agent-a1.jsonl", "sub")
        put(f"{self.cdir}/projects/{enc_proj}/{SID_A}/subagents/agent-a2.jsonl", "two")
        rel = f"projects/{enc_proj}/{SID_A}/subagents/agent-a2.jsonl"
        os.unlink(f"{self.cdir}/{rel}")
        os.symlink("agent-a1.jsonl", f"{self.cdir}/{rel}")
        text, digest = self.sel_text()
        self.assertIn(f"  {rel} -> projects/{enc_proj}/{SID_A}/subagents/agent-a1.jsonl", text)
        r = self.make(shared_selection=True, accept=digest, echo=lambda t: None)
        self.assertEqual(self.members(r["path"])[f"claude/config/{rel}"], b"sub")

    def test_an_afclaude_project_dir_that_is_a_link_stops_the_export(self) -> None:
        enc_proj = export.encode_cwd(self.proj)
        _text, digest = self.sel_text()
        os.rename(f"{self.cdir}/projects/{enc_proj}", f"{self.tmp}/moved-away")
        os.symlink(f"{self.tmp}/moved-away", f"{self.cdir}/projects/{enc_proj}")
        with self.assertRaisesRegex(export.ExportError, "symlink"):
            self.make(shared_selection=True, accept=digest, echo=lambda t: None)

    # ---- phase 5e G2: the gitignored files AFClaude reads per project (project_docs.PROJECT_LOCAL_*) go along, in both modes
    def local_files(self) -> None:
        put(f"{self.proj}/BACKLOG.md", "future projects")
        put(f"{self.proj}/backlog/linux_switch.md", "a backlog note")
        put(f"{self.proj}/backlog/deep/more.md", "nested")
        put(f"{self.proj}/docker/.env", "SECRET=1")               # gitignored, but not on the list: never carried
        put(f"{self.proj}/README.md", "a repo file")
        put(f"{self.owner_proj}/BACKLOG.md", "OWNER-BACKLOG")      # not a registered project: not carried

    def test_local_files_the_list_is_in_code(self) -> None:
        self.local_files()
        import project_docs
        self.assertEqual((project_docs.PROJECT_LOCAL_FILES, project_docs.PROJECT_LOCAL_DIRS), (("BACKLOG.md",), ("backlog",)))
        self.assertEqual(export.project_local_prefixes(export.gather_facts(store.connect(self.db))),
                         ["work/AFClaude/BACKLOG.md", "work/AFClaude/backlog"])

    def test_local_files_the_kit_names_the_same_lists(self) -> None:
        import project_docs
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "docker", "host-kit", "host_exec.py")) as fh:
            text = fh.read()
        self.assertIn(f"PROJECT_LOCAL_FILES = {project_docs.PROJECT_LOCAL_FILES!r}".replace("'", '"'), text)
        self.assertIn(f"PROJECT_LOCAL_DIRS = {project_docs.PROJECT_LOCAL_DIRS!r}".replace("'", '"'), text)
        self.assertIn(f"INSTRUCTION_FILES = {project_docs.INSTRUCTION_FILES!r}".replace("'", '"'), text)

    def test_local_files_shared_mode_carries_them(self) -> None:
        self.local_files()
        _text, digest = self.sel_text()
        r = self.make(shared_selection=True, accept=digest, echo=lambda t: None)
        mem = self.members(r["path"])
        base = "claude/root/work/AFClaude/"
        self.assertEqual({n for n in mem if n.startswith(base)},
                         {base + "BACKLOG.md", base + "backlog/linux_switch.md", base + "backlog/deep/more.md"})
        self.assertEqual(mem[base + "BACKLOG.md"], b"future projects")
        self.assertNotIn(b"OWNER-BACKLOG", b"".join(mem.values()))
        self.assertNotIn(b"SECRET=1", b"".join(mem.values()))
        self.assertTrue(backup.verify(r["path"]))

    def test_local_files_separate_mode_carries_them(self) -> None:
        self.local_files()
        self.setting("claude_config_mode", "separate")
        self.cdir = os.path.join(self.root, ".claude-afclaude")
        self.separate_dir()
        self.sql(lambda c: c.execute("UPDATE projects SET path=? WHERE name=?", (self.proj, "AFClaude")))
        mem = self.members(self.make(kit=StubKit(self.cdir, self.root))["path"])
        self.assertEqual(mem["claude/root/work/AFClaude/BACKLOG.md"], b"future projects")
        self.assertIn("claude/root/work/AFClaude/backlog/deep/more.md", mem)

    def test_local_files_a_link_in_the_local_files_stops_the_export(self) -> None:
        self.local_files()
        os.symlink(f"{self.tmp}/elsewhere", f"{self.proj}/backlog/link.md")
        with self.assertRaisesRegex(export.ExportError, "symlink"):
            self.make(shared_selection=True, echo=lambda t: None)

    def test_local_files_a_project_outside_the_root_stops_the_export(self) -> None:
        self.local_files()
        self.sql(lambda c: c.execute("UPDATE projects SET path=? WHERE name=?", (os.path.join(self.tmp, "elsewhere"), "AFClaude")))
        with self.assertRaisesRegex(export.ExportError, "not inside the working root"):
            self.make(shared_selection=True, accept="x", echo=lambda t: None)


class PurgeParsing(unittest.TestCase):
    REAL = ("Purge plan for /p:\n\n  dir:    /c/projects/-p\n           project transcripts (.jsonl) and memory/\n"
            "  config: projects[\"/p\"]\n           project entry in /c/.claude.json (trust, history, MCP servers)\n"
            "  filter: /c/history.jsonl\n           1 prompt(s) typed in this project\n\nbackups/ may still contain this project entry\n\n"
            "Dry run: 3 item(s) would be deleted.\n")        # Claude Code 2.1.353's dry run, as it is

    def test_the_real_2_1_353_plan_with_its_history_filter(self) -> None:
        items = export.parse_purge(self.REAL)
        self.assertEqual([i.kind for i in items], ["dir", "config", "filter"])

    def test_a_filter_item_needs_the_history_in_the_export_and_a_plan_must_list_the_dir(self) -> None:
        sel = export.Selection("shared", True)
        cfg = export.Listing("/c", [export.Entry("history.jsonl", "f", 1, 1), export.Entry("projects/-p/a.jsonl", "f", 1, 1)])
        items = export.parse_purge(self.REAL)
        self.assertTrue(any("history.jsonl" in p for p in export.cross_check(sel, cfg, items, ["/c"], "-p")))
        sel.items.append(export.Item("claude/config/history.jsonl", export.Scope("config", "x"), "history.jsonl", "history"))
        sel.items.append(export.Item("claude/config/projects/-p/a.jsonl", export.Scope("config", "x"), "projects/-p/a.jsonl"))
        self.assertEqual(export.cross_check(sel, cfg, items, ["/c"], "-p"), [])
        # a plan that names no dir (the path was in another form than Claude recorded) does not pass trivially
        none = export.parse_purge("No Claude Code project data found for /p under /c.\n")
        self.assertTrue(any("did not list" in p for p in export.cross_check(sel, cfg, none, ["/c"], "-p")))

    def test_long_project_dirs_match_by_the_cut_prefix(self) -> None:
        long = "/" + "/".join("seg" * 30 for _ in range(4))
        enc = export.encode_cwd(long)
        self.assertGreater(len(enc), 200)
        self.assertTrue(export.dir_matches(enc[:200] + "-abc123", long))
        self.assertFalse(export.dir_matches(enc[:199] + "-abc123", long))
        self.assertTrue(export.dir_matches(export.encode_cwd("/a/b"), "/a/b"))
        self.assertFalse(export.dir_matches("-a-b-c", "/a/b"))

    def test_items_and_counts(self) -> None:
        text = ("Purge plan for /p:\n\n  dir:    /c/projects/-p\n           project transcripts (.jsonl) and memory/\n"
                "  config: projects[\"/p\"]\n           project entry in /c/.claude.json\n\nDry run: 2 item(s) would be deleted.\n")
        self.assertEqual(export.parse_purge(text), [export.PurgeItem("dir", "/c/projects/-p"),
                                                    export.PurgeItem("config", 'projects["/p"]')])
        self.assertEqual(export.parse_purge("No Claude Code project data found for /p under /c.\n"), [])

    def test_history_lines_are_filtered_by_project_exactly(self) -> None:
        data = b'{"project":"/a"}\n{"project":"/a/sub"}\n\n{"project":"/b"}\n'
        self.assertEqual(export.filter_history(data, ["/a"]), b'{"project":"/a"}\n')
        with self.assertRaises(export.ExportError):
            export.filter_history(b"not json\n", ["/a"])

    def test_a_count_mismatch_or_an_unknown_kind_is_an_error(self) -> None:
        for text in ("  dir: /a\nDry run: 2 item(s) would be deleted.\n", "nothing useful\n",
                     "  tasks: /a\nDry run: 1 item(s) would be deleted.\n"):
            with self.assertRaises(export.ExportError, msg=text):
                export.parse_purge(text)


class KitCalls(unittest.TestCase):
    def test_a_kit_without_the_commands_fails_clearly(self) -> None:
        for info in (None, {"kit_version": "8", "commands": ["clock"]}):
            with mock.patch.object(host, "check_kit", return_value=info):
                with self.assertRaises(export.KitUnavailable) as cm:
                    export.BridgeKit().check()
            self.assertIn("kit command not available, host bridge reinstall needed", str(cm.exception))
        with mock.patch.object(host, "check_kit", return_value={"kit_version": "10", "commands": list(export.KIT_COMMANDS)}):
            export.BridgeKit().check()

    def test_a_gate_denial_names_the_install_line_for_shared_mode(self) -> None:
        with self.assertRaises(export.ExportError) as cm:
            export.BridgeKit._rc(126, b"host_exec: denied (claude-export: the default config dir is exported only while host.json says claude_config_mode shared)", "x")
        self.assertIn("--claude-config-mode shared", str(cm.exception))
        self.assertIn("end date", str(cm.exception))

    def test_a_denied_call_names_the_reinstall(self) -> None:
        with self.assertRaises(export.KitUnavailable) as cm:
            export.BridgeKit._rc(126, b"host_exec: denied (not whitelisted)\n", "claude-export list config")
        self.assertIn("host bridge reinstall needed", str(cm.exception))
        with self.assertRaises(export.ExportError) as cm2:
            export.BridgeKit._rc(1, b"boom", "x")
        self.assertNotIsInstance(cm2.exception, export.KitUnavailable)

    def test_outside_the_container_there_is_no_bridge(self) -> None:
        with mock.patch.object(host, "in_container", return_value=False):
            with self.assertRaises(export.ExportError):
                export.BridgeKit().listing(export.Scope("config", "default"))

    def test_a_file_that_changes_under_the_kit_read_fails_the_export_with_the_kits_reason_and_is_not_retried(self) -> None:
        kit = export.BridgeKit()
        calls = []

        def once(scope: Any, paths: Any, dest: Any) -> dict[str, export.Fetched]:
            calls.append(1)
            raise export.ChangedUnderRead("claude-export: a.jsonl changed during the read")
        with mock.patch.object(kit, "_fetch_once", once):
            with self.assertRaises(export.ChangedUnderRead):
                kit.fetch(export.Scope("config", "x"), ["a"], "/d")
        self.assertEqual(len(calls), 1)             # the kit re-reads once itself; no second stream from here (D-235)

    def test_the_tar_stream_is_checked_against_the_kits_hash(self) -> None:
        def stream(members: list[tuple[str, bytes, str]]) -> io.BytesIO:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w|", format=tarfile.PAX_FORMAT) as tar:
                for name, data, h in members:
                    ti = tarfile.TarInfo(name)
                    ti.size, ti.mtime = len(data), 1000
                    ti.pax_headers = {"AFCLAUDE.sha256": h}
                    tar.addfile(ti, io.BytesIO(data))
            buf.seek(0)
            return buf
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        got = export.read_tar(stream([("a", b"abc", sha(b"abc"))]), {"a"}, os.path.join(tmp, "1"))
        self.assertEqual((got["a"].sha256, got["a"].size, got["a"].mtime), (sha(b"abc"), 3, 1000))
        for members, want in (([("a", b"abc", sha(b"abd"))], {"a"}), ([("b", b"abc", sha(b"abc"))], {"a"}),
                              ([("a", b"abc", sha(b"abc"))], {"a", "c"})):
            with self.assertRaises(export.ExportError, msg=str(members)):
                export.read_tar(stream(members), want, tempfile.mkdtemp(dir=tmp))

    def test_the_listing_must_be_complete(self) -> None:
        good = '{"base": "/b"}\n{"p": "a", "t": "f", "s": 1, "m": 2}\n{"end": 1}\n'
        self.assertEqual(export.parse_listing(good).entries[0], export.Entry("a", "f", 1, 2))
        for bad in ('{"base": "/b"}\n{"p": "a", "t": "f", "s": 1, "m": 2}\n', '{"base": "/b"}\n{"end": 3}\n', "not json\n",
                    '{"base": "/b"}\n{"p": "a", "t": "z", "s": 1, "m": 2}\n{"end": 1}\n'):
            with self.assertRaises(export.ExportError, msg=bad):
                export.parse_listing(bad)

    def test_the_bridge_shapes(self) -> None:
        ok = (["claude-export", "version"], ["claude-export", "list", "config", "afc"], ["claude-export", "list", "root", "0", "CLAUDE.md", ".claude"],
              ["claude-export", "tar", "json", "default"], ["claude-purge-dry-run", "afc", "/srv/root/p"])
        for argv in ok:
            self.assertEqual(host.bridge_argv(argv), argv)
        bad = (["claude-export"], ["claude-export", "list", "etc", "x"], ["claude-export", "list", "config", "../x"],
               ["claude-export", "list", "config", "afc", "../up"], ["claude-export", "list", "config", "afc", "/abs"],
               ["claude-export", "tar", "config", "afc", "extra"], ["claude-export", "list", "root", "x"],
               ["claude-purge-dry-run", "afc", "rel"], ["claude-purge-dry-run", "afc", "/a/../b"], ["claude-purge-dry-run", "afc"])
        for argv in bad:
            with self.assertRaises(ValueError, msg=str(argv)):
                host.bridge_argv(argv)


class Cli(unittest.TestCase):
    def test_the_afclaude_command_routes_to_export(self) -> None:
        argv = afclaude.resolve(["export", "guide", "b.tar.gz"])
        self.assertTrue(argv[1].endswith("export.py"))
        self.assertEqual(argv[2:], ["guide", "b.tar.gz"])


if __name__ == "__main__":
    unittest.main()
