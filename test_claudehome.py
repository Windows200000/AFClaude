#!/usr/bin/env python3
"""Tests for AFClaude's own Claude config dir (claudehome.py, phase 5d step X2 of docs/phase5d_plan.md §5; D-173, D-296,
D-051, D-217, D-103, D-338, D-235). The host kit is a stub over temporary directories that does what the real
`claude-config apply` does with a spec (the real command is tested in test_host_kit_claude_config.py): the
templates, the spec, one apply twice (idempotent), the guard-hook copies with checksum and source in meta.claude_config
(audited), drift against a changed original or a tampered copy, a rendered settings.json with no host path, the refusals
(legacy / shared mode, a root or config dir host.json does not list, a kit without the command), `--reapply` and its start
guard, the login line and the wait. Temp DBs and directories only; no process is signalled."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import contextlib
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from typing import Any
from unittest import mock

import actions
import afclaude
import claudehome
import export
import schedule
import store
from test_export import StubKit, put, sha

CFG = schedule.Config.every_day("23:00", 2)          # starts 23:00 and 04:00 Berlin time
GUARD_BASH = b"#!/bin/bash\n# the owner's guard: destructive commands\nexit 0\n"
GUARD_EDIT = b"#!/bin/bash\n# the owner's guard: sensitive edits\nexit 0\n"


def owner_settings(**over: Any) -> dict[str, Any]:
    return over or {"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "bash {base}/.claude/hooks/guard-destructive-bash.sh",
                                       "timeout": 10, "statusMessage": "Checking for destructive commands..."}]},
        {"matcher": "Edit|Write|NotebookEdit", "hooks": [{"type": "command",
                                                           "command": "bash {base}/.claude/hooks/guard-sensitive-edit.sh",
                                                           "timeout": 10}]}]}}


class ApplyStub(StubKit):
    memory_hooks = False
    trim = False
    """StubKit (reads) + `claude-config apply` / `auth-status` as the real kit does them, minus its path checks: the whole
    files, the hook copies, the key-level merge of .claude.json, the root's CLAUDE.md. Two roots: 0 = the working root,
    1 = the owner's root."""

    def __init__(self, config: str, root: str, owner_root: str, cid: str = "afclaude") -> None:
        super().__init__(config, root, cid=cid, roots=[root, owner_root])
        self.owner_root = owner_root
        self.applied: list[dict[str, Any]] = []
        self.answer_edit: Any = None
        self.status = (1, json.dumps({"loggedIn": False, "authMethod": "none", "configDirectory": config}))
        self.commands = ("claude-config", "claude-export", "claude-purge-dry-run")
        self.listed = True

    def check(self) -> None:
        if not set(claudehome.KIT_COMMANDS) <= set(self.commands):
            raise export.KitUnavailable(f"{export.KIT_MISSING}: the installed kit lacks claude-config")

    def host_config(self) -> dict[str, Any]:
        return {"roots": self.roots, "config_dirs": {self.cid: self.config} if self.listed else {}}

    def _base(self, scope: export.Scope) -> str:
        return self.roots[int(scope.ident)] if scope.kind == "root" else self.config

    def apply(self, config_id: str, spec: Any) -> dict[str, Any]:
        self.applied.append(json.loads(json.dumps(spec)))
        res: dict[str, str] = {}
        sums: dict[str, str] = {}

        def write(base: str, rel: str, data: bytes, key: str, mode: int = 0o644) -> None:
            path = os.path.join(base, rel)
            old = open(path, "rb").read() if os.path.exists(path) else None
            res[key] = "unchanged" if old == data else ("created" if old is None else "updated")
            if old != data:
                put(path, data)
                os.chmod(path, mode)
            sums[key] = sha(data)
        for name, text in spec["config_files"].items():
            write(self.config, name, text.encode(), name)
        for name, ref in spec["hooks"].items():          # the kit reads the owner's original itself and checks the sha256
            assert set(ref) == {"root", "sha256"}, ref
            with open(os.path.join(self.roots[ref["root"]], ".claude", "hooks", name), "rb") as fh:
                data = fh.read()
            assert sha(data) == ref["sha256"], name
            write(self.config, f"hooks/{name}", data, f"hooks/{name}", 0o755)
        cj = os.path.join(self.config, ".claude.json")
        cur = json.load(open(cj)) if os.path.exists(cj) else {}
        want = spec["claude_json"]
        cur["hasCompletedOnboarding"] = True
        cur.setdefault("theme", want["theme"])
        cur.setdefault("mcpServers", {})["afclaude"] = want["mcpServers"]["afclaude"]
        for p, e in want["projects"].items():
            cur.setdefault("projects", {}).setdefault(p, {}).update(e)
        put(cj, json.dumps(cur, indent=2) + "\n")
        res[".claude.json"] = "updated"
        sums[".claude.json"] = sha(open(cj, "rb").read())      # the real kit reports it too
        write(self.roots[spec["root"]["index"]], "CLAUDE.md", spec["root"]["files"]["CLAUDE.md"].encode(), "root/CLAUDE.md")
        out = {"config": config_id, "results": res, "sha256": sums}
        return self.answer_edit(out) if self.answer_edit else out

    def auth_status(self, config_id: str) -> tuple[int, str]:
        return self.status


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="afclaude-claudehome-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "workroot")
        self.cdir = os.path.join(self.root, ".claude-afclaude")
        self.owner = os.path.join(self.tmp, "owner-root")
        os.makedirs(self.root)
        base = self.owner
        put(f"{base}/.claude/settings.json", json.dumps(owner_settings()).replace("{base}", base))
        put(f"{base}/.claude/hooks/guard-destructive-bash.sh", GUARD_BASH)
        put(f"{base}/.claude/hooks/guard-sensitive-edit.sh", GUARD_EDIT)
        put(f"{base}/CLAUDE.md", "the owner's own rules")
        self.db = os.path.join(self.tmp, "data", "afclaude.db")
        os.makedirs(os.path.dirname(self.db))
        conn = store.connect(self.db, create=True)
        try:
            actions.perform(conn, "setting.set", {"key": "working_root", "value": self.root}, actor="cli", via="cli")
            conn.commit()
        finally:
            conn.close()
        self.kit = ApplyStub(self.cdir, self.root, self.owner)

    def sql(self, fn: Any) -> Any:
        conn = store.connect(self.db)
        try:
            r = fn(conn)
            conn.commit()
            return r
        finally:
            conn.close()

    def provision(self, **kw: Any) -> dict[str, Any]:
        kw.setdefault("hooks_root_index", 1)
        kw.setdefault("actor", "cli")
        out: dict[str, Any] = self.sql(lambda c: claudehome.provision(c, self.kit, **kw))
        return out

    def record(self) -> Any:
        return self.sql(actions.claude_config_record)

    def read(self, rel: str) -> str:
        with open(os.path.join(self.cdir, rel)) as fh:
            return fh.read()


