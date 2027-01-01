#!/usr/bin/env python3
"""claudehome.py: provisioning AFClaude's own Claude config dir (phase 5d X2, docs/phase5d_plan.md §3.2; D-173, D-296, D-051,
D-217, D-103, D-044, D-338, D-235).

The templates live in the repo (`claude_home/`: settings.json, the user-level CLAUDE.md, the root's CLAUDE.md; D-217) and
nothing is written to the host except through the host kit's one command `claude-config apply`:

  render_settings()    settings.json from the template: the SessionStart rules hook and the delegation reminder through the
                       host wrapper (`afclaude hook ...`), `cleanupPeriodDays` from the setting
                       `claude_transcript_retention_days`, the allow rules the README lists, `autoContinueAtUsageLimit`
                       false (D-407: here only, never in the owner's user settings), and the copies of the owner's
                       guard hooks, named by the session's own CLAUDE_CONFIG_DIR (no host path in the file)
  discover_guard_hooks()  the owner's PreToolUse hooks (D-296), read through the kit's `claude-export` from the root that holds
                       the owner's `.claude/settings.json`, byte for byte, each with its sha256 and source path
  build_spec()         the JSON the kit applies: whole files only for the templates and the root's CLAUDE.md, and hook references
                       ({root, sha256}: the KIT copies the owner's original itself, no script bytes leave the container);
                       key-level merges of the config's .claude.json (onboarding, theme, the afclaude MCP entry, trust of the
                       root and each project folder); nothing else
  provision()          one apply, the answer checked against the spec (every path, every sha256), then the record in
                       meta.claude_config through the write path (install.claude_config: audited)
  check()              the drift data for the host check (X7): the hook copies against their recorded checksums and against the
                       owner's current originals (drift = warn, a missing copy = fail), the files against the record
  reapply()            `afclaude setup --reapply`: provision() again between runs (refused within 30 min of a session-window
                       start, like tools/deploy.py; --force overrides), then the owner's login line
  login_line(), wait_for_login()   the owner signs in (`CLAUDE_CONFIG_DIR=<dir> claude auth login`); the wait polls the kit's
                       `claude-config auth-status` until the dir shows `authMethod = claude.ai` and its own `configDirectory`

An older host kit (no `claude-config`) stops every call with "kit command not available, host bridge reinstall needed" (D-235).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

import actions
import export
import host
import schedule
import store
import workroot

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(HERE, "claude_home")
MARKER = "<!-- afclaude:claude_home -->"          # first line of both CLAUDE.md templates (the kit's ROOT_MARKER)
SPEC_VERSION = 1
THEME = "dark"                                     # a fresh config dir shows a theme picker first without one (X0 spike)
OWNER_SETTINGS = ".claude/settings.json"           # the owner's settings in a root, and where the hooks live
OWNER_HOOKS = ".claude/hooks"
HOOK_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(sh|py)\Z")
HOOK_INTERPRETERS = ("bash", "sh", "python3")      # what the kit's settings check lets a hook command start with
HOOKS_MAX = 8
NO_BRIDGE_SERVICES = ("mcp", "web")                # compose.services.yml's AFCLAUDE_SERVICE: no bridge key there (D-339)
# the re-apply as a line for the host: right with every installed kit (the `afclaude` command of a kit before 18 runs it in the mcp container)
REAPPLY = "docker exec afclaude-runner afclaude setup --reapply"
START_GUARD = timedelta(minutes=30)                # no re-apply this close to a session-window start (tools/deploy.py's guard)
LOGIN_TIMEOUT = 900.0
LOGIN_POLL = 5.0
KIT_COMMANDS = ("claude-config", "claude-export")
CLAUDE_WRITTEN = ("agentPushNotifEnabled",)        # settings.json keys Claude Code adds by itself (a Remote Control session does, X0 part 2)
MCP_AFCLAUDE = {"type": "stdio", "command": "afclaude", "args": ["mcp", "stdio"], "env": {}}   # the kit accepts exactly this


class ClaudeHomeError(RuntimeError):
    """The config dir cannot be provisioned or checked (D-235): nothing was recorded; the message says what to fix."""


class ReapplyRefused(ClaudeHomeError):
    """A re-apply would land next to a session-window start."""


# ------------------------------------------------------------------ the host kit

class ConfigKit(export.Kit, Protocol):
    memory_hooks: bool             # known after check()
    trim: bool                     # likewise: takes the D-703 keys

    def apply(self, config_id: str, spec: Mapping[str, Any]) -> dict[str, Any]: ...
    def auth_status(self, config_id: str) -> tuple[int, str]: ...


class BridgeConfigKit(export.BridgeKit):
    """The kit over the bridge: the export's reads (the owner's hooks) and `claude-config apply|auth-status`."""

    memory_hooks = False
    trim = False

    def check(self) -> None:
        try:
            info = getattr(host, "check_kit")(old_ok=True, oldest=getattr(host, "NEW_ARGS_KIT"))
        except getattr(host, "HostKitError") as e:
            raise ClaudeHomeError(f"the host kit does not match this code: {e}") from e
        if info is None or not set(KIT_COMMANDS) <= set(info.get("commands", [])):
            raise export.KitUnavailable(f"{export.KIT_MISSING}: the installed kit lacks "
                                        f"{' and '.join(c for c in KIT_COMMANDS if c not in (info or {}).get('commands', []))}")
        self.memory_hooks = int(info["kit_version"]) >= MEMORY_HOOKS_KIT
        self.trim = int(info["kit_version"]) >= TRIM_KIT

    def apply(self, config_id: str, spec: Mapping[str, Any]) -> dict[str, Any]:
        proc = self._call(["claude-config", "apply", config_id])
        try:
            out, err = proc.communicate(json.dumps(spec).encode(), timeout=export.CALL_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise ClaudeHomeError(f"claude-config apply did not answer within {export.CALL_TIMEOUT} s") from None
        self._rc(proc.returncode, err, "claude-config apply")
        try:
            answer = json.loads(out.decode("utf-8"))
        except ValueError as e:
            raise ClaudeHomeError(f"claude-config apply answered something that is not JSON: {e}") from e
        if not isinstance(answer, dict):
            raise ClaudeHomeError("claude-config apply answered something that is not an object")
        return answer

    def auth_status(self, config_id: str) -> tuple[int, str]:
        proc = self._call(["claude-config", "auth-status", config_id])
        try:
            out, err = proc.communicate(None, timeout=export.CALL_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise ClaudeHomeError(f"claude-config auth-status did not answer within {export.CALL_TIMEOUT} s") from None
        if proc.returncode == 126:
            self._rc(126, err, "claude-config auth-status")
        return proc.returncode, out.decode("utf-8", "replace")


# ------------------------------------------------------------------ the templates

@dataclass(frozen=True)
class Templates:
    settings: dict[str, Any]
    user_md: str
    root_md: str


def load_templates(directory: str = TEMPLATE_DIR) -> Templates:
    """The three template files of `claude_home/`; both CLAUDE.md carry the marker line (the kit refuses a file without it,
    and never overwrites a root CLAUDE.md that lacks it)."""
    def read(rel: str) -> str:
        try:
            with open(os.path.join(directory, rel), encoding="utf-8") as fh:
                return fh.read()
        except OSError as e:
            raise ClaudeHomeError(f"template {rel} of {directory} unreadable: {e.strerror}") from e
    try:
        settings = json.loads(read("settings.json"))
    except ValueError as e:
        raise ClaudeHomeError(f"template settings.json is not JSON: {e}") from e
    if not isinstance(settings, dict):
        raise ClaudeHomeError("template settings.json must be an object")
    user_md, root_md = read("CLAUDE.md"), read(os.path.join("root", "CLAUDE.md"))
    for name, text in (("CLAUDE.md", user_md), ("root/CLAUDE.md", root_md)):
        if text.split("\n", 1)[0] != MARKER:
            raise ClaudeHomeError(f"template {name} must start with the marker line {MARKER}")
    return Templates(settings, user_md, root_md)


@dataclass(frozen=True)
class GuardHook:
    """One of the owner's hook scripts, copied by the kit (D-296): only its checksum is kept here, never its bytes. `source`:
    the path on the host it was read from."""
    name: str
    source: str
    sha256: str
    event: str
    matcher: Optional[str]
    interpreter: str
    timeout: int
    status: Optional[str]

    def command(self) -> str:
        return f'{self.interpreter} "$CLAUDE_CONFIG_DIR/hooks/{self.name}"'


MEMORY_HOOKS = ("hook session-limit", "hook memory-report")      # how the template's memory hooks end
MEMORY_HOOKS_KIT = 16                                            # the first kit that takes them (an older one refuses the file)


def drop_memory_hooks(settings: dict[str, Any]) -> None:
    """For a kit older than MEMORY_HOOKS_KIT: the template without the memory hooks, and no event left empty."""
    hooks = settings.get("hooks", {})
    for event in list(hooks):
        for group in hooks[event]:
            group["hooks"] = [h for h in group["hooks"] if not h["command"].endswith(MEMORY_HOOKS)]
        hooks[event] = [g for g in hooks[event] if g["hooks"]]
        if not hooks[event]:
            del hooks[event]


# What the template takes out of what Claude Code loads into every request of AFClaude's sessions (D-703). Kept on purpose:
# Agent, Skill, ToolSearch, SendMessage, TaskStop, Monitor, WebSearch, Workflow (the full review runs as a workflow, D-648),
# PushNotification (phone_push.py), ListAgents (rc_continue.py), ReportFindings (code reviews), the skills code-review,
# security-review, workflow-authoring and dataviz, and the agents general-purpose, Explore, web-fetch and the repo's own.
#   disableClaudeAiConnectors   the account's connectors (mail, design, cloud): no AFClaude prompt uses one
#   syncClaudeAiSkills          the account's claude.ai skills (office files, browser, design): not AFClaude's work
#   syncClaudeAiPlugins         the account's claude.ai plugins with their skills, agents and MCP servers: same
#   enableArtifact              the claude.ai page tools and their instructions: a run never publishes a page
#   skillOverrides              bundled skills nothing in AFClaude calls (disableBundledSkills would also take the reviews)
#   permissions.deny:
#     AskUserQuestion, EnterPlanMode, ExitPlanMode   a popup freezes an unattended run (D-423); questions go through
#                                                    `tasks.py question ask`
#     ScheduleWakeup, Cron*, RemoteTrigger           runs are timed by AFClaude's own timers and background shells
#     EnterWorktree, ExitWorktree                    worktrees are made with git
#     NotebookEdit                                   no notebooks
#     PublishPlugin, SavePlugin, ShareOnboardingGuide   publishing and onboarding: never part of a run
#     Agent(claude|claude-code-guide|Plan|statusline-setup)   agent types no prompt or worker uses
TRIM_KEYS = ("disableClaudeAiConnectors", "syncClaudeAiSkills", "syncClaudeAiPlugins", "enableArtifact", "skillOverrides")
TRIM_KIT = 17                                                    # the first kit that takes them and permissions.deny


def drop_trim(settings: dict[str, Any]) -> None:
    """For a kit older than TRIM_KIT: the template without the D-703 keys and deny rules."""
    for key in TRIM_KEYS:
        settings.pop(key, None)
    settings.get("permissions", {}).pop("deny", None)


def render_settings(tpl: Templates, retention_days: int, hooks: Sequence[GuardHook], memory_hooks: bool = False,
                    trim: bool = False) -> str:
    """The settings.json text: the template, `cleanupPeriodDays` from the setting, the guard hooks pointing at their copies
    through the session's CLAUDE_CONFIG_DIR (no host path anywhere in the file)."""
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not 30 <= retention_days <= 3650:
        raise ClaudeHomeError(f"claude_transcript_retention_days must be 30..3650, got {retention_days!r}")
    d: dict[str, Any] = json.loads(json.dumps(tpl.settings))
    d["cleanupPeriodDays"] = retention_days
    if not memory_hooks:
        drop_memory_hooks(d)
    if not trim:
        drop_trim(d)
    groups: dict[tuple[str, Optional[str]], list[dict[str, Any]]] = {}
    for h in hooks:
        entry: dict[str, Any] = {"type": "command", "command": h.command(), "timeout": h.timeout}
        if h.status:
            entry["statusMessage"] = h.status
        groups.setdefault((h.event, h.matcher), []).append(entry)
    for (event, matcher), entries in groups.items():
        group: dict[str, Any] = {"hooks": entries}
        if matcher:
            group = {"matcher": matcher, **group}
        d.setdefault("hooks", {}).setdefault(event, []).append(group)
    return json.dumps(d, indent=2) + "\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_spec(tpl: Templates, *, root_index: int, root: str, retention_days: int, hooks: Sequence[GuardHook],
               hooks_root_index: int, project_paths: Sequence[str], memory_hooks: bool = False,
               trim: bool = False) -> dict[str, Any]:
    """The `claude-config apply` spec (kit: docker/host-kit/host_exec.py): see the module doc. A guard hook is a reference
    ({root: index of host.json's roots, sha256}), never its bytes: the kit reads the owner's original itself and checks the
    checksum, so the container cannot put a script of its own on the host."""
    trusted = {p: {"hasTrustDialogAccepted": True} for p in [root, *sorted(set(project_paths))]}
    return {
        "version": SPEC_VERSION,
        "config_files": {"settings.json": render_settings(tpl, retention_days, hooks, memory_hooks, trim), "CLAUDE.md": tpl.user_md},
        "hooks": {h.name: {"root": hooks_root_index, "sha256": h.sha256} for h in sorted(hooks, key=lambda x: x.name)},
        "claude_json": {"hasCompletedOnboarding": True, "theme": THEME, "mcpServers": {"afclaude": dict(MCP_AFCLAUDE)},
                        "projects": trusted},
        "root": {"index": root_index, "files": {"CLAUDE.md": tpl.root_md}},
    }


