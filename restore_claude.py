#!/usr/bin/env python3
"""restore_claude.py: the Claude part of a restore into a new working root (phase 5d X5, docs/phase5d_plan.md §3.5; D-165, D-187,
D-161, D-173, D-338, D-235).

`backup.restore(..., claude=ClaudeRestore(new_root))` stages the bundle's `claude/` members next to the database (every member
checked against the manifest by backup._read), and this module then, before anything lands on the host:

  1. maps the paths: old working root -> new (prefix; in a shared-mode bundle each registered project's old path -> `<new root>/<slug>`
     and only the workspace root itself, the rest of that workspace is not AFClaude's), the encoded project-dir names under
     `projects/`, the `.claude.json` keys and values, `history.jsonl`'s `project` field; transcript contents are not rewritten
     (`--resume` finds a session by id in every project dir, docs/phase5d_x0_spike.md);
  2. splits the members: what the X2 spec owns is not restored (claudehome.restorable) and listed with each carried difference;
  3. maps the database (`install.path_map`: projects.path, driven_sessions, prompt variables, settings, working_root; the record
     meta.restore_record lists every path-like value no pair covers and every one kept on purpose);
  4. streams the mapped members as one tar through the host kit's `claude-restore` (kit 12: writes only under the new config dir and
     into the projects' clones, never overwrites, never into a root's `.claude/`, nothing left behind on a failure).

Not here: `host.json` (only the owner's installer writes it, D-338: a root or config dir it does not list stops the restore with the
installer line), signing in, and `claude-config apply` (the setup's provision step, which runs next: the spec wins over the carried
values). The install stays paused (D-173)."""
from __future__ import annotations

import json
import os
import re
import tarfile
import threading
from dataclasses import dataclass
from typing import IO, Any, Mapping, Optional, Protocol, Sequence

import actions
import backup
import claudehome
import export
import host
import pathmap
import project_docs
import workroot

CLAUDE_JSON = "claude/config/.claude.json"
HISTORY = "claude/config/history.jsonl"
PROJECTS = "claude/config/projects/"
KIT_COMMAND = "claude-restore"
# What the kit's `claude-restore` writes under the config dir (D-400, D-338): state only, never anything Claude Code or its tools run.
# Mirrors docker/host-kit/host_exec.py RESTORE_CONFIG_* and its name rules (the kit enforces; this side sorts the rest into the record
# as not restored): projects/ is checked by projects_ok, file-history/, tasks/ and todos/ by state_ok.
CONFIG_STATE_FILES = ("history.jsonl", ".credentials.json", ".claude.json")
CREDENTIALS_FILE = ".credentials.json"
# The carried .claude.json is an allowlist of known state keys (D-401); mirrors RESTORE_JSON_* of the kit. mcpServers is not carried:
# `claude-config apply` sets afclaude's entry. The login keys only when the bundle's manifest says the credentials were included
# (D-174); primaryApiKey and customApiKeyResponses never. Everything else is dropped here and listed in the record.
JSON_KEYS = ("hasCompletedOnboarding", "lastOnboardingVersion", "theme", "numStartups", "firstStartTime", "firstStartVersion",
             "installMethod", "autoUpdates", "migrationVersion", "tipsHistory", "tipsHistoryByCommand", "tipLifetimeShownCounts",
             "promptQueueUseCount", "seenNotifications", "githubRepoPaths", "projects")
JSON_LOGIN_KEYS = ("oauthAccount", "userID", "managedSettingsNoticeSeenOrg")
JSON_NEVER = ("primaryApiKey", "customApiKeyResponses")
JSON_PROJECT_KEYS = ("hasTrustDialogAccepted", "hasCompletedProjectOnboarding", "projectOnboardingSeenCount",
                     "hasClaudeMdExternalIncludesWarningShown", "lastSessionId")
JSON_TRUST = "hasTrustDialogAccepted"           # kept only for a path at or below one of the host kit's roots (the kit's trust_path_ok)
PROJECT_DIR_RE = re.compile(r"^-[A-Za-z0-9-]+\Z")        # an encoded project dir; mirrors the kit's PROJECT_DIR / SAFE_NAME
DATA_SUFFIXES = (".jsonl", ".json", ".txt", ".md", ".log", ".csv")        # the kit's DATA_SUFFIXES
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")
STATE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_@-]*(\.json)?\Z")       # the kit's STATE_NAME, TASKS_MARK and UUID
TASKS_MARK = ".highwatermark"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
RUNS_CODE = ("agents", "skills", "plugins")
MAPPED_DIR = ".mapped"                 # in the staging directory: the files this module rewrote
UNMAPPED_MAX = 200