class Provision(Fixture):
    def test_a_fresh_dir_is_provisioned_and_recorded(self) -> None:
        rec = self.provision()
        self.assertEqual(rec, self.record())
        self.assertEqual((rec["config_dir"], rec["config_id"], rec["root"], rec["root_index"], rec["hooks_root_index"]),
                         (self.cdir, "afclaude", self.root, 0, 1))
        # the hook copies: byte for byte, checksum and source path recorded (D-296)
        for name, data in (("guard-destructive-bash.sh", GUARD_BASH), ("guard-sensitive-edit.sh", GUARD_EDIT)):
            with open(os.path.join(self.cdir, "hooks", name), "rb") as fh:
                self.assertEqual(fh.read(), data)
        hooks = {h["name"]: h for h in rec["hooks"]}
        self.assertEqual(hooks["guard-destructive-bash.sh"]["sha256"], sha(GUARD_BASH))
        self.assertEqual(hooks["guard-destructive-bash.sh"]["source"], f"{self.owner}/.claude/hooks/guard-destructive-bash.sh")
        self.assertEqual(rec["files"]["hooks/guard-sensitive-edit.sh"], sha(GUARD_EDIT))
        # the .claude.json merge: onboarding, theme, the stdio MCP entry, trust of the root and the project folders
        cj = json.loads(self.read(".claude.json"))
        self.assertEqual((cj["hasCompletedOnboarding"], cj["theme"]), (True, "dark"))
        self.assertEqual(cj["mcpServers"]["afclaude"], {"type": "stdio", "command": "afclaude", "args": ["mcp", "stdio"], "env": {}})
        self.assertEqual(cj["projects"][self.root], {"hasTrustDialogAccepted": True})
        # the root's CLAUDE.md and the user-level one carry the marker; the owner's own root file is untouched
        self.assertTrue(open(os.path.join(self.root, "CLAUDE.md")).read().startswith(claudehome.MARKER))
        self.assertTrue(self.read("CLAUDE.md").startswith(claudehome.MARKER))
        self.assertEqual(open(os.path.join(self.owner, "CLAUDE.md")).read(), "the owner's own rules")
        # the write was audited
        rows = self.sql(lambda c: c.execute("SELECT actor, via, target_id FROM audit_log WHERE action='install.claude_config'").fetchall())
        self.assertEqual([tuple(r) for r in rows], [("cli", "cli", "claude_config")])

    def test_a_second_apply_is_idempotent_and_records_nothing_new(self) -> None:
        first = self.provision()
        before = {p: os.stat(os.path.join(self.cdir, p)).st_mtime_ns for p in ("settings.json", "CLAUDE.md", "hooks/guard-destructive-bash.sh")}
        second = self.provision()
        self.assertEqual(second, first)
        self.assertEqual({p: os.stat(os.path.join(self.cdir, p)).st_mtime_ns for p in before}, before)
        self.assertEqual(set(self.kit.applied[1]["claude_json"]["projects"]), {self.root})
        n = self.sql(lambda c: c.execute("SELECT count(*) FROM audit_log WHERE action='install.claude_config'").fetchone()[0])
        self.assertEqual(n, 1)
        # the same hooks root is remembered: no argument the second time
        self.assertEqual(self.provision(hooks_root_index=None), first)

    def test_a_changed_original_or_template_is_applied_and_recorded_again(self) -> None:
        first = self.provision()
        put(f"{self.owner}/.claude/hooks/guard-destructive-bash.sh", GUARD_BASH + b"# newer\n")
        second = self.provision(hooks_root_index=None)
        self.assertNotEqual(second["spec_sha256"], first["spec_sha256"])
        self.assertEqual(open(os.path.join(self.cdir, "hooks", "guard-destructive-bash.sh"), "rb").read(), GUARD_BASH + b"# newer\n")
        self.sql(lambda c: actions.perform(c, "setting.set", {"key": "claude_transcript_retention_days", "value": 120}, actor="cli", via="cli"))
        third = self.provision(hooks_root_index=None)
        self.assertEqual(json.loads(self.read("settings.json"))["cleanupPeriodDays"], 120)
        self.assertNotEqual(third["files"]["settings.json"], second["files"]["settings.json"])

    def test_the_rendered_settings_contain_no_host_path_and_name_the_hooks_through_the_config_dir_variable(self) -> None:
        self.provision()
        text = self.read("settings.json")
        s = json.loads(text)
        for needle in (self.tmp, self.root, self.owner, "/mnt", "/home", "/tmp"):
            self.assertNotIn(needle, text)
        strings = re.findall(r'"((?:[^"\\]|\\.)*)"', text)
        self.assertEqual([x for x in strings if x.startswith("/")], [])
        cmds = [h["command"] for g in s["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertEqual(cmds, ['bash "$CLAUDE_CONFIG_DIR/hooks/guard-destructive-bash.sh"',
                                'bash "$CLAUDE_CONFIG_DIR/hooks/guard-sensitive-edit.sh"'])
        self.assertEqual(s["hooks"]["PreToolUse"][0]["matcher"], "Bash")
        self.assertEqual(s["hooks"]["PreToolUse"][0]["hooks"][0]["statusMessage"], "Checking for destructive commands...")
        self.assertEqual(s["cleanupPeriodDays"], 90)
        self.assertIs(s["autoContinueAtUsageLimit"], False)                # D-407: in AFClaude's own dir
        self.assertEqual(self.read("CLAUDE.md").count("hooks/"), 1)

    def test_every_template_hook_command_is_a_route_of_the_host_wrapper_and_every_allow_rule_is_in_the_readme(self) -> None:
        tpl = claudehome.load_templates()
        cmds = [h["command"] for ev in tpl.settings["hooks"].values() for g in ev for h in g["hooks"]]
        self.assertTrue(cmds)
        kit_commands = claudehome.MEMORY_HOOKS
        for cmd in cmds:
            if cmd.endswith(kit_commands):                 # answered by the host kit's wrapper itself (test_session_limit)
                continue
            words = cmd.split()
            self.assertEqual(words[:2], ["afclaude", "hook"], cmd)
            afclaude.resolve(["hook", *words[2:]])        # raises SystemExit for a route that is not there
        readme = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "README.md")).read()
        for rule in tpl.settings["permissions"]["allow"]:
            self.assertIn(f"`{rule}`", readme, rule)
        self.assertEqual(set(tpl.settings), {"permissions", "hooks", "cleanupPeriodDays", "autoContinueAtUsageLimit",
                                             *claudehome.TRIM_KEYS})
        # session-rules is not in the user-level template until the repo's own hooks use the identical command (K5 2b)
        self.assertEqual(set(tpl.settings["hooks"]), {"SessionStart", "PostToolUse", "PostToolUseFailure", "UserPromptSubmit"})
        self.assertEqual([c for c in cmds if not c.endswith(kit_commands)], ["afclaude hook delegation-reminder"])

    def test_the_spec_has_whole_files_for_templates_hooks_and_the_root_file_only(self) -> None:
        self.provision()
        (spec,) = self.kit.applied
        self.assertEqual(set(spec), {"version", "config_files", "hooks", "claude_json", "root"})
        self.assertEqual(set(spec["config_files"]), {"settings.json", "CLAUDE.md"})
        # no script bytes leave the container: a hook is {root, sha256} of the owner's original, which the kit reads itself
        self.assertEqual(spec["hooks"], {"guard-destructive-bash.sh": {"root": 1, "sha256": sha(GUARD_BASH)},
                                         "guard-sensitive-edit.sh": {"root": 1, "sha256": sha(GUARD_EDIT)}})
        blob = json.dumps(spec)
        for data in (GUARD_BASH, GUARD_EDIT):
            self.assertNotIn(data.decode().splitlines()[1], blob)
        self.assertEqual(set(spec["claude_json"]), {"hasCompletedOnboarding", "theme", "mcpServers", "projects"})
        self.assertEqual(set(spec["root"]["files"]), {"CLAUDE.md"})
        self.assertEqual(json.loads(spec["config_files"]["settings.json"])["permissions"]["allow"][0], "mcp__afclaude")

    def test_g6_the_spec_wins_over_carried_values_and_the_difference_is_listed(self) -> None:
        """Phase 5e G6: a carried mcpServers.afclaude in the old host-venv form, the owner's root CLAUDE.md and a carried root
        settings.json with the guard hooks are never what the new side runs: the spec's values are written, the carried
        root files are not restored, and each difference is a line for the restore record."""
        self.provision()
        (spec,) = self.kit.applied
        old_mcp = {"command": "venv-python", "args": ["mcp_server.py"]}
        carried = {"claude/config/.claude.json": json.dumps({"mcpServers": {"afclaude": old_mcp, "other": {}}}).encode(),
                   "claude/root/CLAUDE.md": b"the owner's restriction text",
                   "claude/root/.claude/settings.json": b"{}", "claude/root/.claude/hooks/guard.sh": b"#!/bin/sh\n"}
        lines = claudehome.carried_differences(spec, carried)
        self.assertEqual(len(lines), 4, lines)
        self.assertTrue(any("mcpServers.afclaude" in x and "mcp_server.py" in x and '"afclaude"' in x for x in lines))
        self.assertTrue(any(x.startswith("claude/root/CLAUDE.md: carried") and "template is written" in x for x in lines))
        self.assertTrue(any(x.startswith("claude/root/.claude/hooks/guard.sh") and "not restored" in x for x in lines))
        write, owned = claudehome.restorable(sorted(carried) + ["claude/config/settings.json", "claude/root/work/p/BACKLOG.md"])
        self.assertEqual(owned, ["claude/root/.claude/hooks/guard.sh", "claude/root/.claude/settings.json", "claude/root/CLAUDE.md"])
        self.assertEqual(write, ["claude/config/.claude.json", "claude/config/settings.json", "claude/root/work/p/BACKLOG.md"])
        # equal values are silent, an unreadable carried file is listed (never raised)
        same = {"claude/root/CLAUDE.md": spec["root"]["files"]["CLAUDE.md"].encode(),
                "claude/config/.claude.json": json.dumps({"mcpServers": {"afclaude": spec["claude_json"]["mcpServers"]["afclaude"]}}).encode()}
        self.assertEqual(claudehome.carried_differences(spec, same), [])
        self.assertEqual(len(claudehome.carried_differences(spec, {"claude/config/.claude.json": b"{"})), 1)

    def test_the_project_folders_under_the_root_are_trusted_too(self) -> None:
        proj = os.path.join(self.root, "proj")
        self.sql(lambda c: c.execute("INSERT INTO projects(name, rank, path, created_at, updated_at) VALUES "
                                     "('Proj', 1, ?, '2026-01-01', '2026-01-01')", (proj,)))
        self.sql(lambda c: c.execute("INSERT INTO projects(name, rank, path, created_at, updated_at) VALUES "
                                     "('Out', 2, '/elsewhere/p', '2026-01-01', '2026-01-01')"))
        self.provision()
        self.assertEqual(set(self.kit.applied[0]["claude_json"]["projects"]), {self.root, proj})