def spec_sha256(spec: Mapping[str, Any]) -> str:
    return sha(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode())


def expected_files(spec: Mapping[str, Any]) -> dict[str, str]:
    """{path as the kit reports it: sha256} of every whole file the spec writes (`.claude.json` is merged, not whole)."""
    out = {n: sha(t.encode("utf-8")) for n, t in spec["config_files"].items()}
    out.update({f"hooks/{n}": ref["sha256"] for n, ref in spec["hooks"].items()})
    out["root/CLAUDE.md"] = sha(spec["root"]["files"]["CLAUDE.md"].encode("utf-8"))
    return out


# ------------------------------------------------------------------ X2's spec over the carried values (phase 5e G6)

# Members of a bundle's `claude/root/` part that X2's spec owns on the new side (shared-mode exports carry the workspace
# root's own files for reference, design 11.5): the root's CLAUDE.md is written from the template (`root.files`), and the
# guard hooks are registered once, in the config dir's settings.json, from the copies in its hooks/ (D-296): a carried
# `.claude/settings.json` (a second registration of them) or `.claude/hooks/` file is never restored into the new root.
SPEC_OWNED_ROOT = ("claude/root/CLAUDE.md", "claude/root/.claude/settings.json", "claude/root/.claude/hooks/")
# A shared-mode bundle's `claude/config/` part is the owner's user-level dir (design 11.5: settings, CLAUDE.md, hooks of what
# AFClaude's sessions ran under): AFClaude's own config dir gets its own settings, CLAUDE.md and hook copies from the spec, and
# `claude-config apply` refuses a CLAUDE.md without its marker line, so these are never restored from a shared-mode bundle.
SHARED_OWNED_CONFIG = ("claude/config/settings.json", "claude/config/CLAUDE.md", "claude/config/hooks/")
CARRIED_JSON = "claude/config/.claude.json"