class RestoreError(backup.BackupError):
    """The Claude part cannot be restored (D-235): nothing was written on the host; the message says what to fix."""


@dataclass(frozen=True)
class Member:
    name: str                           # `config/<rel>` or `root/<rel>`, as the kit reads it
    path: str                           # the file that holds the bytes
    size: int
    mtime: int
    sha256: str


class RestoreKit(Protocol):
    def check(self) -> None: ...
    def host_config(self) -> dict[str, Any]: ...
    def host_id(self) -> str: ...
    def restore(self, config_id: str, root_index: int, members: Sequence[Member], credentials: bool) -> dict[str, str]: ...


def write_tar(out: IO[bytes], members: Sequence[Member]) -> None:
    """The members as a pax tar, each file with its sha256 in the header AFCLAUDE.sha256 (what the kit checks)."""
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for m in members:
            ti = tarfile.TarInfo(m.name)
            ti.size, ti.mtime, ti.mode, ti.uid, ti.gid = m.size, m.mtime, 0o600, 0, 0
            ti.pax_headers = {"AFCLAUDE.sha256": m.sha256}
            with open(m.path, "rb") as src:
                tar.addfile(ti, src)


class BridgeRestoreKit(export.BridgeKit):
    """The kit over the bridge: `claude-restore <id> <root index> [credentials]` with the tar on stdin."""

    def check(self) -> None:
        try:
            info = getattr(host, "check_kit")(old_ok=True, oldest=getattr(host, "NEW_ARGS_KIT"))
        except getattr(host, "HostKitError") as e:
            raise export.ExportError(f"the host kit does not match this code: {e}") from e
        if info is None or KIT_COMMAND not in info.get("commands", []):
            raise export.KitUnavailable(f"{export.KIT_MISSING}: the installed kit lacks {KIT_COMMAND}")

    def restore(self, config_id: str, root_index: int, members: Sequence[Member], credentials: bool) -> dict[str, str]:
        proc = self._call([KIT_COMMAND, config_id, str(root_index), *(["credentials"] if credentials else [])])
        timer = threading.Timer(export.FETCH_TIMEOUT, proc.kill)
        timer.start()
        failed: list[BaseException] = []

        def feed() -> None:
            try:
                if proc.stdin is None:
                    raise RestoreError("the bridge call has no stdin")
                with proc.stdin:
                    write_tar(proc.stdin, members)
            except BrokenPipeError:
                pass                                   # the kit stopped on a denial: its reason is on stderr
            except BaseException as e:                 # noqa: BLE001 - reported below, the kit's call is stopped
                failed.append(e)
                proc.kill()
        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        try:
            if proc.stdout is None or proc.stderr is None:
                raise RestoreError("the bridge call has no stdout or stderr")
            out, err = proc.stdout.read(), proc.stderr.read()
            rc = proc.wait()
        finally:
            timer.cancel()
            writer.join()
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
        if failed:
            raise RestoreError(f"the members could not be sent to the host kit: {failed[0]}")
        try:
            self._rc(rc, err, KIT_COMMAND)
        except export.ExportError as e:
            if isinstance(e, export.KitUnavailable):
                raise
            if b"NOT removed" in err:                  # the kit could not undo everything it made: never claim a clean host
                raise RestoreError(f"{e}; {err.decode('utf-8', 'replace').strip()[-300:]}: the config dir "
                                   "and the clones' files named there must be removed by hand before a retry") from e
            raise RestoreError(f"{e}; the kit removed what it had made: nothing of the Claude part is on the host") from e
        try:
            answer = json.loads(out.decode("utf-8"))
            files = answer["files"]
        except (ValueError, KeyError, TypeError) as e:
            raise RestoreError(f"claude-restore answered something this code does not understand ({type(e).__name__}): "
                               "the config dir may be half written") from e
        if not isinstance(files, dict) or answer.get("config") != config_id or answer.get("root") != root_index:
            raise RestoreError("claude-restore answered for another config dir or root, or without a file list: the config dir "
                               "may be half written")
        return {str(k): str(v) for k, v in files.items()}


