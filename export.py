#!/usr/bin/env python3
"""
export.py: the `claude/` part of the export bundle and its reinstate guide (design §11.2, §11.3; phase 5d step X4 of
docs/phase5d_plan.md §3.4; D-165, D-174, D-161, D-181, D-235).

An export is the 5c bundle (backup.py: kind "export", format version 3) plus the Claude data the install needs to
continue on another server: members `claude/config/...` (the Claude config dir's files) and `claude/root/...` (the working
root's), the manifest's `claude` section (mode, old config dir, old root, credentials yes/no, Claude Code version,
every file with sha256 / size / mtime, what was left out and why, the live-transcript note) and GUIDE.md, generated
from the manifest. Nothing is exported by hand and nothing is a local file besides the bundle (D-181): the files are
read from the host through the kit (`claude-export`, `claude-purge-dry-run`: kit version 10),
staged in a private directory next to the bundle and removed again.

  separate mode  the whole config dir (<root>/.claude-afclaude) minus EXCLUDES (each with its reason), plus the root's
                 CLAUDE.md. New state files a later Claude Code adds go along by default.
  shared mode    (this install's move, 5e) picked out of the shared default dir: per AFClaude session (driven_sessions of
                 the AFClaude kinds, the task-manager registry) its transcript, subagent and tool-result files and
                 file history; per project dir the memory/; from .claude.json the `afclaude` MCP server, the AFClaude
                 paths' project entries and (with credentials) the account block; the settings, hooks and CLAUDE.md files
                 AFClaude needs. The owner confirms the list before the copy: `--shared-selection` prints it with a digest,
                 `--shared-selection --accept DIGEST` (or yes at the prompt) exports exactly that.
  credentials    included by default (D-174): `.credentials.json` and the account block of .claude.json; `--no-credentials`
                 leaves both out (the manifest says which).
  cross-check    for every project the selection touches `claude purge --dry-run` (read-only, through the kit) must list
                 nothing outside the export and the exclude list (a foreign session of the shared dir is a deliberate
                 exclusion); anything else fails the export with the item named: the export is extended, not patched by hand.
  copy           the kit validates each path (inside the allowed dir, no symlink anywhere in it), reads each file to a
                 private spool (once more when its size or mtime changed meanwhile, then it fails) and streams a tar with
                 the file's sha256; the container hashes what it received again. A running session's transcript is
                 copied as it is (its last line may be mid-turn): the manifest names those sessions.

    python3 export.py --out DIR [--no-credentials] [--shared-selection [--accept DIGEST]] [--db PATH]
    python3 export.py guide BUNDLE          # the reinstate guide of a bundle, from its manifest
(`afclaude export ...`.) Against a host kit without the two commands the export stops at once: "kit command not available,
host bridge reinstall needed" (D-234: no silent fallback).
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, IO, Iterable, Iterator, Optional, Protocol, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bundle_crypt  # noqa: E402
import host  # noqa: E402  (untyped: looked up per call below, tests patch it)
import workroot  # noqa: E402

MODES = workroot.MODES
CLAUDE_JSON = ".claude.json"
CREDENTIALS_FILE = ".credentials.json"
SETTINGS_FILE = "settings.json"
# What the owner reads wherever the login is offered (D-174; X0 part 2: the first side to renew a shared login signs the other out).
LOGIN_WARNING = ("Whoever has this file can use the Claude account. The login in it stops working as soon as the old installation renews it, "
                 "which it does by itself while Claude is used there; and using the login on both sides signs one of them out.")
# Claude Code's own cleanup (5e §3.2): transcripts whose file mtime is older than cleanupPeriodDays of the config dir's
# settings.json are deleted by itself; this is its value when none is set (seen with 2.1.356).
CLAUDE_CLEANUP_DEFAULT_DAYS = 30
LAST_CLEANUP = ".last-cleanup"                  # Claude Code touches it at each cleanup (seen with 2.1.356): when the last one ran
CLEANUP_NOTE = "removed by Claude's own cleanup since"
DAY_SECONDS = 86400
# The account block of .claude.json: who the login is. Left out of the copy with --no-credentials (D-174), together with
# CREDENTIALS_FILE.
ACCOUNT_KEYS = ("oauthAccount", "userID", "primaryApiKey", "customApiKeyResponses", "managedSettingsNoticeSeenOrg")
NEVER_EXPORTED = ("primaryApiKey", "customApiKeyResponses")      # API keys: never carried, even with the credentials (D-401)
TRUST_KEYS = ("hasTrustDialogAccepted", "hasCompletedProjectOnboarding", "projectOnboardingSeenCount",
              "hasClaudeMdExternalIncludesApproved", "hasClaudeMdExternalIncludesWarningShown")   # the only keys of the root's entry carried
KEEP_ONBOARDING = ("hasCompletedOnboarding", "theme", "lastOnboardingVersion")   # shared mode: no theme picker on the new host
SHARED_CONFIG_FILES = ("settings.json", "CLAUDE.md")          # + hooks/ : what AFClaude's sessions run under
SHARED_ROOT_PREFIXES = ("CLAUDE.md", ".claude")                # the root's CLAUDE.md and its .claude/settings.json + hooks/
SHARED_ROOT_FILES = ("CLAUDE.md", ".claude/settings.json")
SHARED_HOOK_DIRS = ("hooks", ".claude/hooks")
AFCLAUDE_KINDS = ("task-manager", "review", "request", "own")   # driven_sessions kinds that are AFClaude's own sessions
LEGACY_KINDS = ("keepalive", "task")                          # kinds of rows from before phase 3b: listed as skipped, not carried
OWNER_KIND = "stall"                                          # the owner's stalled sessions AFClaude resumed: not AFClaude's
SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
ANY_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")      # one anywhere in a path
SCOPE_KINDS = ("config", "root", "json")
LIVE_NOTE = ("copied as they were while the session ran: the last line of such a transcript may be mid-turn "
             "(a move exports after the save prompt and the pause, design §11.4, and has none)")
FETCH_TIMEOUT = 3600        # seconds one tar stream may take
CALL_TIMEOUT = 120          # seconds a listing / purge call may take
SPACE_FACTOR = 2.2          # the staged copy + the bundle (gzip-compressed, but the transcripts are mostly incompressible json)
CHUNK = 1024 * 1024
PURGE_ITEM = re.compile(r"^  ([a-z]+):\s+(\S.*)$")
MEMORY_DIR = "memory/"
HISTORY = "history.jsonl"
NAME_MAX = 200              # Claude Code cuts a longer encoded project dir name at 200 characters and adds `-<hash>` (the hash is not reproduced:
                            # a dir is matched by that prefix; not verified against a real long path, a mismatch stops the export, never passes it)
PURGE_COUNT = re.compile(r"^Dry run: ([0-9]+) item\(s\) would be deleted\.$")
PURGE_NONE = re.compile(r"^No Claude Code project data found for ")
KIT_COMMANDS = ("claude-export", "claude-purge-dry-run")
KIT_MISSING = "kit command not available, host bridge reinstall needed"


class ExportError(RuntimeError):
    """The export cannot be made (D-235): nothing was written that looks like a bundle."""


class SelectionPending(ExportError):
    """Shared mode: the selection was shown and nobody confirmed it yet (nothing was read or written)."""


class KitUnavailable(ExportError):
    """The host kit lacks the export commands (an older kit than version 10)."""


# ------------------------------------------------------------------ what is left out (separate mode), each with its reason

@dataclass(frozen=True)
class Exclude:
    pattern: str        # fnmatch on the FIRST path component of a config-relative path ("top"), or on any component ("any")
    where: str          # "top" | "any"
    reason: str


EXCLUDES: tuple[Exclude, ...] = (
    Exclude("cache", "top", "cache: Claude Code's own download and model caches, rebuilt on demand"),
    Exclude("paste-cache", "top", "cache: pasted text, rebuilt on demand"),
    Exclude("image-cache", "top", "cache: pasted images, rebuilt on demand"),
    Exclude("shell-snapshots", "top", "runtime: the old host's shell environment snapshots, wrong on another host"),
    Exclude("session-env", "top", "runtime: per-run environment of live sessions"),
    Exclude("debug", "top", "log: debug output"),
    Exclude("backups", "top", "backup: Claude's rotating copies of .claude.json (the live file is exported)"),
    Exclude("statsig", "top", "cache: feature-flag cache"),
    Exclude("logs", "top", "log: Claude Code's logs"),
    Exclude("todos", "top", "legacy: per-session to-do files of older Claude Code versions (a cache of the session)"),
    Exclude("sessions", "top", "runtime: markers of RUNNING sessions (pid-bound: wrong on another host)"),
    Exclude("remote-settings*", "top", "cache: the organisation's settings, fetched again at start"),
    Exclude("policy-limits*", "top", "cache: the organisation's policy limits, fetched again at start"),
    Exclude("stats-cache.json", "top", "cache: usage statistics cache"),
    Exclude("daemon.log", "top", "log: the daemon's log"),
    Exclude("daemon", "top", "runtime: the background daemon's state and control key, bound to the old host"),
    Exclude("bridge-spawn", "top", "runtime: Remote Control spawn state of the old host"),
    Exclude("jobs", "top", "runtime: state of background jobs of running sessions"),
    Exclude("*.lock", "any", "runtime: lock files"),
)
FOREIGN_REASON = "not AFClaude's: a session of another user of the shared config dir (shared mode)"
HOST_ID_RE = re.compile(r"^[0-9a-f]{64}\Z")
UNTICKED_REASON = "credentials unticked (--no-credentials, D-174)"
LOGIN_MEMBER = "claude/config/" + CREDENTIALS_FILE


def exclusion(rel: str) -> Optional[str]:
    """The reason a config-relative path is not exported (EXCLUDES), or None."""
    parts = rel.split("/")
    for e in EXCLUDES:
        if e.where == "top" and fnmatch.fnmatchcase(parts[0], e.pattern):
            return e.reason
        if e.where == "any" and any(fnmatch.fnmatchcase(p, e.pattern) for p in parts):
            return e.reason
    return None


# ------------------------------------------------------------------ the host kit

@dataclass(frozen=True)
class Scope:
    kind: str           # config | root | json (the one file `.claude.json` of a config dir; for `default` it is ~/.claude.json)
    ident: str          # config: the kit's config id (`default` or a host.json config_dirs key); root: the index of host.json's roots; json: a config id

    def __post_init__(self) -> None:
        if self.kind not in SCOPE_KINDS:
            raise ValueError(f"scope kind {self.kind!r}")


@dataclass(frozen=True)
class Entry:
    path: str           # relative to the scope's base, "/"-separated
    kind: str           # f file | d dir | l symlink | o anything else
    size: int
    mtime: int
    link: Optional[str] = None


@dataclass
class Listing:
    base: str           # the resolved directory on the host (what `claude purge` prints paths under)
    entries: list[Entry]

    def files(self) -> list[Entry]:
        return [e for e in self.entries if e.kind == "f"]


@dataclass(frozen=True)
class Fetched:
    local: str          # the staged copy
    sha256: str
    size: int
    mtime: int


class Kit(Protocol):
    def check(self) -> None: ...
    def host_config(self) -> dict[str, Any]: ...
    def listing(self, scope: Scope, prefixes: Sequence[str] = ()) -> Listing: ...
    def fetch(self, scope: Scope, paths: Sequence[str], dest: str) -> dict[str, Fetched]: ...
    def purge_plan(self, config_id: str, path: str) -> str: ...
    def claude_version(self) -> str: ...
    def host_id(self) -> str: ...


class BridgeKit:
    """The kit over the bridge (host.py: ssh to the host's forced command). Each method is one kit call."""

    def _call(self, remote: list[str]) -> "subprocess.Popen[bytes]":
        if not getattr(host, "in_container")():
            raise ExportError("the export reads the Claude files through the host kit's bridge: run `afclaude export` in "
                              "the AFClaude container")
        argv = getattr(host, "ssh_argv")(getattr(host, "bridge_argv")(remote))
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    @staticmethod
    def _rc(rc: int, err: bytes, what: str) -> None:
        if rc != 0:
            text = err.decode("utf-8", "replace").strip()[:300]
            if rc == 126 and "not whitelisted" in text:
                raise KitUnavailable(f"{KIT_MISSING}: {what}")
            hint = (" (a shared-mode export needs host.json's claude_config_mode shared with an end date that has not passed: run "
                    "`docker/install_host_bridge.sh --claude-config-mode shared` again on the host)"
                    if "claude_config_mode" in text else "")
            raise ExportError(f"{what} failed on the host, rc {rc}: {text}{hint}")

    def _run(self, remote: list[str], what: str) -> bytes:
        proc = self._call(remote)
        try:
            out, err = proc.communicate(None, timeout=CALL_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise ExportError(f"{what} did not answer within {CALL_TIMEOUT} s") from None
        self._rc(proc.returncode, err, what)
        return out

    def check(self) -> None:
        try:
            info = getattr(host, "check_kit")(old_ok=True, oldest=getattr(host, "NEW_ARGS_KIT"))
        except getattr(host, "HostKitError") as e:
            raise ExportError(f"the host kit does not match this code: {e}") from e
        if info is None or not set(KIT_COMMANDS) <= set(info.get("commands", [])):
            raise KitUnavailable(f"{KIT_MISSING}: the installed kit lacks {' and '.join(KIT_COMMANDS)}")

    def host_config(self) -> dict[str, Any]:
        out: dict[str, Any] = getattr(host, "host_config")()
        return out

    def listing(self, scope: Scope, prefixes: Sequence[str] = ()) -> Listing:
        out = self._run(["claude-export", "list", scope.kind, scope.ident, *prefixes], f"claude-export list {scope.kind}")
        return parse_listing(out.decode("utf-8", "replace"))

    def fetch(self, scope: Scope, paths: Sequence[str], dest: str) -> dict[str, Fetched]:
        """One tar stream. The kit re-reads a file that changed meanwhile once itself, then stops with its reason: no
        second attempt here (D-235)."""
        return self._fetch_once(scope, paths, dest)

    def _fetch_once(self, scope: Scope, paths: Sequence[str], dest: str) -> dict[str, Fetched]:
        proc = self._call(["claude-export", "tar", scope.kind, scope.ident])
        timer = threading.Timer(FETCH_TIMEOUT, proc.kill)
        timer.start()
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(list(paths)).encode())
            proc.stdin.close()
            got = read_tar(proc.stdout, set(paths), dest)
        except ExportError as tar_error:
            # the kit may have stopped on its own reason (a denial ends the stream at a member boundary): that reason first
            if proc.stdout is not None:
                proc.stdout.close()
            err = proc.stderr.read() if proc.stderr else b""
            rc = proc.wait()
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            if rc != 0 and b"denied" in err:
                try:
                    self._rc(rc, err, f"claude-export tar {scope.kind}")
                except ExportError as e:
                    if "changed during the read" in str(e):
                        shutil.rmtree(dest, ignore_errors=True)
                        raise ChangedUnderRead(str(e)) from e
                    raise
            raise tar_error
        except BaseException:
            proc.kill()
            proc.wait()
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            raise
        finally:
            timer.cancel()
        try:
            err = proc.stderr.read() if proc.stderr else b""
            self._rc(proc.wait(), err, f"claude-export tar {scope.kind}")
        except ExportError as e:
            if "changed during the read" in str(e):
                shutil.rmtree(dest, ignore_errors=True)
                raise ChangedUnderRead(str(e)) from e
            raise
        finally:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
        return got

    def purge_plan(self, config_id: str, path: str) -> str:
        return self._run(["claude-purge-dry-run", config_id, path], "claude purge --dry-run").decode("utf-8", "replace")

    def claude_version(self) -> str:
        return self._run(["claude-export", "version"], "claude-export version").decode("utf-8", "replace").strip()

    def host_id(self) -> str:
        """The host's identity: sha256 of its machine id (kit 12), recorded in a bundle so a restore can tell the same host from another."""
        out = self._run(["claude-export", "host-id"], "claude-export host-id").decode("utf-8", "replace").strip()
        if not HOST_ID_RE.match(out):
            raise ExportError("the kit's host id is not a sha256 hex string")
        return out


class ChangedUnderRead(ExportError):
    """The kit's file was changing under both of its reads."""


def parse_listing(text: str) -> Listing:
    """The kit's `claude-export list` answer: JSON lines, {"base"}, then {"p","t","s","m"[,"to"]} each, then {"end": n}."""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    try:
        objs = [json.loads(ln) for ln in lines]
    except ValueError as e:
        raise ExportError(f"the kit's listing is not JSON lines: {e}") from None
    if len(objs) < 2 or "base" not in objs[0] or objs[-1].get("end") != len(objs) - 2:
        raise ExportError("the kit's listing is cut off or malformed (no base line or no matching end line)")
    entries: list[Entry] = []
    for o in objs[1:-1]:
        if o.get("t") not in ("f", "d", "l", "o") or not isinstance(o.get("p"), str) or not isinstance(o.get("s"), int) \
                or not isinstance(o.get("m"), int):
            raise ExportError(f"the kit's listing has a malformed entry: {str(o)[:120]}")
        entries.append(Entry(o["p"], o["t"], o["s"], o["m"], o.get("to")))
    return Listing(str(objs[0]["base"]), entries)


def read_tar(stream: IO[bytes], want: set[str], dest: str) -> dict[str, Fetched]:
    """Read the kit's tar (pax format, each member's sha256 in the header AFCLAUDE.sha256) into dest/<n>, hashing what
    arrived again. The members must be exactly `want`."""
    os.makedirs(dest, mode=0o700, exist_ok=True)
    got: dict[str, Fetched] = {}
    try:
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            for n, ti in enumerate(tar):
                src = tar.extractfile(ti)
                if ti.name not in want or ti.name in got or not ti.isfile() or src is None:
                    raise ExportError(f"the kit sent {ti.name!r}, which was not asked for (or twice, or not a file)")
                claimed = ti.pax_headers.get("AFCLAUDE.sha256", "")
                local = os.path.join(dest, f"{n:07d}")
                h, size = hashlib.sha256(), 0
                with os.fdopen(os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                    for block in iter(lambda: src.read(CHUNK), b""):
                        h.update(block)
                        size += len(block)
                        out.write(block)
                if h.hexdigest() != claimed or size != ti.size:
                    raise ExportError(f"{ti.name}: what arrived differs from what the kit hashed (sha256/size): "
                                      "the transfer is damaged")
                got[ti.name] = Fetched(local, h.hexdigest(), size, int(ti.mtime))
    except tarfile.TarError as e:
        raise ExportError(f"the kit's tar stream is damaged: {e}") from e
    if set(got) != want:
        raise ExportError(f"the kit sent {len(got)} of the {len(want)} files asked for (missing: "
                          f"{sorted(want - set(got))[:3]})")
    return got


# ------------------------------------------------------------------ the install's facts

@dataclass
class SessionRef:
    session_id: str
    kind: str
    cwd: Optional[str]
    source: str                         # driven | registry
    included: bool = True
    why: str = ""
    project_dir: Optional[str] = None   # the transcript's project dir on the host (None: no transcript found)
    last_write: Optional[int] = None    # its mtime there (what Claude Code's cleanup goes by; not part of the digest)


@dataclass
class Facts:
    mode: str
    root: str
    config_dir: str                     # an absolute path (separate), or "default"
    sessions: list[SessionRef]
    project_paths: list[str]            # the registered projects' paths
    live: set[str]                      # session ids of running sessions


def gather_facts(conn: sqlite3.Connection) -> Facts:
    import actions
    import store
    root = actions.get_setting(conn, "working_root")
    if root is None:
        raise ExportError("no working root is set (D-187): there is nothing to export")
    mode = actions.get_setting(conn, "claude_config_mode")
    if mode not in MODES:
        raise ExportError(f"claude_config_mode is {mode!r}, expected one of {', '.join(MODES)}")
    sessions: dict[str, SessionRef] = {}
    live: set[str] = set()
    for r in store.driven_sessions(conn):
        sid = str(r["session_id"])
        if mode == workroot.MODE_SHARED and r.get("config_dir") not in (None, workroot.DEFAULT_DIR):
            continue
        if r["ended_at"] is None and r["tmux"]:
            live.add(sid)
        if r["kind"] == OWNER_KIND:
            sessions[sid] = SessionRef(sid, r["kind"], r.get("cwd"), "driven", False,
                                       "the owner's own stalled session AFClaude resumed: not AFClaude's")
        elif r["kind"] in AFCLAUDE_KINDS:
            sessions[sid] = SessionRef(sid, r["kind"], r.get("cwd"), "driven")
        elif r["kind"] in LEGACY_KINDS:
            sessions[sid] = SessionRef(sid, r["kind"], r.get("cwd"), "driven", False,
                                       f"a row of the legacy kind {r['kind']!r} (before phase 3b): not carried")
        else:
            raise ExportError(f"driven_sessions row {sid} has the kind {r['kind']!r}, which this export does not know "
                              "(AFClaude's: " + ", ".join(AFCLAUDE_KINDS) + f"; the owner's: {OWNER_KIND}): extend export.py")
    projects = store.list_projects(conn)
    for p in store.manager_sessions(conn):
        sid = str(p["session"])
        if sid not in sessions:
            sessions[sid] = SessionRef(sid, "task-manager", p.get("path"), "registry")
        elif sessions[sid].cwd is None:
            sessions[sid].cwd = p.get("path")
    return Facts(mode, root, workroot.afclaude_config_dir(root) if mode == workroot.MODE_SEPARATE else workroot.DEFAULT_DIR,
                 sorted(sessions.values(), key=lambda s: s.session_id),
                 sorted({str(p["path"]) for p in projects if p.get("path")}), live)


def encode_cwd(path: str) -> str:
    """How Claude Code names a project's directory under projects/ (every character but letters and digits becomes `-`)."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def dir_matches(name: str, path: str) -> bool:
    """Is `name` (a dir under projects/) the project dir of `path`? Exactly its encoding, or (a long path) the encoding
    cut at NAME_MAX followed by `-<hash>`."""
    enc = encode_cwd(path)
    return name == enc or (len(enc) > NAME_MAX and name.startswith(enc[:NAME_MAX] + "-"))


def resolve_scopes(kit: Kit, facts: Facts) -> tuple[Scope, Scope, Scope, str]:
    """(config scope, root scope, .claude.json scope, config id) from host.json: the config dir path of a separate
    install must be one of host.json's config_dirs, the working root one of its roots."""
    conf = kit.host_config()
    if facts.config_dir == workroot.DEFAULT_DIR:
        cid = workroot.DEFAULT_DIR
    else:
        by_path = {str(v): str(k) for k, v in (conf.get("config_dirs") or {}).items()}
        if facts.config_dir not in by_path:
            raise ExportError(f"the config dir {facts.config_dir} is not in host.json's config_dirs: re-run the host kit "
                              "install with it")
        cid = by_path[facts.config_dir]
    roots = [str(r) for r in conf.get("roots") or []]
    if facts.root not in roots:
        raise ExportError(f"the working root {facts.root} is not one of host.json's roots {roots}")
    return Scope("config", cid), Scope("root", str(roots.index(facts.root))), Scope("json", cid), cid


# ------------------------------------------------------------------ the selection

@dataclass(frozen=True)
class Item:
    member: str                 # claude/config/<rel> | claude/root/<rel>
    scope: Scope
    path: str                   # relative to the scope's base
    transform: str = ""         # "claude_json": rewritten (subset / account block); "history": filtered to AFClaude's projects


@dataclass
class Selection:
    mode: str
    credentials: bool
    items: list[Item] = field(default_factory=list)
    excluded: list[dict[str, Any]] = field(default_factory=list)     # {path, reason, files}
    foreign: dict[str, list[str]] = field(default_factory=dict)      # project dir -> foreign session ids (never copied)
    sessions: list[SessionRef] = field(default_factory=list)
    project_dirs: list[str] = field(default_factory=list)
    memory_dirs: list[str] = field(default_factory=list)             # project dirs whose memory/ is AFClaude's (copied)
    owner_memory: list[str] = field(default_factory=list)            # project dirs whose memory/ is the owner's (never copied)
    af_paths: list[str] = field(default_factory=list)                # AFClaude's project paths: registered projects + included sessions' cwds (no root)
    json_paths: list[str] = field(default_factory=list)              # af_paths + the cwds of included sessions (not the root)
    trust_paths: list[str] = field(default_factory=list)             # the root, when an included session runs in it: only its TRUST_KEYS
    claimed: set[str] = field(default_factory=set)                   # config-relative files the selection (or a rule) accounts for
    links: dict[str, str] = field(default_factory=dict)              # config-relative link -> the file whose content is carried as it

    def linked(self) -> dict[str, str]:
        """The links that are carried (as a regular file with their target's content): {link: target}."""
        return {i.path: self.links[i.path] for i in self.items if i.scope.kind == "config" and i.path in self.links}

    def digest(self, login_too: bool = False) -> str:
        """The list's digest, what the owner confirms. login_too (a list made without the login): the digest the same list has
        with it, for the comparison that sets the login aside (move.ClaudeOpts.login_aside)."""
        members = [i.member for i in self.items]
        if login_too and any(x["path"] == CREDENTIALS_FILE and x["reason"] == UNTICKED_REASON for x in self.excluded):
            members.append(LOGIN_MEMBER)
        body = {"mode": self.mode, "credentials": self.credentials or login_too, "items": sorted(members),
                "sessions": [(s.session_id, s.included, s.project_dir) for s in self.sessions],
                "project_dirs": self.project_dirs, "foreign": self.foreign, "memory": self.memory_dirs,
                "owner_memory": self.owner_memory, "links": self.linked()}      # a link pointed elsewhere is another list
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]

    def listing_text(self) -> str:
        """What the owner confirms in shared mode (design §11.5)."""
        out = [f"Shared-mode selection, digest {self.digest()}", ""]
        out.append(f"Sessions ({sum(1 for s in self.sessions if s.included)} of AFClaude's own):")
        for s in self.sessions:
            where = s.project_dir or "no transcript found on the host: nothing to copy"
            out.append(f"  {'copy' if s.included else 'SKIP'} {s.session_id} ({s.kind}, from {s.source}) {where}"
                       + ("" if s.included else f" -- {s.why}"))
        out.append(f"Project dirs touched: {', '.join(self.project_dirs) or 'none'}")
        out.append(f"  memory/ copied (AFClaude's projects): {', '.join(self.memory_dirs) or 'none'}")
        for d in self.owner_memory:
            out.append(f"  memory/ NOT copied in {d}: not an AFClaude project (the owner's)")
        for d, sids in sorted(self.foreign.items()):
            out.append(f"  not copied: {len(sids)} other session(s) in {d} (not AFClaude's)")
        extras = sorted(i.member for i in self.items if "/projects/" not in i.member and "/file-history/" not in i.member
                        and not i.member.endswith("/memory") and "/memory/" not in i.member)
        out.append("Settings, hooks, CLAUDE.md and the .claude.json subset:")
        out += [f"  {m}" for m in extras] or ["  none"]
        if self.linked():
            out.append("Links, each copied as a regular file with the content of its target:")
            out += [f"  {a} -> {b}" for a, b in sorted(self.linked().items())]
        out.append(f"Credentials: {f'INCLUDED. {LOGIN_WARNING}' if self.credentials else 'left out'}")
        return "\n".join(out)


def _top_excluded(sel: Selection, rel: str, reason: str) -> None:
    top = rel.split("/")[0] if exclusion(rel) is not None and not fnmatch.fnmatchcase(rel.split("/")[-1], "*.lock") else rel
    for e in sel.excluded:
        if e["path"] == top and e["reason"] == reason:
            e["files"] += 1
            return
    sel.excluded.append({"path": top, "reason": reason, "files": 1})


def _refuse_link(scope_name: str, e: Entry) -> ExportError:
    return ExportError(f"{scope_name}/{e.path} is a {'symlink to ' + str(e.link) if e.kind == 'l' else 'special file'}: it "
                       "can't be carried as a file (remove it, or put its content there), the export stops (D-235)")


LINK_HOPS = 40                # a longer chain of links is a loop


def resolve_link(config: Listing, link: Entry) -> Entry:
    """The regular file under the config dir's projects/ that `link` resolves to, hop by hop and component by component on the
    listing; anything else (outside, dangling, a directory, a loop) stops the export (D-235). Only that file's own path is asked
    of the kit, which follows no link when it opens it, so a swap after this check reads nothing else."""
    at = {e.path: e for e in config.entries}
    base = config.base.rstrip("/") + "/"
    cur = link
    for _hop in range(LINK_HOPS):
        target = cur.link or ""
        if target.startswith("/"):
            if not target.startswith(base):
                break
            parts, rest = [], target[len(base):].split("/")
        else:
            parts, rest = cur.path.split("/")[:-1], target.split("/")
        for n, part in enumerate(rest):
            if part == "..":
                if not parts:
                    return _refuse_target(link)
                parts.pop()
            elif part not in ("", "."):
                parts.append(part)
                if n < len(rest) - 1 and ((d := at.get("/".join(parts))) is None or d.kind != "d"):
                    return _refuse_target(link)      # a link or a file in the way: not followed
        path = "/".join(parts)
        nxt = at.get(path)
        if nxt is None or not path.startswith("projects/") or exclusion(path) is not None or rest[-1] in ("", ".", ".."):
            break
        if nxt.kind == "f":
            return nxt
        if nxt.kind != "l":
            break
        cur = nxt
    return _refuse_target(link)


def _refuse_target(link: Entry) -> Entry:
    raise ExportError(f"config/{link.path} is a symlink to {link.link}: a link is carried (as a copy of the file) only when it ends "
                      "at a regular file inside the config dir's projects/ folder (remove it, or put the content there), the export "
                      "stops (D-235)")


def select_separate(config: Listing, root: Listing, credentials: bool, config_id: str, root_id: str,
                    local: Sequence[str] = ()) -> Selection:
    """The whole config dir minus EXCLUDES (and, unticked, the credentials), plus the root's CLAUDE.md. `.claude.json` is read
    through its own scope (it is the one file that gets rewritten)."""
    sel = Selection(workroot.MODE_SEPARATE, credentials)
    cscope, rscope = Scope("config", config_id), Scope("root", root_id)
    for e in sorted(config.entries, key=lambda x: x.path):
        if e.kind == "d" or e.path == CLAUDE_JSON:
            continue
        why = exclusion(e.path)
        if why is None and e.path == CREDENTIALS_FILE and not credentials:
            why = UNTICKED_REASON
        if why is not None:
            _top_excluded(sel, e.path, why)
            sel.claimed.add(e.path)
            continue
        if e.kind == "l":
            sel.links[e.path] = resolve_link(config, e).path
        elif e.kind != "f":
            raise _refuse_link("config", e)
        sel.items.append(Item(f"claude/config/{e.path}", cscope, e.path))
        sel.claimed.add(e.path)
    sel.items.append(Item(f"claude/config/{CLAUDE_JSON}", Scope("json", config_id), CLAUDE_JSON, "claude_json"))
    for e in root.entries:
        if e.path == "CLAUDE.md":
            if e.kind != "f":
                raise _refuse_link("root", e)
            sel.items.append(Item("claude/root/CLAUDE.md", rscope, e.path))
    sel.items += project_local_items(root, local, rscope, sel)
    return sel


def project_local_prefixes(facts: Facts) -> list[str]:
    """Phase 5e G2: the root-relative paths of the gitignored files AFClaude reads in each registered project's directory
    (project_docs.PROJECT_LOCAL_FILES / _DIRS: BACKLOG.md, backlog/), listed beside the root's own files so the export
    carries them. A project outside the working root can't be read through the root scope: the export stops (D-235)."""
    import project_docs
    names = (*project_docs.PROJECT_LOCAL_FILES, *project_docs.PROJECT_LOCAL_DIRS)
    out: list[str] = []
    for path in facts.project_paths:
        if path == facts.root or not path.startswith(facts.root.rstrip("/") + "/"):
            raise ExportError(f"the project directory {path} is not inside the working root {facts.root}: its local "
                              f"files ({', '.join(names)}) can't be read through the root scope")
        rel = path[len(facts.root.rstrip("/")) + 1:]
        out += [f"{rel}/{n}" for n in names]
    return out


LOCAL_FILE_SUFFIX = ".md"
LOCAL_REASON = ("not a markdown note: a project's backlog carries *.md only (a conftest.py there would be run by the host's pytest, "
                "D-401), and no CLAUDE.md or AGENTS.md (a session on the host would follow it)")


def local_file_ok(path: str) -> bool:
    """A file of a project's backlog that travels: a `*.md` that is no instruction file (the kit's project_local_file_ok)."""
    import project_docs
    return path.endswith(LOCAL_FILE_SUFFIX) and path.split("/")[-1].casefold() not in project_docs.INSTRUCTION_FILES


def project_local_items(root: Listing, prefixes: Sequence[str], rscope: Scope, sel: Selection) -> list[Item]:
    """The Items of the root listing that lie at or below a project_local_prefixes path (local_file_ok, D-401: the kit lists
    no other; one that comes anyway is named in `excluded`; a link or special file there stops the export, as everywhere else)."""
    out: list[Item] = []
    for e in sorted(root.entries, key=lambda x: x.path):
        if not any(e.path == q or e.path.startswith(q + "/") for q in prefixes) or e.kind == "d":
            continue
        if e.kind != "f":
            raise _refuse_link("root", e)
        if not local_file_ok(e.path):
            _top_excluded(sel, e.path, LOCAL_REASON)
            continue
        out.append(Item(f"claude/root/{e.path}", rscope, e.path))
    return out


_PROJECT_FILE = re.compile(r"^projects/([^/]+)/(.+)$")


def session_of(rel: str) -> Optional[str]:
    """The session a config-relative file belongs to (its transcript, side files, file history, to-dos), or None."""
    m = _PROJECT_FILE.match(rel)
    parts = rel.split("/")
    if m:
        head = m.group(2).split("/")[0]
        head = head[:-6] if head.endswith(".jsonl") else head
        return head if SESSION_ID.match(head) else None
    if len(parts) >= 3 and parts[0] in ("file-history", "tasks", "session-env") and SESSION_ID.match(parts[1]):
        return parts[1]
    if parts[0] == "todos" and len(parts) == 2 and SESSION_ID.match(parts[1][:36]):
        return parts[1][:36]
    return None


def ours_paths(facts: Facts, sessions: Sequence[SessionRef]) -> list[str]:
    """AFClaude's project paths: the registered projects and the cwds of the included sessions. NOT the working root
    itself (its own project data, memory/ included, is the owner's: AFClaude sessions that run in it share the dir with
    the owner's), and not the cwd of a skipped session."""
    paths = {*facts.project_paths, *(s.cwd for s in sessions if s.included and s.cwd)}
    return sorted(p for p in paths if p != facts.root)


def _link_carried(rel: str, chosen: set[str], dirs: set[str], paths: set[str]) -> bool:
    """Shared mode: is this link or special file of the config dir where a carried file would be (a chosen session's, or in a
    project dir of AFClaude's)? A link that is such a dir itself counts too: what lies behind it is not listed."""
    parts, sid = rel.split("/"), session_of(rel)
    if sid is not None:
        return sid in chosen
    if len(parts) < 2:
        return False
    if parts[0] in ("file-history", "tasks"):
        return parts[1] in chosen
    return parts[0] == "projects" and (parts[1] in dirs or any(dir_matches(parts[1], p) for p in paths))


def select_shared(config: Listing, root: Listing, facts: Facts, credentials: bool, config_id: str,
                  root_id: str, claude_json: dict[str, Any], local: Sequence[str] = ()) -> Selection:
    """Per AFClaude session and project dir out of the shared default dir (design §11.2/§11.5)."""
    sel = Selection(workroot.MODE_SHARED, credentials, sessions=[SessionRef(**s.__dict__) for s in facts.sessions])
    cscope, rscope = Scope("config", config_id), Scope("root", root_id)
    files = {e.path: e for e in config.entries if e.kind == "f"}
    links = [e for e in config.entries if e.kind in ("l", "o") and exclusion(e.path) is None]
    names = [*files, *(e.path for e in links)]       # a transcript that is a link still names its session and project dir
    present = sorted({rel.split("/")[1] for rel in names if rel.startswith("projects/") and rel.count("/") >= 2})
    by_sid: dict[str, str] = {}                      # session id -> its project dir
    for rel in names:
        m = _PROJECT_FILE.match(rel)
        if m and rel.endswith(".jsonl") and m.group(2) == m.group(2).split("/")[0] \
                and SESSION_ID.match(m.group(2)[:-6]):
            by_sid[m.group(2)[:-6]] = m.group(1)
    sel.af_paths = ours_paths(facts, sel.sessions)
    cwds = {s.cwd for s in sel.sessions if s.included and s.cwd}
    sel.json_paths = sorted({*sel.af_paths, *cwds} - {facts.root})
    sel.trust_paths = [facts.root] if facts.root in cwds else []
    memory_dirs = sorted({d for p in sel.af_paths for d in present if dir_matches(d, p)})
    dirs = set(memory_dirs)
    for s in sel.sessions:
        s.project_dir = by_sid.get(s.session_id)
        if s.included and s.project_dir:
            dirs.add(s.project_dir)
    sel.project_dirs, sel.memory_dirs = sorted(dirs), memory_dirs
    chosen = {s.session_id for s in sel.sessions if s.included}
    for e in links:                # only a link that stands for something carried: the owner's other sessions are none of AFClaude's
        if not _link_carried(e.path, chosen, dirs, {*sel.af_paths, *cwds}):
            continue
        if e.kind != "l":
            raise _refuse_link("config", e)
        t = resolve_link(config, e)
        sel.links[e.path] = t.path
        files[e.path] = Entry(e.path, "f", t.size, t.mtime)
    for s in sel.sessions:
        at = files.get(f"projects/{s.project_dir}/{s.session_id}.jsonl")
        s.last_write = at.mtime if at else None
    for rel in sorted(files):
        m = _PROJECT_FILE.match(rel)
        sid = session_of(rel)
        in_dir = m is not None and m.group(1) in dirs
        own = sid in chosen and (rel.startswith(("file-history/", "tasks/")) or in_dir)
        if own:
            why = exclusion(rel)
            if why is None:
                sel.items.append(Item(f"claude/config/{rel}", cscope, rel))
            else:
                _top_excluded(sel, rel, why)
            sel.claimed.add(rel)
        elif in_dir and m is not None and m.group(2).startswith(MEMORY_DIR):
            if m.group(1) in memory_dirs:
                why = exclusion(rel)
                if why is None:
                    sel.items.append(Item(f"claude/config/{rel}", cscope, rel))
                else:
                    _top_excluded(sel, rel, why)
            elif m.group(1) not in sel.owner_memory:         # a dir AFClaude's sessions use but that is not an AFClaude project
                sel.owner_memory.append(m.group(1))
            sel.claimed.add(rel)
        elif in_dir and m is not None and sid is not None:       # another session of the shared dir (FOREIGN_REASON)
            sel.foreign.setdefault(m.group(1), [])
            if sid not in sel.foreign[m.group(1)]:
                sel.foreign[m.group(1)].append(sid)
            sel.claimed.add(rel)
    for rel in (*SHARED_CONFIG_FILES, CREDENTIALS_FILE):
        if rel in files and (rel != CREDENTIALS_FILE or credentials):
            sel.items.append(Item(f"claude/config/{rel}", cscope, rel))
            sel.claimed.add(rel)
        elif rel in files:
            sel.excluded.append({"path": rel, "reason": UNTICKED_REASON, "files": 1})
            sel.claimed.add(rel)
    if HISTORY in files:      # the prompt history: only the lines typed in AFClaude's projects (the owner's others stay out)
        sel.items.append(Item(f"claude/config/{HISTORY}", cscope, HISTORY, "history"))
        sel.claimed.add(HISTORY)
    for rel in sorted(files):
        if rel.startswith(("hooks/",)) and exclusion(rel) is None:
            sel.items.append(Item(f"claude/config/{rel}", cscope, rel))
            sel.claimed.add(rel)
    sel.items.append(Item(f"claude/config/{CLAUDE_JSON}", Scope("json", config_id), CLAUDE_JSON, "claude_json"))
    rfiles = {e.path: e for e in root.entries if e.kind == "f"}
    for rel in sorted(rfiles):
        if rel in SHARED_ROOT_FILES or rel.startswith(".claude/hooks/"):
            sel.items.append(Item(f"claude/root/{rel}", rscope, rel))
    sel.items += project_local_items(root, local, rscope, sel)
    return sel


# ------------------------------------------------------------------ .claude.json

def transform_claude_json(data: dict[str, Any], mode: str, credentials: bool, afclaude_paths: Sequence[str],
                          trust_only: Sequence[str] = ()) -> dict[str, Any]:
    """The exported .claude.json. Separate mode: the whole file, minus the account block when credentials are unticked.
    Shared mode: only mcpServers.afclaude, the project entries whose key is exactly one of AFClaude's paths (the registered
    projects, the included sessions' cwds), the working root's trust flags only (`trust_only`), the onboarding flags and, with credentials, the account block."""
    if mode == workroot.MODE_SEPARATE:
        return {k: v for k, v in data.items() if k not in NEVER_EXPORTED and (credentials or k not in ACCOUNT_KEYS)}
    out: dict[str, Any] = {k: data[k] for k in KEEP_ONBOARDING if k in data}
    servers = data.get("mcpServers")
    if isinstance(servers, dict) and "afclaude" in servers:
        out["mcpServers"] = {"afclaude": servers["afclaude"]}
    projects = data.get("projects")
    if isinstance(projects, dict):
        keep = {p: v for p, v in projects.items() if p in set(afclaude_paths)}      # exact keys: a prefix would take the owner's projects
        for p in trust_only:        # the working root: its trust flags only, the rest of its entry (tools, MCP, last session) is the owner's
            entry = projects.get(p)
            if isinstance(entry, dict) and any(k in entry for k in TRUST_KEYS):
                keep[p] = {k: entry[k] for k in TRUST_KEYS if k in entry}
        if keep:
            out["projects"] = keep
    if credentials:
        out.update({k: data[k] for k in ACCOUNT_KEYS if k in data and k not in NEVER_EXPORTED})
    return out


def filter_history(data: bytes, paths: Sequence[str]) -> bytes:
    """history.jsonl in shared mode: only the lines typed in one of AFClaude's projects (`project` is exactly one of the
    paths). A line that is not a JSON object stops the export: it can't be attributed (D-235)."""
    keep = set(paths)
    out: list[bytes] = []
    for n, line in enumerate(data.split(b"\n"), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line.decode())
        except ValueError:
            raise ExportError(f"{HISTORY} line {n} is not JSON: it can't be attributed to a project") from None
        if not isinstance(obj, dict):
            raise ExportError(f"{HISTORY} line {n} is not a JSON object")
        if obj.get("project") in keep:
            out.append(line)
    return b"".join(x + b"\n" for x in out)


def check_claude_json(data: bytes, credentials: bool) -> None:
    """verify: an export made without credentials holds no account block."""
    try:
        d = json.loads(data.decode())
    except ValueError as e:
        raise ExportError(f"claude/config/{CLAUDE_JSON} is not JSON: {e}") from None
    if not isinstance(d, dict):
        raise ExportError(f"claude/config/{CLAUDE_JSON} is not an object")
    if not credentials and any(k in d for k in ACCOUNT_KEYS):
        raise ExportError(f"the manifest says no credentials, but claude/config/{CLAUDE_JSON} carries the account block "
                          f"({', '.join(k for k in ACCOUNT_KEYS if k in d)})")


# ------------------------------------------------------------------ the purge cross-check

@dataclass(frozen=True)
class PurgeItem:
    kind: str
    target: str


def parse_purge(text: str) -> list[PurgeItem]:
    """`claude purge --dry-run`'s plan: lines `  <kind>: <target>`, ending with `Dry run: N item(s) would be deleted.`
    (or `No Claude Code project data found ...`). A kind this code does not know, or a count that is not the number of
    items, is an error: Claude Code changed its output, the export is extended (D-165's addendum), not guessed."""
    items: list[PurgeItem] = []
    count: Optional[int] = None
    for line in text.splitlines():
        m = PURGE_ITEM.match(line)
        if m:
            items.append(PurgeItem(m.group(1), m.group(2).strip()))
            continue
        c = PURGE_COUNT.match(line)
        if c:
            count = int(c.group(1))
        elif PURGE_NONE.match(line):
            count = 0
    if count is None or count != len(items):
        raise ExportError(f"`claude purge --dry-run` answered something this code does not read (count {count}, "
                          f"{len(items)} items): {text[:200]!r}")
    for it in items:
        if it.kind not in ("dir", "file", "config", "filter"):
            raise ExportError(f"`claude purge --dry-run` lists an item of a kind this code does not know ({it.kind}: "
                              f"{it.target[:120]}): extend export.py")
    return items


def cross_check(sel: Selection, config: Listing, items: Sequence[PurgeItem], bases: Sequence[str],
                expect_dir: Optional[str] = None) -> list[str]:
    """What the purge plan lists that the export neither carries nor deliberately leaves out. -> the problems, each
    naming the item. `bases`: the host paths the config dir may be spelled as. `expect_dir`: the project dir the plan
    must list (a plan that names none was asked about a path in another form than Claude Code recorded: that would pass
    the check trivially, so it is a problem)."""
    problems: list[str] = []
    selected = {i.path for i in sel.items if i.scope.kind == "config"}
    chosen = {s.session_id for s in sel.sessions if s.included}
    listed_dirs: set[str] = set()
    for it in items:
        if it.kind == "config":
            continue            # the project's entry in .claude.json: the file is exported (rewritten as the mode says)
        rel = None
        for b in bases:
            if it.target == b or it.target.startswith(b.rstrip("/") + "/"):
                rel = it.target[len(b):].lstrip("/")
                break
        if rel is None:
            problems.append(f"{it.target}: outside the config dir (purge would delete it, the export does not carry it)")
            continue
        if it.kind == "filter":     # history.jsonl: the project's prompt lines (carried whole, or filtered, as the mode says)
            if rel not in selected and exclusion(rel) is None:
                problems.append(f"{rel}: `claude purge --dry-run` filters it, the export neither carries nor excludes it")
            continue
        listed_dirs.add(rel)
        under = [e for e in config.entries if e.kind != "d" and (e.path == rel or e.path.startswith(rel + "/"))] if rel else []
        for e in under:
            if e.path in selected or e.path in sel.claimed or exclusion(e.path) is not None:
                continue
            sid = session_of(e.path)
            if sel.mode == workroot.MODE_SHARED and sid is not None and sid not in chosen:
                continue            # another user's session of the shared dir: deliberately not exported (FOREIGN_REASON)
            problems.append(f"{e.path}: listed by `claude purge --dry-run` but neither in the export nor on the exclude list")
    if expect_dir is not None and f"projects/{expect_dir}" not in listed_dirs:
        problems.append(f"projects/{expect_dir}: `claude purge --dry-run` did not list it (the path was not in the form Claude "
                        "Code recorded for it), the cross-check can't vouch for the dir")
    return problems


def purge_paths(sel: Selection, facts: Facts, config: Listing, claude_json: dict[str, Any]) -> list[tuple[str, str]]:
    """[(project path, its dir)] to ask `claude purge --dry-run` about: one per project dir the selection touches (separate
    mode: every project dir of the config dir). A dir whose path can't be found stops the export (the check can't run)."""
    known = [facts.root, *facts.project_paths, *(s.cwd for s in sel.sessions if s.cwd), *(claude_json.get("projects") or {})]
    if sel.mode == workroot.MODE_SEPARATE:
        dirs = sorted({e.path.split("/")[1] for e in config.entries if e.path.startswith("projects/") and e.path != "projects"})
    else:
        dirs = list(sel.project_dirs)
    out: list[tuple[str, str]] = []
    for d in dirs:
        path = next((p for p in known if dir_matches(d, p)), None)
        if path is None:
            raise ExportError(f"projects/{d}: no project path is known for this dir (not a driven session's cwd, a "
                              "registered project, the working root or a .claude.json project): the purge cross-check "
                              "can't run for it, the export stops")
        out.append((path, d))
    return out


# ------------------------------------------------------------------ the staged part

@dataclass
class ClaudePart:
    section: dict[str, Any]
    files: dict[str, dict[str, Any]]        # member -> {sha256, size, mtime}
    paths: dict[str, str]                   # member -> the staged file
    selection_digest: str = ""              # Selection.digest() of what was carried (a move records it in its audit row)
    removed_by_cleanup: list[str] = field(default_factory=list)   # confirmed sessions Claude Code's cleanup removed since


def check_section(c: Any, files: dict[str, Any]) -> None:
    """The manifest's `claude` section against the manifest's own files (verify, every restore). Raises ExportError."""
    if not isinstance(c, dict) or set(c) - {"host_id"} != set(_keys()):
        raise ExportError(f"must have exactly the keys {', '.join(_keys())} (and optionally host_id)")
    if "host_id" in c and not (isinstance(c["host_id"], str) and HOST_ID_RE.match(c["host_id"])):
        raise ExportError("host_id must be a sha256 hex string")
    if c["mode"] not in MODES or not isinstance(c["credentials"], bool):
        raise ExportError("mode must be separate|shared and credentials a boolean")
    for k in ("old_config_dir", "old_root", "claude_version"):
        if not isinstance(c[k], str) or not c[k]:
            raise ExportError(f"{k} must be a non-empty string")
    for k in ("excluded", "files", "repos"):
        if not isinstance(c[k], list) or not all(isinstance(x, dict) for x in c[k]):
            raise ExportError(f"{k} must be a list of objects")
    if not isinstance(c["selection"], dict) or not isinstance(c["live_transcripts"], dict):
        raise ExportError("selection and live_transcripts must be objects")
    members = {n for n in files if n.startswith("claude/")}
    if not all(isinstance(f.get("member"), str) for f in c["files"]):
        raise ExportError("every files entry must name its member")
    listed = {f["member"] for f in c["files"]}
    if listed != members or len(listed) != len(c["files"]):
        raise ExportError("files must list every claude/ member of the bundle exactly once")
    for f in c["files"]:
        have = files[f["member"]]
        if (f.get("sha256"), f.get("size"), f.get("mtime")) != (have["sha256"], have["size"], have["mtime"]):
            raise ExportError(f"files[{f['member']}] does not match the manifest's files entry (sha256/size/mtime)")
    if not c["credentials"] and "claude/config/" + CREDENTIALS_FILE in members:
        raise ExportError("no credentials in the manifest, but the credentials file is a member")
    if "claude/config/" + CLAUDE_JSON not in members:
        raise ExportError(f"{CLAUDE_JSON} is not a member")


def _keys() -> tuple[str, ...]:
    import backup
    return tuple(backup.CLAUDE_KEYS)


def repos_of(conn_paths: Sequence[tuple[str, str]], claude_json: dict[str, Any]) -> list[dict[str, Any]]:
    """[{project, path, remote}]: the registered projects with the GitHub remote Claude Code recorded for the path
    (.claude.json githubRepoPaths); None when it knows none (the guide says to push it or carry it as a git bundle)."""
    remotes: dict[str, str] = {}
    for repo, paths in (claude_json.get("githubRepoPaths") or {}).items():
        for p in paths if isinstance(paths, list) else []:
            remotes[str(p)] = str(repo)
    return [{"project": n, "path": p, "remote": remotes.get(p)} for n, p in conn_paths]


@dataclass
class Chosen:
    """What the kit shows and what is selected from it: the first half of build_part, also the pre-fence look of a move."""
    facts: Facts
    cscope: Scope
    rscope: Scope
    cid: str
    config: Listing
    claude_json: dict[str, Any]
    jfetch: dict[str, Fetched]
    sel: Selection
    stage: str


def choose(kit: Kit, conn: sqlite3.Connection, work: str, credentials: bool) -> Chosen:
    """The facts, the kit's listings and the selection (separate: the whole config dir; shared: the AFClaude sessions and
    project dirs). Reads only (listings and the small .claude.json, staged in `work`); raises ExportError."""
    facts = gather_facts(conn)
    kit.check()
    cscope, rscope, jscope, cid = resolve_scopes(kit, facts)
    config = kit.listing(cscope)
    local = project_local_prefixes(facts)
    root = kit.listing(rscope, (*SHARED_ROOT_PREFIXES, *local))
    jlist = kit.listing(jscope, (CLAUDE_JSON,))
    if not any(e.path == CLAUDE_JSON and e.kind == "f" for e in jlist.entries):
        raise ExportError(f"no {CLAUDE_JSON} for the config dir {facts.config_dir}: nothing to continue from")
    stage = os.path.join(work, "stage")
    jfetch = kit.fetch(jscope, [CLAUDE_JSON], os.path.join(stage, "json"))
    try:
        with open(jfetch[CLAUDE_JSON].local, "rb") as fh:
            claude_json = json.loads(fh.read().decode())
        if not isinstance(claude_json, dict):
            raise ValueError("not an object")
    except ValueError as e:
        raise ExportError(f"{CLAUDE_JSON} on the host is not a JSON object: {e}") from None
    if facts.mode == workroot.MODE_SEPARATE:
        sel = select_separate(config, root, credentials, cscope.ident, rscope.ident, local)
    else:
        sel = select_shared(config, root, facts, credentials, cscope.ident, rscope.ident, claude_json, local)
    return Chosen(facts, cscope, rscope, cid, config, claude_json, jfetch, sel, stage)


def config_bytes(config: Listing, sel: Selection) -> int:
    """What the config dir's selected files take in the bundle (a link takes its target's size)."""
    sizes, linked = {e.path: e.size for e in config.files()}, sel.linked()
    return sum(sizes.get(linked.get(i.path, i.path), 0) for i in sel.items if i.scope.kind == "config")


def selection_summary(sel: Selection) -> dict[str, Any]:
    """What the owner confirmed, in a form that can be compared later (the move's superset rule, 5e E2): per session its
    id, kind, whether it is carried, its project dir and its transcript's last write (not in the digest: only for telling a
    transcript Claude Code's cleanup removed since), the project and memory dirs, the files that belong to no
    session (settings, hooks, CLAUDE.md, the .claude.json subset, the history, the root's files) and the carried links with
    the file each resolves to."""
    extras = sorted(i.member for i in sel.items if "/projects/" not in i.member and "/file-history/" not in i.member
                    and "/tasks/" not in i.member)
    return {"digest": sel.digest(), "mode": sel.mode, "credentials": sel.credentials,
            "sessions": [{"session_id": s.session_id, "kind": s.kind, "included": s.included, "project_dir": s.project_dir,
                          "last_write": s.last_write}
                         for s in sorted(sel.sessions, key=lambda s: s.session_id)],
            "project_dirs": sorted(sel.project_dirs), "memory_dirs": sorted(sel.memory_dirs), "extras": extras,
            "foreign": {d: sorted(v) for d, v in sorted(sel.foreign.items())}, "links": dict(sorted(sel.linked().items()))}


SUMMARY_LISTS = ("sessions", "project_dirs", "memory_dirs", "extras")


def check_summary(s: Any) -> dict[str, Any]:
    """A confirmed selection summary read from a file: the shape selection_summary writes (a 16-hex digest, the mode, the
    credentials choice, the lists, the foreign map and the links), checked BEFORE the fence so that nothing odd reaches the audit row
    of a finished move. -> the summary; ExportError otherwise."""
    if not isinstance(s, dict):
        raise ExportError("the confirmed selection is not a selection summary (a JSON object)")
    if not isinstance(s.get("digest"), str) or not re.fullmatch(r"[0-9a-f]{16}", s["digest"]):
        raise ExportError("the confirmed selection's digest must be 16 hex digits")
    if s.get("mode") not in MODES or not isinstance(s.get("credentials"), bool):
        raise ExportError("the confirmed selection's mode must be separate|shared and credentials a boolean")
    for k in SUMMARY_LISTS:
        if not isinstance(s.get(k), list):
            raise ExportError(f"the confirmed selection's {k} must be a list")
    if not all(isinstance(x, dict) and isinstance(x.get("session_id"), str) and isinstance(x.get("kind"), str)
               and isinstance(x.get("included"), bool) for x in s["sessions"]):
        raise ExportError("the confirmed selection's sessions must be {session_id, kind, included, project_dir}")
    if not all(x.get("last_write") is None or type(x["last_write"]) is int for x in s["sessions"]):
        raise ExportError("the confirmed selection's last_write must be a whole number of seconds")
    if not all(isinstance(x, str) for k in SUMMARY_LISTS[1:] for x in s[k]):
        raise ExportError("the confirmed selection's project_dirs, memory_dirs and extras must be lists of text")
    f = s.get("foreign")
    if not isinstance(f, dict) or not all(isinstance(v, list) and all(isinstance(i, str) for i in v) for v in f.values()):
        raise ExportError("the confirmed selection's foreign must map project dirs to session ids")
    links = s.get("links")
    if not isinstance(links, dict) or not all(isinstance(v, str) for v in links.values()):
        raise ExportError("the confirmed selection's links must map each link to its file (a list confirmed without them is "
                          "confirmed again)")
    return s


def without_login(summary: dict[str, Any]) -> dict[str, Any]:
    """A selection summary with the login set aside (the credentials choice and the login file): for a rehearsal, which never
    carries a login, against a list confirmed with one."""
    return {**summary, "credentials": False, "extras": [m for m in summary["extras"] if m != LOGIN_MEMBER]}


def _carried_target(target: str, summary: dict[str, Any]) -> bool:
    """Shared mode: is this link's target a file the selection `summary` carries under its own name (a carried session's, or an
    AFClaude memory dir's)?"""
    parts = target.split("/")
    if len(parts) < 3 or parts[0] != "projects" or parts[1] not in summary["project_dirs"]:
        return False
    if parts[2] == "memory" and len(parts) > 3:
        return parts[1] in summary["memory_dirs"]
    return session_of(target) in {s["session_id"] for s in summary["sessions"] if s["included"]}


# ------------------------------------------------------------------ a confirmed transcript that Claude Code removed itself

@dataclass
class Cleanup:
    """What tells whether a confirmed transcript that is gone was removed by Claude Code's own cleanup (5e §3.2)."""
    days: Optional[int]                             # the source config dir's cleanup period; None: unreadable (`why`)
    why: str
    known: dict[str, Optional[float]]               # session id -> the newest write the DB knows (None: its time is unreadable)
    now: float
    swept: Optional[float]                          # when the last cleanup ran (LAST_CLEANUP's mtime); None: no sign of one
    survivor: Optional[str]                         # a transcript that cleanup should have removed with this period and didn't
    left: dict[str, str]                            # session id -> a file under projects/ that still names it (no transcript is there)
    managers: set[str]                              # the task-managers' sessions: the new install has to continue them


def cleanup_days(kit: Kit, cscope: Scope, config: Listing, dest: str) -> tuple[Optional[int], str]:
    """cleanupPeriodDays of the config dir's settings.json (Claude Code's default when the file or the key is absent).
    -> (days, "") or (None, why it can't be told)."""
    at = next((e for e in config.entries if e.path == SETTINGS_FILE), None)
    if at is None:
        return CLAUDE_CLEANUP_DEFAULT_DAYS, ""
    if at.kind != "f":
        return None, f"{SETTINGS_FILE} is not a regular file"
    got = kit.fetch(cscope, [SETTINGS_FILE], dest)[SETTINGS_FILE]
    try:
        with open(got.local, "rb") as fh:
            settings = json.loads(fh.read().decode())
        if not isinstance(settings, dict):
            raise ValueError("not an object")
    except ValueError as e:
        return None, f"{SETTINGS_FILE} can't be read ({e})"
    days = settings.get("cleanupPeriodDays", CLAUDE_CLEANUP_DEFAULT_DAYS)
    if type(days) is not int or days < 1:
        return None, f"cleanupPeriodDays in {SETTINGS_FILE} is not a whole number of at least 1"
    return days, ""


def known_writes(conn: sqlite3.Connection, session_ids: Iterable[str]) -> dict[str, Optional[float]]:
    """The newest write of each session's transcript the DB knows of (epoch seconds), from the transcript scanner's row:
    updated_at (when it last saw the file grow, so never before the write) or the latest entry's timestamp. No row, no
    key; a time that can't be read gives None."""
    import store
    out: dict[str, Optional[float]] = {}
    for sid in session_ids:
        row = store.get_session(conn, sid)
        if row is None:
            continue
        try:
            times = [t.timestamp() for t in (store.parse_iso(row["updated_at"]), store.parse_iso(row["last_activity"])) if t]
        except (ValueError, TypeError):
            out[sid] = None
            continue
        if times:
            out[sid] = max(times)
    return out


def cleanup_traces(config: Listing, days: Optional[int], gone: Iterable[str]) -> tuple[Optional[float], Optional[str], dict[str, str]]:
    """What the listing says about Claude Code's cleanup: -> (when the last one ran, a transcript it should have removed and
    did not, {id of `gone`: a file under projects/ that still names it}). An empty transcript is no survivor (Claude Code
    leaves those); a day's slack, as the cleanup takes its own time before it leaves its mark."""
    swept = next((float(e.mtime) for e in config.entries if e.path == LAST_CLEANUP and e.kind == "f"), None)
    survivor: Optional[str] = None
    left: dict[str, str] = {}
    want = set(gone)
    for e in config.entries:
        if not e.path.startswith("projects/"):
            continue
        for sid in want.intersection(ANY_SESSION_ID.findall(e.path)):
            left.setdefault(sid, e.path)
        m = _PROJECT_FILE.match(e.path)
        if (m and e.kind == "f" and e.size and e.path.endswith(".jsonl") and SESSION_ID.match(m.group(2)[:-6]) and survivor is None
                and swept is not None and days is not None and e.mtime < swept - (days + 1) * DAY_SECONDS):
            survivor = e.path
    return swept, survivor, left


def cleanup_evidence(kit: Kit, conn: sqlite3.Connection, ch: Chosen) -> Cleanup:
    """The Cleanup of this look at the host (`ch`, while its staging directory still exists)."""
    import store
    days, why = cleanup_days(kit, ch.cscope, ch.config, os.path.join(ch.stage, "cleanup"))
    swept, survivor, left = cleanup_traces(ch.config, days, [s.session_id for s in ch.sel.sessions if s.project_dir is None])
    return Cleanup(days, why, known_writes(conn, [s.session_id for s in ch.sel.sessions]), time.time(), swept, survivor, left,
                   {str(t["session"]) for t in store.manager_sessions(conn)})


def removed_by_cleanup(confirmed: dict[str, Any], current: dict[str, Any],
                       cleanup: Optional[Cleanup]) -> tuple[list[str], dict[str, str]]:
    """The confirmed sessions whose transcript is gone and that Claude Code's last cleanup explains: one ran, it did remove
    what is that old, and the last write (the later of the confirmed summary's and the DB's) was at least the cleanup period
    before it. Only a session still listed, carried and of the same kind, with nothing of it left under projects/, and no
    task-manager's (the new install could not continue it). A transcript deleted by hand is told apart only until the next
    cleanup that would have removed it. -> (their ids, {id of a gone one that is not accepted: why})."""
    removed: list[str] = []
    why: dict[str, str] = {}
    if cleanup is None:
        return removed, why
    try:
        new = {s["session_id"]: s for s in current["sessions"]}
        for c in confirmed["sessions"]:
            sid = c["session_id"]
            n = new.get(sid)
            if not (c["included"] and c["project_dir"] is not None and n is not None and n["included"]
                    and n["kind"] == c["kind"] and n["project_dir"] is None):
                continue
            times = [t for t in (c.get("last_write"), cleanup.known.get(sid)) if t is not None]
            if cleanup.days is None:
                why[sid] = cleanup.why
            elif cleanup.swept is None:
                why[sid] = f"no sign that Claude Code's cleanup ran: the Claude folder has no {LAST_CLEANUP}"
            elif cleanup.survivor is not None:
                why[sid] = (f"Claude Code's last cleanup did not remove what is older than {cleanup.days} days: "
                            f"{cleanup.survivor} is still there")
            elif sid in cleanup.left:
                why[sid] = f"not all of it is gone: {cleanup.left[sid]} is still there"
            elif sid in cleanup.managers:
                why[sid] = "it is a project's task-manager, which the new install could not continue"
            elif sid in cleanup.known and cleanup.known[sid] is None:
                why[sid] = "the DB's time of its last write can't be read"
            elif not times:
                why[sid] = "no time of its last write is known"
            elif (age := min(cleanup.now, cleanup.swept) - max(times)) < cleanup.days * DAY_SECONDS:
                why[sid] = (f"last written {age / DAY_SECONDS:.1f} days before Claude Code's last cleanup, which removes only "
                            f"after {cleanup.days}")
            else:
                removed.append(sid)
    except (KeyError, TypeError, AttributeError) as e:
        raise ExportError(f"the confirmed selection is not a selection summary ({type(e).__name__}: {e})") from e
    return sorted(removed), why


def cleanup_note(removed: Sequence[str]) -> str:
    return f"{CLEANUP_NOTE}: {len(removed)} ({', '.join(removed)})"


def compare_selection(confirmed: dict[str, Any], current: dict[str, Any], cleanup: Optional[Cleanup] = None) -> list[str]:
    """The move's superset rule (docs/phase5e_plan.md §3.2): the current selection may differ from the one the owner
    confirmed only by AFClaude sessions of a confirmed kind, in a confirmed project dir, started since. -> the problems
    (empty: accepted). No new project dir, nothing the owner confirmed missing or changed in kind, no other file, no
    session that is not AFClaude's in those dirs that the owner did not see (it is never carried, but it is news), the
    same credentials choice. A confirmed link is still there and resolves to the same file; a new link only to a file that
    is carried anyway (a link's content is what its target holds: any other target was never confirmed). Excused, with
    `cleanup`: a session removed_by_cleanup names, the confirmed links in its folders, and a project dir (not a memory
    dir) that held only such sessions."""
    try:
        problems: list[str] = []
        if (confirmed["mode"], confirmed["credentials"]) != (current["mode"], current["credentials"]):
            problems.append(f"the mode or the credentials choice changed (confirmed {confirmed['mode']}/"
                            f"{'with' if confirmed['credentials'] else 'without'} credentials)")
        old = {s["session_id"]: s for s in confirmed["sessions"]}
        new = {s["session_id"]: s for s in current["sessions"]}
        kinds = {s["kind"] for s in confirmed["sessions"] if s["included"]}
        removed, why = removed_by_cleanup(confirmed, current, cleanup)
        for sid, c in old.items():
            n = new.get(sid)
            if sid in removed:
                continue
            if c["included"] and (n is None or not n["included"] or n["kind"] != c["kind"] or n["project_dir"] != c["project_dir"]):
                problems.append(f"the confirmed session {sid} is missing, changed or no longer carried"
                                + (f" ({why[sid]})" if sid in why else ""))
            elif not c["included"] and n is not None and n["included"]:
                problems.append(f"session {sid} was skipped when confirmed and would be carried now")
        for sid, n in new.items():
            if sid not in old and n["included"]:
                if n["kind"] not in kinds:
                    problems.append(f"the new session {sid} has the kind {n['kind']!r}, which was not confirmed")
                elif n["project_dir"] is not None and n["project_dir"] not in confirmed["project_dirs"]:
                    problems.append(f"the new session {sid} is in the project dir {n['project_dir']}, which was not confirmed")
        for d, ids in current["foreign"].items():
            new_ids = sorted(set(ids) - set(confirmed["foreign"].get(d, [])))
            if new_ids:
                problems.append(f"a session that is not AFClaude's appeared in {d}: {new_ids[0]}")
        for link, target in sorted(confirmed["links"].items()):
            if link not in current["links"] and session_of(link) in removed:
                continue
            if current["links"].get(link) != target:
                problems.append(f"the confirmed link {link} is gone or resolves to another file")
        for link, target in sorted(current["links"].items()):
            if link not in confirmed["links"] and not _carried_target(target, current):
                problems.append(f"the new link {link} brings {target}, which is not carried as itself")
        for key, what in (("project_dirs", "project dirs"), ("memory_dirs", "memory dirs"), ("extras", "settings, hook and root files")):
            added, gone = sorted(set(current[key]) - set(confirmed[key])), sorted(set(confirmed[key]) - set(current[key]))
            if key == "project_dirs":       # a dir that held only removed sessions went with them (a memory dir stays a problem)
                gone = [d for d in gone if d in confirmed["memory_dirs"] or not (
                    held := [s["session_id"] for s in confirmed["sessions"] if s["included"] and s["project_dir"] == d])
                    or not set(held) <= set(removed)]
            if added:
                problems.append(f"new {what} that were not confirmed: {', '.join(added[:3])}")
            if gone:
                problems.append(f"confirmed {what} are missing now: {', '.join(gone[:3])}")
        return problems
    except (KeyError, TypeError, AttributeError) as e:
        raise ExportError(f"the confirmed selection is not a selection summary ({type(e).__name__}: {e})") from e


def build_part(kit: Kit, conn: sqlite3.Connection, work: str, credentials: bool, out_dir: str,
               shared_selection: bool = False, accept: Optional[str] = None,
               confirm: Optional[Callable[[str], bool]] = None, echo: Callable[[str], None] = print,
               confirmed: Optional[dict[str, Any]] = None) -> ClaudePart:
    """Read the Claude data through the kit into `work` and describe it (the manifest's `claude` section). Raises
    ExportError on anything that does not add up, before a bundle is started. Shared mode needs the owner's confirmation:
    `accept` (the digest of the list), `confirm` (the prompt), or `confirmed` (the summary of a list the owner confirmed
    earlier: the current one is accepted when compare_selection finds nothing, 5e E2)."""
    ch = choose(kit, conn, work, credentials)
    facts, cscope, rscope, cid, config, claude_json, jfetch, sel, stage = (
        ch.facts, ch.cscope, ch.rscope, ch.cid, ch.config, ch.claude_json, ch.jfetch, ch.sel, ch.stage)
    gone: list[str] = []
    if facts.mode != workroot.MODE_SEPARATE:
        text = sel.listing_text()
        echo(text)
        if shared_selection is not True:
            raise SelectionPending("claude_config_mode is shared: the owner confirms the selection first "
                                   "(`afclaude export --shared-selection`)")
        if accept is not None:
            if accept != sel.digest():
                raise ExportError(f"the selection changed since it was confirmed (digest {sel.digest()}, accepted "
                                  f"{accept}): look at it again and confirm the new one")
        elif confirmed is not None:
            summary, cleanup = selection_summary(sel), cleanup_evidence(kit, conn, ch)
            drift = compare_selection(confirmed, summary, cleanup)
            if not drift and (gone := removed_by_cleanup(confirmed, summary, cleanup)[0]):
                echo(cleanup_note(gone))
            if drift:
                raise ExportError("the selection differs from the confirmed one by more than new sessions of the confirmed "
                                  f"kinds in the confirmed project dirs: {'; '.join(drift[:4])}"
                                  + (f" (+{len(drift) - 4} more)" if len(drift) > 4 else "")
                                  + f" (current digest {sel.digest()}): look at it again and confirm the new one")
        elif confirm is None or not confirm(text):
            raise SelectionPending(f"selection not confirmed: nothing exported (confirm at the prompt, or run again with "
                                   f"--accept {sel.digest()})")
    # the cross-check (separate: every project dir; shared: the selection's)
    problems: list[str] = []
    bases = [b for b in (config.base, facts.config_dir if facts.config_dir != workroot.DEFAULT_DIR else "") if b]
    for path, pdir in purge_paths(sel, facts, config, claude_json):
        problems += cross_check(sel, config, parse_purge(kit.purge_plan(cid, path)), bases, pdir)
    if problems:
        raise ExportError("the export does not carry everything `claude purge --dry-run` would delete (the export "
                          f"is extended, nothing is moved by hand): {'; '.join(sorted(set(problems))[:5])}"
                          + (f" (+{len(set(problems)) - 5} more)" if len(set(problems)) > 5 else ""))
    linked = sel.linked()
    need = config_bytes(config, sel)
    for link, target in sorted(linked.items()):
        echo(f"Link copied as a regular file: {link} -> {target}")
    free = shutil.disk_usage(out_dir).free
    if free < need * SPACE_FACTOR:
        import backup
        raise backup.DiskSpaceError(f"the Claude data is about {need // CHUNK} MB: the export needs about "
                                    f"{int(need * SPACE_FACTOR) // CHUNK} MB and {out_dir} has {free // CHUNK} MB free")
    fetched: dict[str, Fetched] = {}
    for scope in (cscope, rscope):
        paths = sorted({linked.get(i.path, i.path) if scope == cscope else i.path for i in sel.items if i.scope == scope})
        if paths:
            try:
                got = kit.fetch(scope, paths, os.path.join(stage, scope.kind))
            except ExportError as e:
                named = [f"config/{a} -> {b}" for a, b in sorted(linked.items()) if scope == cscope and b in str(e)]
                if not named:
                    raise
                raise type(e)(f"{e} (the target of the link {', '.join(named)})") from e
            for p, f in got.items():
                fetched[f"{'config' if scope.kind == 'config' else 'root'}/{p}"] = f
    for n, (link, target) in enumerate(sorted(linked.items())):     # its own staged file, as if the kit had sent the link's path
        t = fetched[f"config/{target}"]
        local = os.path.join(stage, f"link-{n:05d}")
        with open(t.local, "rb") as src, os.fdopen(os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            shutil.copyfileobj(src, out)
        fetched[f"config/{link}"] = Fetched(local, t.sha256, t.size, t.mtime)
    for it in sel.items:
        if it.transform == "history":
            f = fetched[it.member[len("claude/"):]]
            with open(f.local, "rb") as fh:
                body_h = filter_history(fh.read(), sel.af_paths)
            with open(f.local, "wb") as fh:
                fh.write(body_h)
            fetched[it.member[len("claude/"):]] = Fetched(f.local, hashlib.sha256(body_h).hexdigest(), len(body_h), f.mtime)
    newjson = transform_claude_json(claude_json, facts.mode, credentials, sel.json_paths, sel.trust_paths)
    jlocal = os.path.join(stage, "claude.json.out")
    body = json.dumps(newjson, indent=2, sort_keys=True).encode()
    with os.fdopen(os.open(jlocal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
        fh.write(body)
    fetched[f"config/{CLAUDE_JSON}"] = Fetched(jlocal, hashlib.sha256(body).hexdigest(), len(body), jfetch[CLAUDE_JSON].mtime)
    files: dict[str, dict[str, Any]] = {}
    paths_out: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    for it in sorted(sel.items, key=lambda i: i.member):
        f = fetched[it.member[len("claude/"):]]
        files[it.member] = {"sha256": f.sha256, "size": f.size, "mtime": f.mtime}
        paths_out[it.member] = f.local
        rows.append({"member": it.member, "scope": it.scope.kind if it.scope.kind != "json" else "config", "path": it.path,
                     "sha256": f.sha256, "size": f.size, "mtime": f.mtime, "rewritten": bool(it.transform)})
    chosen = [s for s in sel.sessions if s.included]
    liv = sorted(facts.live & {s for s in (session_of(i.path) for i in sel.items) if s})
    vwords = kit.claude_version().split()
    version = vwords[0] if vwords else ""
    if not version:
        raise ExportError("the kit did not report the Claude Code version")
    projects = [(str(p["name"]), str(p["path"])) for p in _projects(conn)]
    section: dict[str, Any] = {
        "mode": facts.mode, "old_config_dir": facts.config_dir, "old_root": facts.root, "credentials": credentials,
        "claude_version": version, "host_id": kit.host_id(),
        "files": rows, "excluded": sorted(sel.excluded, key=lambda e: e["path"]),
        "selection": ({"sessions": [{"session_id": s.session_id, "kind": s.kind, "cwd": s.cwd, "project_dir": s.project_dir,
                                     "transcript": s.project_dir is not None} for s in chosen],
                       "skipped_sessions": [{"session_id": s.session_id, "why": s.why} for s in sel.sessions if not s.included],
                       "project_dirs": sel.project_dirs,
                       "foreign_sessions": sum(len(v) for v in sel.foreign.values())}
                      if facts.mode == workroot.MODE_SHARED else {}),
        "live_transcripts": {"sessions": liv, "note": LIVE_NOTE},
        "repos": repos_of(projects, claude_json)}
    return ClaudePart(section, files, paths_out, sel.digest(), gone)


def _projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    import store
    return [dict(p) for p in store.list_projects(conn) if p.get("path")]


# ------------------------------------------------------------------ the guide

def guide(manifest: dict[str, Any]) -> str:
    """GUIDE.md: design §11.3's steps 1-9 with this bundle's values. A pure function of the manifest (GUIDE.md's own entry
    in `files` is not read), so verify can check the member against it."""
    c = manifest["claude"]
    n_files = len(c["files"])
    total = sum(f["size"] for f in c["files"])
    creds = ("The bundle **contains the Claude login** (D-174). " + LOGIN_WARNING + " A bundle whose name ends in `.enc` is password-protected "
             "(D-381: the password typed when it was made is asked again by `verify` and `restore`, or given as "
             "`--password-file`); a plain `.tar.gz` is **not**: keep it as private as the account and make the next one with "
             "`--password-file` or `--ask-password`."
             if c["credentials"] else
             "The bundle holds **no credentials** (they were unticked): sign Claude in for the new config dir at step 6.")
    live = c["live_transcripts"]["sessions"]
    sel = c["selection"]
    lines = [
        "# Reinstate guide", "",
        f"Generated from the manifest of this {manifest['kind']} bundle (made {manifest['created_at']}, install "
        f"`{manifest['install_id'][:8]}`, AFClaude {manifest.get('app_version') or 'unknown'}, schema "
        f"{manifest['schema_version']}). It holds the database and the Claude data AFClaude needs to continue "
        f"({n_files} files, {total} bytes).", "",
        f"- Claude mode of the old install: **{c['mode']}** (config dir `{c['old_config_dir']}`, working root `{c['old_root']}`, "
        "both for reference only: the new install chooses its own).",
        f"- Claude Code of the old host: **{c['claude_version']}** (install this version or newer).",
        f"- {creds}", ]
    if live:
        lines.append(f"- {len(live)} transcript(s) were {c['live_transcripts']['note']}: " + ", ".join(f"`{s}`" for s in live) + ".")
    else:
        lines.append("- No session was running during the copy: every transcript is complete.")
    if c["mode"] == workroot.MODE_SHARED:
        lines.append(f"- Picked out of the shared default config dir: {len(sel.get('sessions', []))} AFClaude session(s) in "
                     f"{len(sel.get('project_dirs', []))} project dir(s); {sel.get('foreign_sessions', 0)} other session(s) "
                     "in those dirs belong to someone else and are not in the bundle.")
    lines += ["", "## Steps", "",
              "1. **New host.** Install docker, tmux, Claude Code (the version above or newer), sshd and the bridge "
              "(`docker/install_host_bridge.sh`).",
              "2. **Deploy the containers** with the same `AFCLAUDE_PUBLIC_URL` (passkeys are bound to the domain; a new domain "
              "means registering passkeys again and updating the OIDC redirect URI) and `AFCLAUDE_DATA` pointing at a new, "
              "empty data directory.",
              "3. **Check the bundle** with `python3 backup.py verify BUNDLE` (every file against the manifest, the Claude data "
              "included). Restoring an export bundle (`backup.py restore`, the setup's \"restore from a backup or export\") is "
              "**not built yet** (phase 5d X5): it refuses until then.",
              "4. **Choose the working root** (no default). Transcripts are keyed by the encoded working directory: the same path "
              f"as before (`{c['old_root']}`) needs no path map; a new one needs the old-prefix to new-root map of the restore.",
              "5. **Write the Claude part** to the host (**not built yet**, phase 5d X5): the members `claude/config/...` go into "
              "the new config dir, `claude/root/...` into the working root, through the host kit's whitelisted restore; the "
              "files are listed with sha256 in the manifest. `plugins/` and `skills/` that `settings.json` enables are not in "
              "the bundle: install them again.",
              ("6. **The Claude login** is in the bundle, but works only if the old installation hasn't renewed it since the export (it "
               "does so by itself every few hours of use): stop Claude there for good, then try it here with one short message "
               "(`claude auth status` can say \"logged in\" of a login that no longer works). If it is refused, sign in anew for the "
               "new config dir (`claude auth login` with `CLAUDE_CONFIG_DIR` set to it)."
               if c["credentials"] else
               "6. **Sign Claude in** for the new config dir (`claude auth login` with `CLAUDE_CONFIG_DIR` set to it): the "
               "credentials were left out of this bundle."),
              "7. **Clone the project repos** into the working root:", ""]
    for r in c["repos"]:
        remote = r["remote"]
        lines.append(f"   - `{r['project']}` (was `{r['path']}`): " + (f"`{remote}`" if remote else
                     "no remote recorded: push it from the old host, or carry it as a `git bundle`"))
    if not c["repos"]:
        lines.append("   - no registered project has a path")
    lines += ["",
              "8. **Post-restore validation**: every manifest item present with its checksum, plus all host checks including the "
              "end-to-end session.",
              "9. **The install starts paused** with a banner \"restored from <backup time>: check and resume\". Resume it with "
              "`python3 tasks.py automation resume` in AFClaude's checkout; the task-managers then `--resume` their session "
              "where the transcript is present, otherwise they start fresh from the latest hand-off.", "",
              f"Left out on purpose ({len(c['excluded'])} rule(s)): " + (", ".join(f"`{e['path']}` ({e['reason'].split(':')[0]})"
                                                                              for e in c["excluded"]) or "nothing") + ".", ""]
    return "\n".join(lines)


def guide_of_bundle(bundle: str, password: Optional[bytes] = None) -> str:
    """The guide of a bundle, rendered from its manifest (the manifest alone, no extraction). `password`: of a
    password-protected bundle."""
    import backup
    try:
        with backup._open_tar(bundle, password) as tar:
            mf = tar.extractfile(backup.MANIFEST)
            if mf is None:
                raise ExportError("the bundle has no manifest")
            manifest = backup._check_manifest(json.loads(mf.read(backup.MANIFEST_MAX).decode()))
    except (tarfile.TarError, OSError, ValueError, KeyError, backup.BackupError) as e:
        raise ExportError(f"the bundle {bundle} can't be read ({e})") from e
    if manifest["kind"] != "export":
        raise ExportError(f"{bundle} is a {manifest['kind']} bundle: only an export has a guide")
    return guide(manifest)


# ------------------------------------------------------------------ the command

def make(out_dir: str, credentials: bool = True, shared_selection: bool = False, accept: Optional[str] = None,
         db: Optional[str] = None, kit: Optional[Kit] = None, confirm: Optional[Callable[[str], bool]] = None,
         echo: Callable[[str], None] = print, password: Optional[bytes] = None) -> dict[str, Any]:
    """The export bundle in out_dir (backup.create kind export). The staged Claude files live in a private directory in
    out_dir for the span and are removed again. `password` (bytes): the bundle is written inside the password envelope
    (bundle_crypt, `.tar.gz.enc`), D-381."""
    import backup
    import store
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix=backup.WORK_PREFIX + "export-", dir=out_dir)
    conn = store.connect(db)
    try:
        part = build_part(kit or BridgeKit(), conn, work, credentials, out_dir, shared_selection, accept, confirm, echo)
        return backup.create(out_dir, db, kind="export", claude=part, password=password)
    finally:
        conn.close()
        shutil.rmtree(work, ignore_errors=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    import backup
    try:
        if args[:1] == ["guide"]:
            rest = args[1:]
            pwfile = None
            if len(rest) == 3 and rest[1] == "--password-file":
                rest, pwfile = rest[:1], rest[2]
            if len(rest) != 1:
                print("usage: export.py guide BUNDLE [--password-file FILE]", file=sys.stderr)
                return 2
            print(guide_of_bundle(rest[0], backup.bundle_password(rest[0], pwfile)), end="")
            return 0
        ap = argparse.ArgumentParser(prog="afclaude export", description="The export bundle: the DB bundle plus the Claude data "
                                     "(config dir, working root files) and a generated reinstate guide (phase 5d X4).")
        ap.add_argument("--out", required=True, metavar="DIR", help="where the bundle is written (private, never an existing file)")
        ap.add_argument("--no-credentials", action="store_true",
                        help="leave the Claude login out (.credentials.json and the account block of .claude.json); by default "
                             "they are IN the bundle (D-174). " + LOGIN_WARNING)
        ap.add_argument("--shared-selection", action="store_true",
                        help="shared mode: print the session and project list for the owner to confirm; exports after a yes at the "
                             "prompt, or with --accept DIGEST")
        ap.add_argument("--accept", metavar="DIGEST", help="with --shared-selection: the digest of the list the owner confirmed (it "
                        "covers every file path, so it only holds while no session writes: on a live install use the prompt; a move "
                        "pauses first)")
        ap.add_argument("--db", default=None, help="database path (default: $AFCLAUDE_DB or $AFCLAUDE_DATA/afclaude.db)")
        pw = ap.add_mutually_exclusive_group()
        pw.add_argument("--password-file", metavar="FILE", default=None,
                        help="protect the bundle with the password in this file (mode 600, read once): <name>.tar.gz.enc; "
                             "never given on the command line (D-381)")
        pw.add_argument("--ask-password", action="store_true",
                        help="protect the bundle with a password typed twice at the terminal")
        a = ap.parse_args(args)
        password = (bundle_crypt.password_for(a.password_file, True, "the export") if a.password_file or a.ask_password else None)

        def ask(text: str) -> bool:
            if not sys.stdin.isatty():
                return False
            return input("Export exactly this selection? [yes/N] ").strip().lower() == "yes"
        out = make(a.out, not a.no_credentials, a.shared_selection, a.accept, a.db, confirm=ask,
                   echo=lambda t: print(t, file=sys.stderr), password=password)
    except SelectionPending as e:
        print(f"not exported: {e}", file=sys.stderr)
        return 3
    except (ExportError, backup.BackupError, bundle_crypt.CryptError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps({k: out[k] for k in ("path", "sha256", "size")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