def spec_owned(member: str, shared: bool = False) -> bool:
    """Is the bundle member one the spec owns on the new side (never restored, listed as a difference)? `shared`: the bundle was
    made in shared mode (its config part is the owner's)."""
    owned = SPEC_OWNED_ROOT + (SHARED_OWNED_CONFIG if shared else ())
    return any(member == p or (p.endswith("/") and member.startswith(p)) for p in owned)


def restorable(members: Sequence[str], shared: bool = False) -> tuple[list[str], list[str]]:
    """(the members a restore writes, the members the spec owns): X5's claude-restore writes the first list only."""
    return [m for m in members if not spec_owned(m, shared)], [m for m in members if spec_owned(m, shared)]


def carried_differences(spec: Mapping[str, Any], carried: Mapping[str, bytes]) -> list[str]:
    """One line per carried value that differs from what the spec writes on the new side, for the restore record (the spec
    wins in every case: the carried `mcpServers.afclaude` is the old install's host-venv form, the carried root files are
    the owner's restriction text and a second guard-hook registration). `carried`: bundle member -> its bytes (only the
    members present). Silent about a value that is equal; never raises on an unreadable carried file, it lists that too."""
    out: list[str] = []
    want_md = spec["root"]["files"]["CLAUDE.md"].encode("utf-8")
    for m in sorted(carried):
        if m == "claude/root/CLAUDE.md" and carried[m] != want_md:
            out.append(f"{m}: carried sha256 {sha(carried[m])[:12]}, the template's {sha(want_md)[:12]}: the template is written")
        elif m.startswith("claude/config/") and m != CARRIED_JSON and spec_owned(m, True):
            out.append(f"{m}: carried (sha256 {sha(carried[m])[:12]}), not restored: the owner's own file; AFClaude's config dir "
                       "gets its settings, CLAUDE.md and guard-hook copies from the spec")
        elif m != "claude/root/CLAUDE.md" and spec_owned(m):
            out.append(f"{m}: carried (sha256 {sha(carried[m])[:12]}), not restored: the guard hooks are registered once, in "
                       "the config dir's settings.json")
    if CARRIED_JSON in carried:
        try:
            data = json.loads(carried[CARRIED_JSON].decode("utf-8"))
            have = (data.get("mcpServers") or {}).get("afclaude") if isinstance(data, dict) else None
        except (ValueError, AttributeError):
            out.append(f"{CARRIED_JSON}: not readable as JSON, mcpServers.afclaude is written from the spec")
            return out
        want = spec["claude_json"]["mcpServers"]["afclaude"]
        if have is not None and have != want:
            out.append(f"{CARRIED_JSON}: mcpServers.afclaude carried as {json.dumps(have, sort_keys=True)}, the spec's "
                       f"{json.dumps(want, sort_keys=True)} is written")
    return out