# ------------------------------------------------------------------ the path map

def project_pairs(shared: bool, old_root: str, new_root: str, projects: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """The registered projects' (old path, new path). Separate mode: every path below the old root moves with it. Shared mode: a
    project at the old workspace's `work/<name>` becomes `<new root>/<name>` (its slug is the last component); two projects with one
    slug, or a project outside the old root, stop the restore (RestoreError names them). A project without a path is skipped."""
    pairs: list[tuple[str, str]] = []
    slugs: dict[str, str] = {}
    for name, path in projects:
        if not path or not shared:
            continue
        if not pathmap._under(path, old_root) or path == old_root:
            raise RestoreError(f"project {name} lives at {path}, outside the old working folder {old_root}: a shared-mode bundle "
                               "carries only projects inside it; fix the project's path first")
        slug = os.path.basename(path)
        if slug in slugs:
            raise RestoreError(f"projects {slugs[slug]} and {name} both end in {slug!r}: the new folder would hold one clone "
                               f"for both ({new_root}/{slug})")
        slugs[slug] = name
        pairs.append((path, os.path.join(new_root, slug)))
    return pairs


def build_map(manifest_claude: Mapping[str, Any], new_root: str, new_config_dir: str,
              projects: Sequence[tuple[str, str]]) -> pathmap.PathMap:
    old_root, old_cfg = manifest_claude["old_root"], manifest_claude["old_config_dir"]
    shared = manifest_claude["mode"] == workroot.MODE_SHARED
    pairs = project_pairs(shared, old_root, new_root, projects)
    cfg = ((old_cfg, new_config_dir),) if old_cfg.startswith("/") else ()      # a shared-mode bundle names the default dir `default`
    if shared:
        return pathmap.PathMap(prefix=(*pairs, *cfg), exact=((old_root, new_root),))
    return pathmap.PathMap(prefix=((old_root, new_root), *cfg))


def encoded_dirs(pm: pathmap.PathMap, candidates: Sequence[str], names: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """({old dir name: new dir name}, the names no candidate path owns) for the `projects/<dir>` names of the bundle. A name is the
    encoding of an old path (export.dir_matches) that the map moves; the new name is the encoding of the new path. A new name
    Claude Code would cut (over export.NAME_MAX characters, with a hash we cannot reproduce) is an error, not a guess."""
    out: dict[str, str] = {}
    for name in names:
        for old in candidates:
            new = pm.map(old)
            if new is not None and export.dir_matches(name, old):
                enc = export.encode_cwd(new)
                if len(enc) > export.NAME_MAX:
                    raise RestoreError(f"the new path {new} is too long: Claude Code would name its project dir with a hash this "
                                       "restore can't reproduce; choose a shorter working folder")
                out[name] = enc
                break
    return out, [n for n in names if n not in out]


def projects_ok(rest: Sequence[str]) -> bool:
    """`rest` below `projects/`: `<encoded dir>/<name>.jsonl`, `<dir>/memory/<name>.md`, and below `<dir>/<session>/` the session data
    files `subagents/**` (.jsonl/.json) and `tool-results/**` (DATA_SUFFIXES) (D-401); the kit's restore_projects_ok."""
    if len(rest) < 2 or not PROJECT_DIR_RE.match(rest[0]) or not all(SAFE_NAME_RE.match(p) for p in rest[1:]):
        return False
    tail = rest[1:]
    if len(tail) == 1:
        return tail[0].endswith(".jsonl")
    if tail[-1].casefold() in project_docs.INSTRUCTION_FILES:
        return False
    if tail[0] == "memory":
        return len(tail) == 2 and tail[1].endswith(".md")
    return len(tail) >= 3 and tail[1] in ("subagents", "tool-results") and tail[-1].endswith(DATA_SUFFIXES) \
        and (tail[1] == "tool-results" or tail[-1].endswith((".jsonl", ".json")))


def state_ok(rest: Sequence[str]) -> bool:
    """`rest` below the config dir: `file-history/<session id>/<name>`, `tasks/<session id>/<name or .highwatermark>` or
    `todos/<name>.json`, exactly that deep; the kit's restore_state_ok."""
    if rest[0] == "todos":
        return len(rest) == 2 and bool(STATE_NAME_RE.match(rest[1])) and rest[1].endswith(".json")
    return len(rest) == 3 and rest[0] in ("file-history", "tasks") and bool(UUID_RE.match(rest[1])) \
        and (bool(STATE_NAME_RE.match(rest[2])) or rest[0] == "tasks" and rest[2] == TASKS_MARK)


def state_member(member: str, credentials: bool = True) -> bool:
    """Is the bundle member state the kit restores? A `claude/root/` member is a project's BACKLOG.md or a *.md below its backlog/
    that is no instruction file (the kit checks the clone); `.credentials.json` only when the bundle carries the credentials (D-401)."""
    parts = member.split("/")
    if parts[1] == "root":
        return export.local_file_ok(member)
    rest = parts[2:]
    if rest == [CREDENTIALS_FILE]:
        return credentials
    if rest[0] == "projects":
        return projects_ok(rest[1:])
    return (len(rest) == 1 and rest[0] in CONFIG_STATE_FILES) or state_ok(rest)


def not_restored(members: Sequence[str]) -> dict[str, Any]:
    """The config members the kit does not take, for the restore record: per top-level name the number of files; `agents`,
    `skills` and `plugins` (code Claude Code runs) are named as such: a restore must not let a compromised container plant code the
    host runs (D-338), and AFClaude's own agent definitions live in the repo."""
    counts: dict[str, int] = {}
    for m in members:
        top = m.split("/")[2]
        counts[top] = counts.get(top, 0) + 1
    return {"files_per_name": counts, "runs_code": sorted(n for n in counts if n in RUNS_CODE),
            "reason": "not state: written by claude-config apply (settings, hooks, CLAUDE.md) or left to the owner (agents, skills, plugins, "
                      "anything else), D-400"}


def map_claude_json(data: bytes, pm: pathmap.PathMap, unmapped: list[str], dropped: list[str], credentials: bool = True,
                    roots: Sequence[str] = (), data_dirs: Sequence[str] = ()) -> bytes:
    """`.claude.json` reduced to the allowlist of state keys (JSON_KEYS; the login keys with `credentials`; per project the trust and
    last-session keys; the trust mark only for a path at or below one of the kit's `roots` and in none of its `data_dirs`, both with
    links followed, as the kit judges it: it refuses the others) with the `projects` keys and every path-like value mapped (the trust marks and the repo paths follow the new
    places); a key that two old paths map to is an error. Every other key (hooks, helpers, MCP servers, allow rules, caches,
    primaryApiKey, customApiKeyResponses, a login the bundle does not carry) is dropped and listed in `dropped`; `claude-config apply`
    sets AFClaude's own MCP entry. The file is rewritten as JSON (Claude Code rewrites it anyway)."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise RestoreError(f"the carried .claude.json is not JSON ({e})") from e
    if not isinstance(doc, dict):
        raise RestoreError("the carried .claude.json is not an object")
    out: dict[str, Any] = {}
    seen_project_keys: set[str] = set()
    for k, v in doc.items():
        if k in JSON_NEVER or not (k in JSON_KEYS or (credentials and k in JSON_LOGIN_KEYS)):
            dropped.append(k)
        elif k == "projects" and isinstance(v, dict):
            projs: dict[str, Any] = {}
            for path, entry in v.items():
                new = pm.map(path) if pathmap.looks_like_path(path) else None
                if new is None:
                    unmapped.append(f".claude.json projects key: {path}")
                    new = path
                if new in projs:
                    raise RestoreError(f".claude.json projects: two paths map to {new}")
                if isinstance(entry, dict):
                    seen_project_keys |= {x for x in entry if x not in JSON_PROJECT_KEYS}
                    entry = {x: y for x, y in entry.items() if x in JSON_PROJECT_KEYS}
                    if JSON_TRUST in entry and (os.path.normpath(new) != new or not any(pathmap._under(new, r) for r in roots)
                                                or any(pathmap._under(new, d) for d in data_dirs)):
                        del entry[JSON_TRUST]
                        dropped.append(f"projects[{new}].{JSON_TRUST}")
                projs[new] = pm.walk(entry, f".claude.json projects[{path}]", unmapped)
            out[k] = projs
        elif k == "projects":
            dropped.append(k)
        else:
            out[k] = pm.walk(v, f".claude.json {k}", unmapped)
    dropped.extend(f"projects[*].{x}" for x in sorted(seen_project_keys))
    return (json.dumps(out, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def map_history(src: str, dst: str, pm: pathmap.PathMap, unmapped: list[str]) -> None:
    """history.jsonl line by line: the `project` field mapped. A line that is not a JSON object is an error."""
    seen: set[str] = set()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        for n, line in enumerate(fin, 1):
            if not line.strip():
                fout.write(line)
                continue
            try:
                row = json.loads(line)
            except ValueError:
                raise RestoreError(f"history.jsonl line {n} is not JSON") from None
            if not isinstance(row, dict):
                raise RestoreError(f"history.jsonl line {n} is not an object")
            p = row.get("project")
            if pathmap.looks_like_path(p):
                new = pm.map(p)
                if new is None:
                    seen.add(p)
                else:
                    row["project"] = new
                    line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
            fout.write(line)
    unmapped.extend(f"history.jsonl project: {p}" for p in sorted(seen))


def _sha(path: str) -> str:
    return backup._sha256(path)


def _read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


# ------------------------------------------------------------------ the restore

class ClaudeRestore:
    """What backup.restore calls for a bundle with a Claude part: `preflight` (before anything is extracted), `prepare` (on the
    restored database in the work area: the map, the members, the database's paths; writes nothing on the host) and `write` (the
    kit call, the last step that can fail: backup.restore runs every other check before it)."""

    def __init__(self, working_root: str, kit: Optional[RestoreKit] = None) -> None:
        self.root = working_root
        self.config_dir = workroot.afclaude_config_dir(working_root)
        self.kit: RestoreKit = kit or BridgeRestoreKit()
        self.config_id = ""
        self.root_index = -1
        self.install_line = ""
        self.roots: list[str] = []
        self.data_dirs: list[str] = []
        self.old_root = ""
        self.same_host = True
        self.credentials = False
        self.written = False
        self._out: list[Member] = []

    def preflight(self, manifest: Mapping[str, Any]) -> None:
        c = manifest.get("claude")
        if c is None:
            raise RestoreError("this bundle has no Claude part: --working-root belongs to an export or a move bundle that has "
                               "one (a database bundle restores without it)")
        try:
            workroot.check_root(self.root)
        except ValueError as e:
            raise RestoreError(f"the working folder {self.root!r}: {e}") from e
        try:
            self.kit.check()
            conf = self.kit.host_config()
        except export.ExportError as e:
            raise RestoreError(str(e)) from e
        import setup_steps
        self.install_line = setup_steps.install_line(self.root, self.config_dir, conf)
        roots = [r for r in (conf.get("roots") or []) if isinstance(r, str)]
        # the trust marks: the kit follows links in the roots and data folders, and only the host can (never resolved here)
        res = conf.get("resolved")
        if not isinstance(res, dict) or not all(isinstance(res.get(k), list) and res[k] and all(isinstance(p, str) for p in res[k])
                                                for k in ("roots", "data")):
            raise RestoreError(f"the host kit does not say where its folders lead (host-config `resolved`): {export.KIT_MISSING}")
        self.roots, self.data_dirs = res["roots"], res["data"]
        # the old install is on this host when the bundle's host identity (the export recorded the hash of /etc/machine-id) is this host's,
        # or the bundle records none (D-401, fail-fast: unknown counts as the same host), or the kit lists the old workspace beside the
        # new folder (D-400): only then must the new folder keep clear of it; on another server the same folder layout is fine (the kit
        # still refuses a config dir that holds files)
        try:
            mine = self.kit.host_id()
        except export.ExportError as e:
            raise RestoreError(str(e)) from e
        old_id = c.get("host_id")
        self.same_host = old_id is None or old_id == mine or any(
            pathmap._under(c["old_root"], r) or pathmap._under(r, c["old_root"]) for r in roots if r != self.root)
        why = pathmap.new_root_refusal(c["old_root"], self.root, self.same_host)
        if why:
            raise RestoreError(why + (" (the bundle records no host identity: it is treated as made on this host)" if old_id is None else
                                      " (the bundle was made on this host)"))
        try:
            workroot.check_ancestors(self.root, conf)           # the setup's own working-root checks, before anything is written
        except ValueError as e:
            raise RestoreError(f"the working folder {self.root!r}: {e}") from e
        ids = [k for k, v in (conf.get("config_dirs") or {}).items() if v == self.config_dir]
        if self.root not in roots or len(ids) != 1:
            raise RestoreError(f"the host kit does not list the new working folder and its config dir (host.json is the owner's, "
                               f"D-338: nothing here writes it). Run on the host: {self.install_line}")
        self.config_id, self.root_index = ids[0], roots.index(self.root)

    def prepare(self, conn: Any, manifest: Mapping[str, Any], stage: str, *, actor: str, via: str) -> dict[str, Any]:
        c = manifest["claude"]
        self.old_root = c["old_root"]
        self.credentials = bool(c["credentials"])
        shared = c["mode"] == workroot.MODE_SHARED
        projects = [(r["name"], r["path"]) for r in conn.execute("SELECT name, path FROM projects WHERE path IS NOT NULL")]
        members = sorted(f["member"] for f in c["files"])
        sums = {f["member"]: f for f in c["files"]}
        write_all, owned = claudehome.restorable(members, shared)
        write = [m for m in write_all if state_member(m, self.credentials)]
        left_out = [m for m in write_all if not state_member(m, self.credentials)]
        pm = build_map(c, self.root, self.config_dir, projects)
        unmapped: list[str] = []
        dropped: list[str] = []

        def staged(m: str) -> str:
            return os.path.join(stage, *m.split("/")[1:])               # claude/config/x -> <stage>/config/x
        # the old paths a project dir name can stand for: the registered projects, the old root, the trust marks, the sessions' cwd
        cands = {p for _n, p in projects} | {c["old_root"]}
        if CLAUDE_JSON in members:
            cj = json.loads(_read(staged(CLAUDE_JSON)).decode("utf-8"))
            cands |= {k for k in (cj.get("projects") or {}) if isinstance(k, str)}
        cands |= {r[0] for r in conn.execute("SELECT cwd FROM driven_sessions WHERE cwd IS NOT NULL")}
        dir_names = sorted({m[len(PROJECTS):].split("/")[0] for m in write if m.startswith(PROJECTS)})
        dir_map, unmapped_dirs = encoded_dirs(pm, sorted(cands, key=len, reverse=True), dir_names)
        out: list[Member] = []
        rewritten: dict[str, dict[str, str]] = {}
        names: dict[str, str] = {}
        transcripts: dict[str, list[Any]] = {}        # the renamed ones: the sampler's offsets go with them
        os.makedirs(os.path.join(stage, MAPPED_DIR), mode=0o700, exist_ok=True)
        json_keys: dict[str, list[str]] = {}          # the key names .claude.json is written with: validation item 3 asks for them
        for m in write:
            f = sums[m]
            path, sha, size = staged(m), f["sha256"], f["size"]
            if m == CLAUDE_JSON:
                path = os.path.join(stage, MAPPED_DIR, "claude.json")
                with open(staged(m), "rb") as fh, open(path, "wb") as fo:
                    mapped = map_claude_json(fh.read(), pm, unmapped, dropped, self.credentials, self.roots, self.data_dirs)
                    fo.write(mapped)
                doc = json.loads(mapped)
                json_keys = {"top": sorted(doc), "projects": sorted(doc.get("projects") or {})}
            elif m == HISTORY:
                path = os.path.join(stage, MAPPED_DIR, "history.jsonl")
                map_history(staged(m), path, pm, unmapped)
            if path != staged(m):
                sha, size = _sha(path), os.path.getsize(path)
            name = self._new_name(m, pm, dir_map)
            if name in names.values():
                raise RestoreError(f"two members of the bundle land on {name}")
            names[m] = name
            if m.startswith(PROJECTS) and m.endswith(".jsonl") and name != "config/projects/" + m[len(PROJECTS):]:
                transcripts[m[len(PROJECTS):]] = [name[len("config/projects/"):], size]
            if sha != f["sha256"]:
                rewritten[name] = {"member": m, "from": f["sha256"], "to": sha}
            out.append(Member(name, path, size, int(f["mtime"]), sha))
        carried = {m: _read(staged(m)) for m in owned + [CLAUDE_JSON] if m in sums}
        tpl = claudehome.load_templates()
        spec = claudehome.build_spec(tpl, root_index=self.root_index, root=self.root,
                                     retention_days=actions.get_setting(conn, "claude_transcript_retention_days"), hooks=[],
                                     hooks_root_index=self.root_index, project_paths=[])
        record = {"mode": c["mode"], "old_config_dir": c["old_config_dir"], "config_id": self.config_id, "root_index": self.root_index,
                  "dir_map": dir_map, "unmapped_dirs": unmapped_dirs, "rewritten": rewritten, "written": len(out),
                  "bytes": sum(m.size for m in out), "not_written": owned, "not_restored": not_restored(left_out),
                  "claude_json_dropped": dropped, "claude_json_keys": json_keys,
                  "differences": claudehome.carried_differences(spec, carried),
                  "files_unmapped": unmapped[:UNMAPPED_MAX], "files_unmapped_count": len(unmapped),
                  "transcripts": "contents unchanged: --resume finds a session by id in every project dir (docs/phase5d_x0_spike.md)",
                  "install_line": self.install_line}
        actions.perform(conn, "install.path_map", {"map": pm.to_json(), "old_root": c["old_root"], "new_root": self.root,
                                                   "new_config_dir": self.config_dir, "claude": record,
                                                   "same_host": self.same_host,
                                                   "files": {m.name: m.sha256 for m in out},
                                                   "transcripts": transcripts}, actor=actor, via=via)
        self._out = out
        return record

    def write(self) -> None:
        """The kit writes the mapped members (the config dir, the projects' local files): the last step that can fail. A failure
        here, or a kit that answers something else than was sent, leaves the host as the kit left it (it removes what it made)."""
        out = self._out
        if not out:
            raise RestoreError("write() before prepare()")
        try:
            done = self.kit.restore(self.config_id, self.root_index, out, self.credentials)
        except RestoreError as e:
            if "clone must be there" in str(e):
                raise RestoreError(f"{e}. Clone the project from its remote into that place first (the guide lists the remotes), "
                                   "then restore again") from e
            if "half written" in str(e) or "by hand" in str(e):
                raise RestoreError(f"{e}. {self.left_on_host()}") from e
            raise
        self.written = True
        want = {m.name: m.sha256 for m in out}
        if done != want:
            raise RestoreError(f"the kit wrote {len(done)} files, expected {len(want)}, or checksums differ: "
                               f"{sorted(set(done) ^ set(want))[:5]}. {self.left_on_host()}")

    def left_on_host(self) -> str:
        """What the kit wrote on the host (the config dir and the clones' backlog files), and what the owner removes before a retry:
        nothing removes it automatically (the kit has no remove command, D-338)."""
        files = [os.path.join(self.root, m.name[len("root/"):]) for m in self._out if m.name.startswith("root/")]
        shown = ", ".join(files[:20]) + (f" and {len(files) - 20} more" if len(files) > 20 else "")
        return (f"The Claude part is on the host: remove the config dir {self.config_dir} (everything in it)"
                + (f" and these files in the project clones: {shown}" if files else "") + " before restoring again")

    def _new_name(self, member: str, pm: pathmap.PathMap, dir_map: Mapping[str, str]) -> str:
        """The kit's member name for a bundle member: the project dir renamed, a project's local file moved into its clone."""
        scope, rel = member.split("/", 2)[1], member.split("/", 2)[2]
        if scope == "config":
            if member.startswith(PROJECTS):
                first, _, rest = member[len(PROJECTS):].partition("/")
                return f"config/projects/{dir_map.get(first, first)}/{rest}"
            return f"config/{rel}"
        old = os.path.join(self.old_root, rel)
        new = pm.map(old)
        if new is None or not pathmap._under(new, self.root) or new == self.root:
            raise RestoreError(f"the project file {rel} (old path {old}) has no place under the new folder {self.root}: its "
                               "project is not in the registry or has no clone there")
        return "root/" + new[len(self.root):].lstrip("/")