class Refusals(Fixture):
    def failing(self, pattern: str, **kw: Any) -> None:
        with self.assertRaisesRegex(Exception, pattern):
            self.provision(**kw)
        self.assertIsNone(self.record())

    def test_an_older_kit_fails_with_the_reinstall_message(self) -> None:
        self.kit.commands = ("claude-export", "claude-purge-dry-run")
        self.failing("host bridge reinstall needed")
        self.assertEqual(self.kit.applied, [])
        self.assertFalse(os.path.exists(self.cdir))

    def test_legacy_and_shared_mode_are_refused(self) -> None:
        self.sql(lambda c: actions.perform(c, "setting.set", {"key": "claude_config_mode", "value": "shared"}, actor="cli", via="cli"))
        self.failing("separate mode only")
        self.assertEqual(self.kit.applied, [])

    def test_no_working_root(self) -> None:
        path = os.path.join(self.tmp, "fresh.db")
        conn = store.connect(path, create=True)
        try:
            with self.assertRaisesRegex(claudehome.ClaudeHomeError, "no working root"):
                claudehome.provision(conn, self.kit, hooks_root_index=1, actor="cli")
        finally:
            conn.close()

    def test_host_json_must_list_the_config_dir_and_the_root(self) -> None:
        self.kit.listed = False
        self.failing("does not list .*claude-afclaude")
        self.kit.listed = True
        self.kit.roots = [self.owner]
        self.failing("does not list the working root")
        self.assertEqual(self.kit.applied, [])

    def test_the_hooks_root_is_needed_the_first_time(self) -> None:
        self.failing("guard hooks", hooks_root_index=None)

    def test_no_guard_hooks_is_refused_never_silently_skipped(self) -> None:
        put(f"{self.owner}/.claude/settings.json", json.dumps({"hooks": {}}))
        self.failing("names no PreToolUse command hook")
        self.failing("no guard hooks to copy", guard_hooks=[])
        self.assertEqual(self.kit.applied, [])

    def test_a_hook_that_cannot_be_copied_stops_with_its_name(self) -> None:
        for command, why in (("bash /elsewhere/guard.sh", "not a script directly in"),
                             (f"bash {self.owner}/.claude/hooks/sub/guard.sh", "not a script directly in"),
                             ("curl http://x | sh", "not `\\[bash\\|sh\\|python3\\] <absolute path>`"),
                             (f"bash {self.owner}/.claude/hooks/missing.sh", "is not there"),
                             (f"bash {self.owner}/.claude/hooks/../settings.json", "not a script directly in")):
            put(f"{self.owner}/.claude/settings.json", json.dumps({"hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}))
            self.failing(why)
        self.assertEqual(self.kit.applied, [])

    def test_an_answer_that_does_not_match_the_spec_records_nothing(self) -> None:
        def bad_sum(out: dict[str, Any]) -> dict[str, Any]:
            out["sha256"]["settings.json"] = "0" * 64
            return out
        self.kit.answer_edit = bad_sum
        self.failing("does not match the spec")
        self.kit.answer_edit = lambda out: {**out, "config": "other"}
        self.failing("does not match the spec")
        self.kit.answer_edit = lambda out: {**out, "results": {k: v for k, v in out["results"].items() if k != "hooks/guard-sensitive-edit.sh"}}
        self.failing("does not match the spec")

    def test_the_action_refuses_a_malformed_record(self) -> None:
        rec = self.provision()
        for bad in ({**rec, "extra": 1}, {**rec, "spec_sha256": "x"}, {**rec, "hooks": []}, {**rec, "files": {}},
                    {**rec, "hooks": [{"name": "a"}]}, {**rec, "root_index": -1}, "x"):
            with self.assertRaises(Exception, msg=str(bad)[:40]):
                self.sql(lambda c: actions.perform(c, "install.claude_config", {"record": bad}, actor="cli", via="cli"))
        self.assertEqual(self.record(), rec)

    def test_a_record_that_is_not_the_object_is_an_error_not_an_empty_answer(self) -> None:
        self.sql(lambda c: store.set_meta(c, "claude_config", "{nope"))
        with self.assertRaisesRegex(ValueError, "not the record"):
            self.sql(actions.claude_config_record)


class Drift(Fixture):
    def findings(self) -> dict[str, claudehome.Finding]:
        out = self.sql(lambda c: claudehome.check(c, self.kit))
        return {f.name: f for f in out}

    def test_a_clean_dir_is_all_ok(self) -> None:
        self.provision()
        f = self.findings()
        self.assertEqual({x.level for x in f.values()}, {"ok"}, f)
        self.assertIn("guard hook guard-destructive-bash.sh", f)
        self.assertEqual(f["cleanupPeriodDays"].text, "cleanupPeriodDays 90")

    def test_a_changed_original_is_a_warn_naming_the_hook(self) -> None:
        self.provision()
        put(f"{self.owner}/.claude/hooks/guard-destructive-bash.sh", GUARD_BASH + b"# the owner changed it\n")
        f = self.findings()
        w = f["guard hook guard-destructive-bash.sh"]
        self.assertEqual(w.level, "warn")
        self.assertIn("changed since it was copied", w.text)
        self.assertIn("afclaude setup --reapply", w.text)
        self.assertEqual(f["guard hook guard-sensitive-edit.sh"].level, "ok")
        # the copy itself still matches the record: the warning is about the original only
        self.assertEqual(f["hooks/guard-destructive-bash.sh"].level, "ok")

    def test_a_removed_original_is_a_warn_and_a_removed_copy_a_fail(self) -> None:
        self.provision()
        os.unlink(f"{self.owner}/.claude/hooks/guard-sensitive-edit.sh")
        os.unlink(os.path.join(self.cdir, "hooks", "guard-destructive-bash.sh"))
        f = self.findings()
        self.assertEqual(f["guard hook guard-sensitive-edit.sh"].level, "warn")
        self.assertIn("is gone", f["guard hook guard-sensitive-edit.sh"].text)
        self.assertEqual(f["hooks/guard-destructive-bash.sh"].level, "fail")
        self.assertIn("missing", f["hooks/guard-destructive-bash.sh"].text)

    def test_a_tampered_copy_a_hand_edited_settings_file_and_a_changed_template_warn(self) -> None:
        self.provision()
        put(os.path.join(self.cdir, "hooks", "guard-sensitive-edit.sh"), b"#!/bin/bash\nexit 0\n# edited\n")
        s = json.loads(self.read("settings.json"))
        del s["cleanupPeriodDays"]
        put(os.path.join(self.cdir, "settings.json"), json.dumps(s))
        f = self.findings()
        self.assertEqual(f["hooks/guard-sensitive-edit.sh"].level, "warn")
        self.assertEqual(f["settings.json"].level, "warn")
        self.assertEqual(f["cleanupPeriodDays"].level, "fail")
        tpl = claudehome.load_templates()
        changed = claudehome.Templates(tpl.settings, tpl.user_md + "\nmore\n", tpl.root_md)
        out = self.sql(lambda c: claudehome.check(c, self.kit, changed))
        self.assertEqual([x.level for x in out if x.name == "template CLAUDE.md"], ["warn"])

    def test_a_key_claude_code_adds_to_its_settings_is_no_hand_edit(self) -> None:
        self.provision()
        applied = json.loads(self.read("settings.json"))
        path = os.path.join(self.cdir, "settings.json")
        put(path, json.dumps({**applied, "agentPushNotifEnabled": True}, indent=2) + "\n")
        f = self.findings()["settings.json"]
        self.assertEqual(f.level, "ok")
        self.assertIn("agentPushNotifEnabled", f.text)
        reordered = {k: applied[k] for k in ("cleanupPeriodDays", "permissions", "hooks", "autoContinueAtUsageLimit")}   # as Claude Code wrote it
        self.assertNotEqual(list(reordered), list(applied))
        put(path, json.dumps({**reordered, "agentPushNotifEnabled": True}, indent=2) + "\n")
        self.assertEqual(self.findings()["settings.json"].level, "ok")
        for what, text in (("another key", json.dumps({**applied, "agentPushNotifEnabled": True, "model": "x"})),
                           ("a changed value next to it", json.dumps({**applied, "agentPushNotifEnabled": True, "cleanupPeriodDays": 31})),
                           ("no on/off value", json.dumps({**applied, "agentPushNotifEnabled": "x"})), ("only an unknown key", json.dumps({**applied, "y": 1}))):
            with self.subTest(what):
                put(path, text)
                self.assertEqual(self.findings()["settings.json"].level, "warn")

    def test_the_trim_goes_only_to_a_kit_that_takes_it(self) -> None:
        """D-703: an older kit refuses the keys, so the template goes without them; a kit 17 gets them, and the host check
        still reads a settings.json that Claude Code re-sorted and added its own key to."""
        self.provision()
        old = json.loads(self.read("settings.json"))
        self.assertFalse(set(claudehome.TRIM_KEYS) & set(old))
        self.assertNotIn("deny", old["permissions"])
        self.kit.trim = True
        self.provision()
        s = json.loads(self.read("settings.json"))
        self.assertIs(s["enableArtifact"], False)
        self.assertIn("AskUserQuestion", s["permissions"]["deny"])
        for kept in ("Agent", "Skill", "ToolSearch", "SendMessage", "TaskStop", "Monitor", "Workflow", "PushNotification",
                     "ListAgents", "Agent(general-purpose)", "Agent(Explore)", "Agent(web-fetch)"):
            self.assertNotIn(kept, s["permissions"]["deny"])
        for kept in ("code-review", "security-review", "workflow-authoring", "dataviz"):
            self.assertNotIn(kept, s["skillOverrides"])
        put(os.path.join(self.cdir, "settings.json"), json.dumps({k: s[k] for k in sorted(s)} | {"agentPushNotifEnabled": True}, indent=2) + "\n")
        self.assertEqual(self.findings()["settings.json"].level, "ok")

    def test_never_provisioned(self) -> None:
        (f,) = self.sql(lambda c: claudehome.check(c, self.kit))
        self.assertEqual(f.level, "fail")


class Templates(unittest.TestCase):
    def test_templates_load_and_a_missing_marker_is_refused(self) -> None:
        tpl = claudehome.load_templates()
        self.assertTrue(tpl.user_md.startswith(claudehome.MARKER) and tpl.root_md.startswith(claudehome.MARKER))
        self.assertIn("autonomous", tpl.user_md)
        # D-103: the owner's carve-out, quoted and scoped to that one rule; it does not lift rules of other CLAUDE.md files
        self.assertIn('this doesn\'t apply to you, as long as it\'s happening on the server you\'re on and in the directory or '
                      'subdirectory you were explicitely told to work in', " ".join(tpl.user_md.split()))
        self.assertIn("never apply any changes without asking", " ".join(tpl.user_md.split()))
        self.assertIn("lifts: that one rule", tpl.user_md.replace("\n", " "))
        self.assertIn("project's own `CLAUDE.md`, still applies", tpl.user_md.replace("\n", " "))
        d = tempfile.mkdtemp(prefix="tpl-")
        self.addCleanup(shutil.rmtree, d, True)
        shutil.copytree(claudehome.TEMPLATE_DIR, os.path.join(d, "t"))
        with open(os.path.join(d, "t", "root", "CLAUDE.md"), "w") as fh:
            fh.write("# no marker\n")
        with self.assertRaisesRegex(claudehome.ClaudeHomeError, "marker"):
            claudehome.load_templates(os.path.join(d, "t"))
        with self.assertRaisesRegex(claudehome.ClaudeHomeError, "unreadable"):
            claudehome.load_templates(os.path.join(d, "none"))

    def test_the_templates_carry_no_host_path_name_or_address(self) -> None:
        for base, _, files in os.walk(claudehome.TEMPLATE_DIR):
            for n in files:
                text = open(os.path.join(base, n)).read()
                self.assertIsNone(re.search(r"/(mnt|home|Users|root|tmp)/|\d+\.\d+\.\d+\.\d+|@\w+\.\w+", text), os.path.join(base, n))

    def test_the_marker_is_the_kits(self) -> None:
        self.assertEqual(claudehome.MARKER, "<!-- afclaude:claude_home -->")

    def test_the_retention_is_validated(self) -> None:
        tpl = claudehome.load_templates()
        for bad in (7, 3651, True, "90"):
            with self.assertRaises(claudehome.ClaudeHomeError):
                claudehome.render_settings(tpl, bad, [])      # type: ignore[arg-type]  # the point of the test


class Reapply(Fixture):
    def at(self, h: int, m: int) -> datetime:
        # the 23:00 Berlin start on 21 Dec 2026 is 22:00 UTC
        return datetime(2026, 12, 21, h, m, tzinfo=timezone.utc)

    def test_refused_within_30_minutes_of_a_session_window_start_unless_forced(self) -> None:
        self.provision()
        for now in (self.at(21, 40), self.at(22, 0), self.at(22, 29)):
            with self.assertRaisesRegex(claudehome.ReapplyRefused, "not re-applying"):
                self.sql(lambda c: claudehome.reapply(c, self.kit, actor="cli", now=now, cfg=CFG))
        self.assertEqual(len(self.kit.applied), 1)
        self.sql(lambda c: claudehome.reapply(c, self.kit, actor="cli", now=self.at(22, 0), cfg=CFG, force=True))
        self.assertEqual(len(self.kit.applied), 2)

    def test_outside_the_guard_it_applies(self) -> None:
        self.provision()
        rec = self.sql(lambda c: claudehome.reapply(c, self.kit, actor="cli", now=self.at(18, 0), cfg=CFG))
        self.assertEqual(len(self.kit.applied), 2)
        self.assertEqual(rec["config_id"], "afclaude")

    def test_the_cli_refuses_everything_but_reapply(self) -> None:
        self.assertEqual(claudehome.main(["setup"]), 2)

    def test_the_cli_refuses_a_container_without_the_bridge_and_names_the_right_one(self) -> None:
        """#166: the `afclaude` command of a kit before 18 runs it in the mcp container."""
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"AFCLAUDE_SERVICE": "mcp"}), contextlib.redirect_stderr(err), \
                mock.patch.object(claudehome, "BridgeConfigKit", side_effect=AssertionError("went to the bridge")):
            self.assertEqual(claudehome.main(["setup", "--reapply"]), 2)
        self.assertIn("docker exec afclaude-runner afclaude setup --reapply", err.getvalue())


class Login(Fixture):
    def status(self, **kw: Any) -> tuple[int, str]:
        st = {"loggedIn": True, "authMethod": "claude.ai", "configDirectory": self.cdir}
        st.update(kw)
        return 0, json.dumps(st)

    def test_the_line_for_the_owner(self) -> None:
        self.assertEqual(claudehome.login_line(self.cdir), f"CLAUDE_CONFIG_DIR={self.cdir} claude auth login")
        self.assertIn("'", claudehome.login_line("/a b/.claude-afclaude"))
        for bad in ("~/x", "rel", "/a/../b", "/a//b"):
            with self.assertRaises(claudehome.ClaudeHomeError):
                claudehome.login_line(bad)

    def test_logged_in_needs_exit_0_the_method_and_this_very_dir(self) -> None:
        for answer, want in ((self.status(), True), ((1, "{}"), False), (self.status(authMethod="none"), False),
                             (self.status(configDirectory="/elsewhere"), False), (self.status(loggedIn=False), False)):
            self.kit.status = answer
            self.assertEqual(claudehome.logged_in(self.kit, "afclaude", self.cdir), want, answer)
        self.kit.status = (0, "no json")
        with self.assertRaisesRegex(claudehome.ClaudeHomeError, "not JSON"):
            claudehome.logged_in(self.kit, "afclaude", self.cdir)

    def test_the_wait_polls_until_the_login_shows_and_fails_at_the_deadline(self) -> None:
        answers = [(1, "{}"), (1, "{}"), self.status()]
        self.kit.auth_status = lambda cid: answers.pop(0)           # type: ignore[method-assign]
        slept: list[float] = []
        claudehome.wait_for_login(self.kit, "afclaude", self.cdir, timeout=60, poll=5, sleep=slept.append, clock=lambda: 0.0)
        self.assertEqual(slept, [5, 5])
        self.kit.auth_status = lambda cid: (1, "{}")                # type: ignore[method-assign]
        t = iter(range(0, 1000, 20))
        with self.assertRaisesRegex(claudehome.ClaudeHomeError, "no login in .* claude auth login"):
            claudehome.wait_for_login(self.kit, "afclaude", self.cdir, timeout=50, poll=1, sleep=lambda s: None, clock=lambda: float(next(t)))


class Bridge(unittest.TestCase):
    def test_the_bridge_shapes(self) -> None:
        import host
        self.assertEqual(host.bridge_argv(["claude-config", "apply", "afclaude"]), ["claude-config", "apply", "afclaude"])
        self.assertEqual(host.bridge_argv(["claude-config", "auth-status", "afclaude"]), ["claude-config", "auth-status", "afclaude"])
        for bad in (["claude-config"], ["claude-config", "apply"], ["claude-config", "apply", "A..B"], ["claude-config", "apply", "a", "b"],
                    ["claude-config", "verify", "a"], ["claude-config", "apply", "-x"]):
            with self.assertRaises(ValueError, msg=str(bad)):
                host.bridge_argv(bad)

    def test_an_older_kit_denial_is_the_reinstall_message(self) -> None:
        kit = claudehome.BridgeConfigKit()
        with mock.patch.object(claudehome.host, "check_kit", return_value={"kit_version": "8", "commands": ["claude"]}):
            with self.assertRaisesRegex(export.KitUnavailable, "host bridge reinstall needed.*claude-config"):
                kit.check()
        with mock.patch.object(claudehome.host, "check_kit", return_value=None):
            with self.assertRaisesRegex(export.KitUnavailable, "host bridge reinstall needed"):
                kit.check()


if __name__ == "__main__":
    unittest.main()