# ------------------------------------------------------------------ the owner's guard hooks (D-296)

def _hook_commands(settings: Mapping[str, Any]) -> list[tuple[str, Optional[str], str, Optional[int], Optional[str]]]:
    """(event, matcher, command, timeout, statusMessage) of every PreToolUse command hook of the owner's settings."""
    out: list[tuple[str, Optional[str], str, Optional[int], Optional[str]]] = []
    groups = (settings.get("hooks") or {}).get("PreToolUse") or []
    if not isinstance(groups, list):
        raise ClaudeHomeError("the owner's settings.json hooks.PreToolUse is not a list")
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get("hooks"), list):
            raise ClaudeHomeError("the owner's settings.json has a PreToolUse group that is not {matcher, hooks: [...]}")
        for h in g["hooks"]:
            if isinstance(h, dict) and h.get("type") == "command" and isinstance(h.get("command"), str):
                timeout = h.get("timeout")
                status = h.get("statusMessage")
                out.append(("PreToolUse", g.get("matcher") if isinstance(g.get("matcher"), str) else None, h["command"],
                            timeout if isinstance(timeout, int) and not isinstance(timeout, bool) else None,
                            status if isinstance(status, str) else None))
    return out


def discover_guard_hooks(kit: export.Kit, root_index: int) -> list[GuardHook]:
    """The owner's PreToolUse hooks of the root `root_index` (host.json's roots): `.claude/settings.json` names them, each
    must be `[bash|sh|python3] <absolute path under that root's .claude/hooks/>`; read byte for byte through the kit. A hook
    that cannot be copied (outside that folder, another interpreter, unreadable) stops this with its name: the owner's safety
    hooks are never silently left out (D-296, D-235)."""
    scope = export.Scope("root", str(root_index))
    listing = kit.listing(scope, (OWNER_SETTINGS, OWNER_HOOKS))
    present = {e.path for e in listing.files()}
    if OWNER_SETTINGS not in present:
        raise ClaudeHomeError(f"root {root_index} of host.json has no {OWNER_SETTINGS}: the owner's guard hooks are not there "
                              "(name the root that holds them)")
    stage = tempfile.mkdtemp(prefix="afclaude-hooks-")
    try:
        got = kit.fetch(scope, [OWNER_SETTINGS], os.path.join(stage, "s"))
        with open(got[OWNER_SETTINGS].local, encoding="utf-8") as fh:
            try:
                settings = json.load(fh)
            except ValueError as e:
                raise ClaudeHomeError(f"the owner's {OWNER_SETTINGS} is not JSON: {e}") from e
        if not isinstance(settings, dict):
            raise ClaudeHomeError(f"the owner's {OWNER_SETTINGS} is not an object")
        wanted: list[tuple[str, Optional[str], str, str, int, Optional[str]]] = []   # event, matcher, interpreter, rel, timeout, status
        for event, matcher, command, timeout, status in _hook_commands(settings):
            try:
                parts = shlex.split(command)
            except ValueError as e:
                raise ClaudeHomeError(f"the owner's hook command {command[:80]!r} cannot be read: {e}") from e
            interp = parts.pop(0) if parts and parts[0] in HOOK_INTERPRETERS else "bash"
            if len(parts) != 1 or not os.path.isabs(parts[0]):
                raise ClaudeHomeError(f"the owner's hook command {command[:80]!r} is not `[bash|sh|python3] <absolute path>`: "
                                      "not copied")
            rel = os.path.relpath(os.path.normpath(parts[0]), listing.base)
            if rel.startswith("..") or not rel.startswith(OWNER_HOOKS + "/") or "/" in rel[len(OWNER_HOOKS) + 1:] \
                    or not HOOK_NAME.match(os.path.basename(rel)):
                raise ClaudeHomeError(f"the owner's hook {parts[0]!r} is not a script directly in {OWNER_HOOKS}/ of root "
                                      f"{root_index}: not copied")
            if rel not in present:
                raise ClaudeHomeError(f"the owner's hook {parts[0]!r} is named in {OWNER_SETTINGS} but is not there")
            wanted.append((event, matcher, interp, rel, timeout or 10, status))
        if not wanted:
            raise ClaudeHomeError(f"{OWNER_SETTINGS} of root {root_index} names no PreToolUse command hook: nothing to copy (D-296)")
        if len(wanted) > HOOKS_MAX or len({w[3] for w in wanted}) != len(wanted):
            raise ClaudeHomeError(f"the owner's hooks are more than {HOOKS_MAX} or name one script twice: not copied")
        files = kit.fetch(scope, [w[3] for w in wanted], os.path.join(stage, "h"))
        out: list[GuardHook] = []
        for event, matcher, interp, rel, timeout, status in wanted:
            with open(files[rel].local, "rb") as fh:
                data = fh.read()
            if sha(data) != files[rel].sha256 or not data:
                raise ClaudeHomeError(f"the owner's hook {rel} is empty or changed while it was read")
            out.append(GuardHook(os.path.basename(rel), os.path.join(listing.base, rel), sha(data), event, matcher, interp,
                                 timeout, status))
        return out
    finally:
        shutil.rmtree(stage, ignore_errors=True)


# ------------------------------------------------------------------ provisioning

@dataclass(frozen=True)
class Place:
    root: str
    config_dir: str
    config_id: str
    root_index: int


def place(conn: sqlite3.Connection, kit: export.Kit) -> Place:
    """Where AFClaude's own config dir is, and which of host.json's entries name it: separate mode and a root that setup
    or a restore chose are required; host.json must list the dir (the owner's install: --claude-config-dir) and the root."""
    values = {k: actions.get_setting(conn, k) for k in ("working_root", "working_root_origin", "claude_config_mode")}
    root = values["working_root"]
    if root is None:
        raise ClaudeHomeError("no working root is set: the setup chooses it first (D-187)")
    if values["claude_config_mode"] != workroot.MODE_SEPARATE or values["working_root_origin"] == workroot.ORIGIN_LEGACY:
        raise ClaudeHomeError("AFClaude's own Claude config dir is provisioned in separate mode only "
                              f"(claude_config_mode = {values['claude_config_mode']}, working_root_origin = "
                              f"{values['working_root_origin']}): this install runs in the shared dir")
    cdir = workroot.afclaude_config_dir(root)
    conf = kit.host_config()
    ids = [k for k, v in (conf.get("config_dirs") or {}).items() if v == cdir]
    if len(ids) != 1:
        raise ClaudeHomeError(f"host.json does not list {cdir} as a config dir: run docker/install_host_bridge.sh again on "
                              f"the host with the same arguments and --claude-config-dir {cdir}")
    roots = list(conf.get("roots") or [])
    if root not in roots:
        raise ClaudeHomeError(f"host.json does not list the working root {root} among its roots {roots}: run "
                              f"docker/install_host_bridge.sh again with --root {root}")
    return Place(root, cdir, ids[0], roots.index(root))


def project_paths(conn: sqlite3.Connection, root: str) -> list[str]:
    """The folders of the projects under the working root (trusted, D-051)."""
    rows = conn.execute("SELECT path FROM projects WHERE path IS NOT NULL").fetchall()
    return sorted({r[0] for r in rows if isinstance(r[0], str) and r[0].startswith(root.rstrip("/") + "/")
                   and os.path.normpath(r[0]) == r[0]})


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def provision(conn: sqlite3.Connection, kit: ConfigKit, *, hooks_root_index: Optional[int] = None,
              guard_hooks: Optional[Sequence[GuardHook]] = None, templates: Optional[Templates] = None,
              actor: str, via: str = "cli") -> dict[str, Any]:
    """Apply the templates, the guard-hook copies and the key-level merges to AFClaude's own config dir through the kit, check
    the kit's answer against the spec (a path or checksum that differs is an error), and record the result in
    meta.claude_config (audited, as `actor`: the caller's, identity.cli_actor() for a command line). `hooks_root_index`: the root of host.json that holds the owner's hooks (default: the one the
    last application used); `guard_hooks`: the hooks as the caller read them (tests). -> the record."""
    kit.check()
    pl = place(conn, kit)
    previous = actions.claude_config_record(conn)
    if guard_hooks is None:
        idx = hooks_root_index if hooks_root_index is not None else (previous["hooks_root_index"] if previous else None)
        if idx is None:
            raise ClaudeHomeError("name the root of host.json that holds the owner's guard hooks (--hooks-root INDEX): the "
                                  "first provisioning copies them (D-296)")
        guard_hooks = discover_guard_hooks(kit, idx)
    elif not guard_hooks:
        raise ClaudeHomeError("no guard hooks to copy: the owner's safety hooks are part of AFClaude's folder (D-296)")
    hooks_idx = hooks_root_index if hooks_root_index is not None else (previous["hooks_root_index"] if previous else pl.root_index)
    tpl = templates or load_templates()
    retention = actions.get_setting(conn, "claude_transcript_retention_days")
    spec = build_spec(tpl, root_index=pl.root_index, root=pl.root, retention_days=retention, hooks=guard_hooks,
                      hooks_root_index=hooks_idx, project_paths=project_paths(conn, pl.root), memory_hooks=kit.memory_hooks, trim=kit.trim)
    want = expected_files(spec)
    answer = kit.apply(pl.config_id, spec)
    results, sums = answer.get("results"), answer.get("sha256")
    if answer.get("config") != pl.config_id or not isinstance(results, dict) or not isinstance(sums, dict) \
            or not set(want) <= set(sums) <= set(want) | {".claude.json"} or any(sums[k] != want[k] for k in want) \
            or not set(want) <= set(results) <= set(want) | {".claude.json"}:
        raise ClaudeHomeError(f"the host kit's answer does not match the spec it was given (wrote {sorted(results or {})}, "
                              f"checksums {sums}): the config dir {pl.config_dir} may be half written; nothing was recorded")
    if previous is not None and previous["spec_sha256"] == spec_sha256(spec) and previous["files"] == want \
            and previous["config_id"] == pl.config_id and previous["hooks_root_index"] == hooks_idx \
            and [(h["name"], h["source"], h["sha256"]) for h in previous["hooks"]] == [(h.name, h.source, h.sha256) for h in guard_hooks]:
        return previous                  # the same spec again: nothing changed on the host or in the record (idempotent)
    copied = now_iso()
    record = {"applied_at": copied, "config_dir": pl.config_dir, "config_id": pl.config_id, "root": pl.root,
              "root_index": pl.root_index, "spec_sha256": spec_sha256(spec), "files": want, "hooks_root_index": hooks_idx,
              "hooks": [{"name": h.name, "source": h.source, "sha256": h.sha256, "copied_at": copied} for h in guard_hooks]}
    actions.perform(conn, "install.claude_config", {"record": record}, actor=actor, via=via)
    return record


# ------------------------------------------------------------------ drift data for the host check (X7)

@dataclass(frozen=True)
class Finding:
    name: str
    level: str          # ok | warn | fail
    text: str


def _fetch_sha(kit: export.Kit, scope: export.Scope, rel: str, stage: str) -> Optional[str]:
    present = {e.path for e in kit.listing(scope, (rel,)).files()}
    if rel not in present:
        return None
    return kit.fetch(scope, [rel], tempfile.mkdtemp(dir=stage))[rel].sha256         # one directory per fetch: the kit names members by number


def _claude_added(kit: export.Kit, scope: export.Scope, want: str, stage: str) -> list[str]:
    """The keys Claude Code itself added to a settings.json that is otherwise exactly what was applied (checksum `want`); [] = something else
    differs. Only on/off values of the keys in CLAUDE_WRITTEN count; the rest is compared through render_settings's own formatting, in any
    order of its few top-level keys: writing its key, Claude Code sorts them its own way."""
    got = kit.fetch(scope, ["settings.json"], tempfile.mkdtemp(dir=stage))["settings.json"]
    with open(got.local, encoding="utf-8") as fh:
        try:
            d = json.load(fh)
        except ValueError:
            return []                                  # not JSON any more: the caller reports the difference
    if not isinstance(d, dict):
        return []
    added = [k for k in CLAUDE_WRITTEN if isinstance(d.get(k), bool)]
    rest = {k: v for k, v in d.items() if k not in added}
    order = list(load_templates().settings)                            # render_settings keeps the template's order
    text = json.dumps({k: rest[k] for k in sorted(rest, key=lambda k: order.index(k) if k in order else len(order))}, indent=2)
    return added if sha((text + "\n").encode("utf-8")) == want else []


def check(conn: sqlite3.Connection, kit: export.Kit, templates: Optional[Templates] = None) -> list[Finding]:
    """What the host check shows about AFClaude's own config dir (read-only, through the kit): each recorded file on the host
    against its recorded checksum (missing = fail, changed = warn; a settings.json that differs only by a key Claude Code writes
    itself is ok); each guard hook's copy, and the owner's current original
    against the checksum recorded at copy time (D-296: the owner re-copies, so a changed original is a warn, a missing copy a
    fail); the templates as they are now against what was applied (a template change that was not re-applied = warn);
    `cleanupPeriodDays` present in settings.json."""
    rec = actions.claude_config_record(conn)
    if rec is None:
        return [Finding("claude_config", "fail", "AFClaude's own Claude config dir was never provisioned (afclaude setup)")]
    out: list[Finding] = []
    stage = tempfile.mkdtemp(prefix="afclaude-check-")
    try:
        cscope, rscope = export.Scope("config", rec["config_id"]), export.Scope("root", str(rec["root_index"]))
        for path, want in sorted(rec["files"].items()):
            scope, rel = (rscope, path[len("root/"):]) if path.startswith("root/") else (cscope, path)
            have = _fetch_sha(kit, scope, rel, stage)
            if have is None:
                out.append(Finding(path, "fail", f"{path} is missing on the host: {REAPPLY}"))
            elif have != want and path == "settings.json" and (added := _claude_added(kit, scope, want, stage)):
                out.append(Finding(path, "ok", f"{path} matches (Claude Code itself added {', '.join(added)})"))
            elif have != want:
                out.append(Finding(path, "warn", f"{path} differs from what AFClaude applied: edited by hand? "
                                                 f"{REAPPLY} puts it back"))
            else:
                out.append(Finding(path, "ok", f"{path} matches"))
        for h in rec["hooks"]:
            orig = _fetch_sha(kit, rscope if rec["hooks_root_index"] == rec["root_index"] else
                              export.Scope("root", str(rec["hooks_root_index"])), f"{OWNER_HOOKS}/{h['name']}", stage)
            name = f"guard hook {h['name']}"
            if orig is None:
                out.append(Finding(name, "warn", f"the owner's original of {h['name']} ({h['source']}) is gone: "
                                                 "the copy in AFClaude's folder is what runs"))
            elif orig != h["sha256"]:
                out.append(Finding(name, "warn", f"the owner's original of {h['name']} changed since it was copied "
                                                 f"({h['copied_at']}): {REAPPLY} copies it again"))
            else:
                out.append(Finding(name, "ok", f"the copy of {h['name']} matches the owner's original"))
        tpl = templates or load_templates()
        for path, text in (("CLAUDE.md", tpl.user_md), ("root/CLAUDE.md", tpl.root_md)):
            if rec["files"].get(path) != sha(text.encode("utf-8")):
                out.append(Finding(f"template {path}", "warn", f"the template {path} changed since it was applied: "
                                                               f"{REAPPLY}"))
        if any(f.name == "settings.json" and f.level != "fail" for f in out):
            got = kit.fetch(cscope, ["settings.json"], tempfile.mkdtemp(dir=stage))["settings.json"]
            with open(got.local, encoding="utf-8") as fh:
                days = json.load(fh).get("cleanupPeriodDays")
            if isinstance(days, bool) or not isinstance(days, int):
                out.append(Finding("cleanupPeriodDays", "fail", "settings.json has no cleanupPeriodDays: transcripts would be "
                                                                "swept after Claude Code's default 30 days"))
            else:
                out.append(Finding("cleanupPeriodDays", "ok", f"cleanupPeriodDays {days}"))
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return out


# ------------------------------------------------------------------ the owner's login

def login_line(config_dir: str) -> str:
    """The line the owner runs to sign in AFClaude's own dir (the owner's login is the owner's: AFClaude never does it)."""
    if not os.path.isabs(config_dir) or os.path.normpath(config_dir) != config_dir:
        raise ClaudeHomeError(f"the config dir must be an absolute, normalised path, got {config_dir!r}")
    return f"CLAUDE_CONFIG_DIR={shlex.quote(config_dir)} claude auth login"


def logged_in(kit: ConfigKit, config_id: str, config_dir: str) -> bool:
    """`claude auth status` of that dir: exit 0, authMethod claude.ai and the status naming this very dir."""
    rc, text = kit.auth_status(config_id)
    if rc != 0:
        return False
    try:
        st = json.loads(text)
    except ValueError as e:
        raise ClaudeHomeError(f"claude auth status answered something that is not JSON: {e}") from e
    return isinstance(st, dict) and st.get("authMethod") == "claude.ai" and st.get("configDirectory") == config_dir \
        and st.get("loggedIn") is True


def wait_for_login(kit: ConfigKit, config_id: str, config_dir: str, *, timeout: float = LOGIN_TIMEOUT, poll: float = LOGIN_POLL,
                   sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
    """Poll until the owner has signed in; raises when the time runs out (D-235: setup does not go on without the login)."""
    deadline = clock() + timeout
    while True:
        if logged_in(kit, config_id, config_dir):
            return
        if clock() >= deadline:
            raise ClaudeHomeError(f"no login in {config_dir} after {timeout:.0f} s: run `{login_line(config_dir)}` on the host "
                                  "and set up again")
        sleep(poll)


# ------------------------------------------------------------------ afclaude setup --reapply

def start_guard(now: datetime, cfg: Optional[schedule.Config] = None,
                guard: timedelta = START_GUARD) -> Optional[datetime]:
    """The session-window start within `guard` before or after `now`, or None (tools/deploy.py's start guard)."""
    c = cfg if cfg is not None else schedule.load()
    t = now.astimezone(timezone.utc)
    close = [s for s, _ in schedule.session_slots(t - guard, t + guard, c)]
    return close[0] if close else None


def reapply(conn: sqlite3.Connection, kit: ConfigKit, *, force: bool = False, hooks_root_index: Optional[int] = None,
            now: Optional[datetime] = None, cfg: Optional[schedule.Config] = None, actor: str,
            via: str = "cli") -> dict[str, Any]:
    """`afclaude setup --reapply`: provision() again, between runs only: a template change must not reach a running session
    mid-run (plan §5 X2 risk), so it is refused within 30 minutes of a session-window start, like a deploy, unless forced."""
    c = cfg if cfg is not None else schedule.load()
    near = start_guard(now or datetime.now(timezone.utc), c)
    if near is not None and not force:
        raise ReapplyRefused(f"a session-window start is at {near.astimezone(c.zone):%Y-%m-%d %H:%M %Z}: not re-applying "
                             f"within {START_GUARD.total_seconds() / 60:.0f} min of it (a run may be starting); rerun later "
                             "or with --force")
    return provision(conn, kit, hooks_root_index=hooks_root_index, actor=actor, via=via)


def main(argv: Optional[Sequence[str]] = None) -> int:
    import identity
    ap = argparse.ArgumentParser(prog="afclaude setup", description="AFClaude's own Claude config dir (phase 5d X2); the rest of "
                                 "the setup is X3")
    ap.add_argument("setup", nargs="?", help=argparse.SUPPRESS)
    ap.add_argument("--reapply", action="store_true", help="write the config dir again from the templates (between runs)")
    ap.add_argument("--force", action="store_true", help="also within 30 min of a session-window start")
    ap.add_argument("--hooks-root", type=int, metavar="INDEX", help="the root of host.json (0-based) that holds the owner's "
                    ".claude/settings.json and hooks (needed the first time)")
    ap.add_argument("--wait-login", action="store_true", help="after the apply, wait until the owner signed in")
    ap.add_argument("--db", help="the database (default: the install's)")
    a = ap.parse_args(list(argv) if argv is not None else sys.argv[1:])
    if not a.reapply:
        print("afclaude setup: only --reapply is built (the setup itself is phase 5d X3)", file=sys.stderr)
        return 2
    service = os.environ.get("AFCLAUDE_SERVICE")
    if service in NO_BRIDGE_SERVICES:
        print(f"setup --reapply: the {service} container has no host bridge: run it in the runner container, on the host "
              f"`{REAPPLY}` (nothing was changed)", file=sys.stderr)
        return 2
    kit = BridgeConfigKit()
    conn = store.connect(a.db or store.current_db())      # the data folder is AFCLAUDE_DATA (D-180), never the checkout's data/
    try:
        actor = identity.cli_actor(a.db)
        rec = reapply(conn, kit, force=a.force, hooks_root_index=a.hooks_root, actor=actor)
        if not kit.trim:
            print(f"note: the installed host kit is older than {TRIM_KIT}: settings.json was written without the D-703 "
                  "switches; install the current kit and reapply", file=sys.stderr)
        print(json.dumps({"applied": rec["applied_at"], "config_dir": rec["config_dir"], "files": rec["files"],
                          "hooks": [h["name"] for h in rec["hooks"]], "actor": actor}, indent=2, sort_keys=True))
        if not logged_in(kit, rec["config_id"], rec["config_dir"]):
            print(f"\nSign in AFClaude's own Claude folder, on the host:\n  {login_line(rec['config_dir'])}")
            if a.wait_login:
                wait_for_login(kit, rec["config_id"], rec["config_dir"])
                print("signed in")
    except (ClaudeHomeError, export.ExportError, ValueError) as e:
        print(f"setup --reapply failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
