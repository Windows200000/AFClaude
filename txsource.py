#!/usr/bin/env python3
"""txsource.py: the reader switch (phase 5b K4, docs/phase5b_plan.md §3.4, D-164, D-234, D-235).

Today the readers of Claude's own files (the transcripts under <claude dir>/projects, the session
registry <claude dir>/sessions, the project docs of the host repo) read them through read-only mounts. The
runner container of 5b gets no such mounts (design §10.1): the same bytes come through the host kit's bridge
(docker/host-kit/host_exec.py: `transcripts`, `transcript-read`, `sessions`, `doc-files read`).

The switch is the environment variable AFCLAUDE_READERS:

  mount   (the default)  every reader reads the path it always read: the host, or a container with the mounts
  bridge                 every reader reads through the kit; nothing falls back to a mount (a failure of the
                         bridge raises, D-234/D-235). K7's cut-over sets it together with the removal of the mounts

Two ways to use the bridge, so each reader keeps its file-reading core:

  - A MIRROR for readers that open a transcript they found by session id (keepalive, dispatcher, compaction,
    usage review...): mirror() appends the missing bytes of the remote file to a local copy under
    <data>/tx_mirror/projects/<same relative path> (transcripts are append-only; a file that got shorter is
    fetched again) and sets the copy's mtime to the host's, so every getmtime / getsize / open of the existing
    code reads what the host has. A subagent file used only for its mtime is a stub (empty, mtime set); a
    later content read fills it in. The session registry is mirrored the same way (sessions_dir()).
  - RANGE READS for the scans that keep a byte offset per file (stalled.py, usage_sampler.py): listing() gives
    every file's size and mtime, read_range() the bytes from the stored offset on.

Every bridge answer is checked: a non-zero exit, bad JSON, a `truncated` flag or a non-empty `errors` list of
the listing raise TxError; a transcript that is gone is FileNotFoundError only when the kit says so in its own
words (rc 126 and the line `host_exec: denied (transcript-read: No such file or directory)`), never because some
error text mentions a file (an ssh failure raises TxError); a timeout raises as the subprocess does. The mirror
holds transcript text: its directories are 0700 and its files 0600, nothing in it is followed through a link.
The mirror is bounded (prune_mirror, run from listing() at most once an hour): a copy goes when the host no
longer has the file or when it was not brought up to date for MIRROR_KEEP_DAYS days; a reader that needs it
again fetches it again.

More than one Claude config dir (phase 5d X1, plan §3.1): the default dir (config_id()) plus every other dir a
session row names (driven_sessions.config_dir, an absolute path that host.json's `config_dirs` maps to the kit's id).
listing() / sessions_dir() cover all of them; each transcript path remembers the dir it was listed in (_rel_cfg) and is
read from that one; the same path in two dirs raises (D-235), and a session whose row names a dir is looked up in that
dir only. With no such row the behaviour is the single-dir one it always was.

The host's own commands (mount mode) follow the same rule on the files themselves (the "local files" section): the dir
the session's row names, and only that one; without one the default dir, then the other dirs that rows name. A row's dir
can't be redirected by the caller's environment: a session proves the owner's words with its own transcript
(owner_words.py) and asks the rows of the database it writes to. The default dir itself is the caller's: HOME or
KEEPALIVE_PROJECTS_DIR (tests) say where it is, for a session without a row or with a `default` one.

A transcript path a reader holds may be the host's own form (the DB keeps `sessions.path` that way, inbox verify
entries stored before the switch too): refresh_path maps a path below the host's projects dir to its mirror and
returns the local path to open; a transcript path that is neither raises (bridge mode never reads the mount).
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import glob
import json
import os
import pathlib
import re
import sqlite3
import stat
import time
from typing import Any, Callable, Iterator, Mapping, Optional

import host

MOUNT, BRIDGE = "mount", "bridge"
CHUNK = 1024 * 1024          # bytes per transcript-read call (host_exec.py TX_READ_MAX)
LIST_TTL = 1.0               # seconds a listing is reused (one tick looks up many sessions)
SESSIONS_TTL = 2.0           # seconds a mirrored session registry is reused (one preflight reads many pids)
CALL_TIMEOUT = 60            # seconds one bridge call may take (D-234: a timeout raises)
MIRROR_KEEP_DAYS = 14        # a mirrored file not brought up to date for this long is pruned (M3)
MIRROR_GRACE = 3600          # ... but never one touched within this many seconds (a reader may be using it)
PRUNE_EVERY = 3600           # seconds between two prunes of the mirror
GONE = "host_exec: denied (transcript-read: No such file or directory)"   # the kit's own answer for a missing file
GONE_META = "host_exec: denied (subagent-meta: No such file or directory)"
GONE_DIR = ("host_exec: denied (doc-files: not a directory)",   # ... for a directory that is not there for AFClaude
            "host_exec: denied (doc-files: directory outside the allowed roots (or in the data directory))")
# ... for the file only, its directory is there: PROGRESS.md itself denied, or its escaped JSON over the output cap
DOC_DENIED = re.compile(r"host_exec: denied \((doc-files: PROGRESS\.md[: ].*|output over \d+ bytes)\)")

_listing: tuple[float, dict[str, tuple[int, float]]] | None = None
_rel_cfg: dict[str, str] = {}                        # transcript path -> the kit's config id it was listed in
_extra: tuple[float, dict[str, str]] | None = None   # {config dir path: kit id} of the non-default dirs in use
ROWS_BUSY = 2.0              # seconds the read of the session rows waits for a lock (in WAL mode a writer holds none against it)
EXTRA_TTL = 30.0             # seconds the set of other config dirs in use is reused
_sessions_at: float | None = None
_pruned_at: float | None = None


class TxError(RuntimeError):
    """A bridge read failed or answered something a reader must not use (D-235)."""


def mode() -> str:
    """AFCLAUDE_READERS: `mount` (default, also when unset or empty) or `bridge`; anything else raises."""
    m = os.environ.get("AFCLAUDE_READERS", "").strip() or MOUNT
    if m not in (MOUNT, BRIDGE):
        raise TxError(f"AFCLAUDE_READERS={m!r}: expected {MOUNT!r} or {BRIDGE!r}")
    return m


def bridge_on() -> bool:
    return mode() == BRIDGE


def _now() -> float:
    return time.time()


def use_bridge(projects_dir: Optional[str], default_dir: str) -> bool:
    """Whether a scan of `projects_dir` (None = the default) goes through the bridge: always in bridge mode. An
    explicit projects dir other than the default is a local one, which bridge mode must never read (it would
    answer an empty scan once the mounts are gone): it raises (D-235)."""
    if not bridge_on():
        return False
    if projects_dir and os.path.normpath(projects_dir) != os.path.normpath(default_dir):
        raise TxError(f"projects dir {projects_dir!r} given with AFCLAUDE_READERS=bridge: the bridge reads the host's "
                      f"{default_dir!r} only")
    return True


def config_id() -> str:
    """The Claude config dir id on the host (`default` = ~/.claude; more ids come with 5d)."""
    return os.environ.get("AFCLAUDE_READ_CONFIG", "").strip() or "default"


@contextlib.contextmanager
def _rows_db() -> Iterator[Optional[sqlite3.Connection]]:
    """A connection that only reads, for the session rows: never store.connect(), whose schema init wants the write lock (a
    lookup inside a running write would wait for itself). None when no data folder is named (a worktree, a plain shell):
    there are no rows to ask. A database that is named but missing or unreadable raises (D-235)."""
    import store
    try:
        db = store.current_db()
    except store.DataDirError:
        yield None
        return
    if not os.path.isfile(db):
        raise store.DBUnavailable(f"the database {db} does not exist: it says which Claude config dir a session is in", "missing")
    try:
        conn = sqlite3.connect(pathlib.Path(os.path.abspath(db)).as_uri() + "?mode=ro", uri=True, timeout=ROWS_BUSY)
        try:
            yield conn
        finally:
            conn.close()
    except sqlite3.Error as e:
        raise store.as_db_error(e) from e


def _row_dirs(where: str, args: tuple[str, ...], conn: Optional[sqlite3.Connection]) -> list[str]:
    """The distinct driven_sessions.config_dir of the rows `where`, from the caller's `conn` or a connection of _rows_db. A
    database from before 5d X1 has no such column (or no table): no row names a dir."""
    if conn is None:
        with _rows_db() as own:
            return [] if own is None else _row_dirs(where, args, own)
    if not any(c[1] == "config_dir" for c in conn.execute("PRAGMA table_info(driven_sessions)")):
        return []
    return sorted(str(r[0]) for r in conn.execute(
        f"SELECT DISTINCT config_dir FROM driven_sessions WHERE config_dir IS NOT NULL AND {where}", args))


def row_config_dirs(conn: Optional[sqlite3.Connection] = None) -> list[str]:
    """The Claude config dirs other than the default that session rows name (driven_sessions.config_dir), sorted."""
    return _row_dirs("config_dir<>'default'", (), conn)


def row_config_dir(session_id: str, conn: Optional[sqlite3.Connection] = None) -> Optional[str]:
    """The Claude config dir the session's row names (an absolute path, or `default`), None without a row or a dir in it.
    Both modes ask here which dir a session is read from. `conn`: ask this database (the one a write that rests on the
    transcript goes to), not the process's own."""
    return next(iter(_row_dirs("session_id=?", (session_id,), conn)), None)


def extra_config_dirs() -> dict[str, str]:
    """{absolute path: the kit's config id} of the config dirs other than the default that session rows name
    (driven_sessions.config_dir), mapped through host.json's `config_dirs`. No such row: {} and no bridge call. A row
    naming a dir host.json does not list raises TxError (D-235: its transcripts would go unread)."""
    global _extra
    if _extra is not None and time.monotonic() - _extra[0] <= EXTRA_TTL:
        return _extra[1]
    paths = row_config_dirs()
    out: dict[str, str] = {}
    if paths:
        run: Callable[..., Any] = getattr(host, "host_config")
        dirs = run().get("config_dirs") or {}
        by_path = {str(v): str(k) for k, v in dirs.items()}
        for path in paths:
            if path not in by_path:
                raise TxError(f"a session row names the config dir {path!r}, which host.json's config_dirs does not "
                              "list: re-run the host kit install with it")
            out[path] = by_path[path]
    _extra = (time.monotonic(), out)
    return out


def config_ids() -> list[str]:
    """Every kit config id the readers list: the default (config_id()) and the other dirs in use."""
    return [config_id(), *sorted(set(extra_config_dirs().values()) - {config_id()})]


def config_id_for_session(session_id: str, conn: Optional[sqlite3.Connection] = None) -> Optional[str]:
    """The kit's config id of the dir the session's row names (the default id for `default`), or None when the
    session has no row or no dir stored (a row from before 5d X1: searched in every dir)."""
    cdir = row_config_dir(session_id, conn)
    if cdir is None:
        return None
    if cdir == "default":
        return config_id()
    ident = extra_config_dirs().get(cdir)
    if ident is None:
        raise TxError(f"session {session_id[:8]}'s row names the config dir {cdir!r}, which host.json's config_dirs "
                      "does not list")
    return ident


def mirror_root() -> str:
    """The local mirror directory: AFCLAUDE_TX_MIRROR, else tx_mirror/ next to the database (the data dir)."""
    env = os.environ.get("AFCLAUDE_TX_MIRROR", "").strip()
    if env:
        return os.path.abspath(env)
    import store
    return os.path.join(os.path.dirname(os.path.abspath(store.DB_PATH)), "tx_mirror")


def projects_mirror() -> str:
    return os.path.join(mirror_root(), "projects")


def _private_dirs(path: str) -> None:
    """Create `path` and its missing parents below the mirror root, 0700."""
    root = mirror_root()
    os.makedirs(root, mode=0o700, exist_ok=True)
    if not os.path.abspath(path).startswith(root + os.sep) and os.path.abspath(path) != root:
        raise TxError(f"{path!r} is outside the mirror {root!r}")
    os.makedirs(path, mode=0o700, exist_ok=True)
    real_root = os.path.realpath(root)           # nothing below the mirror may be a link (it is a writer's tree)
    if os.path.realpath(path) != os.path.normpath(os.path.join(real_root, os.path.relpath(path, root))):
        raise TxError(f"{path!r} is not a plain directory below the mirror {root!r} (a link in the way)")


def _call(argv: list[str]) -> Any:
    """One kit command that answers JSON. -> the parsed answer; rc != 0 or bad JSON raises TxError, a
    timeout raises subprocess.TimeoutExpired. A missing transcript is FileNotFoundError only by the kit's own
    answer (GONE / GONE_META, rc 126); any other failure, an ssh one included, is a TxError."""
    run: Callable[..., Any] = getattr(host, "run_on_host")      # host.py is untyped; looked up per call (tests patch it)
    r = run(argv, timeout=CALL_TIMEOUT)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()[:300]
        gone = {"transcript-read": GONE, "subagent-meta": GONE_META}.get(argv[0])
        if gone and r.returncode == 126 and gone in (r.stderr or "").splitlines():
            raise FileNotFoundError(f"{argv[2]}: gone on the host ({err})")
        raise TxError(f"`{' '.join(argv[:2])}` failed on the host, rc {r.returncode}: {err}")
    try:
        return json.loads(r.stdout)
    except ValueError as e:
        raise TxError(f"`{' '.join(argv[:2])}` did not answer JSON: {e}") from None


# ------------------------------------------------------------------ transcripts: listing and bytes

def listing(max_age: float = LIST_TTL) -> dict[str, tuple[int, float]]:
    """{path relative to <claude dir>/projects: (size, mtime)} of every transcript (main sessions and
    subagents) on the host. Reused for `max_age` seconds. A cut-off or unreadable listing raises."""
    global _listing
    if _listing is not None and time.monotonic() - _listing[0] <= max_age:
        return _listing[1]
    files: dict[str, tuple[int, float]] = {}
    where: dict[str, str] = {}
    for ident in config_ids():
        out = _call(["transcripts", ident, "--changed-since", "0", "--head", "0", "--tail", "0"])
        if not isinstance(out, dict) or not isinstance(out.get("files"), list):
            raise TxError("`transcripts` answered an unexpected shape")
        if out.get("truncated"):
            raise TxError("`transcripts` was cut off by a cap of the host kit (too many files): raise TX_MAX_FILES in "
                          "docker/host-kit/host_exec.py, bump the kit version and re-run the install")
        if out.get("errors"):
            raise TxError(f"the host could not read part of the transcripts: {str(out['errors'])[:300]}")
        for f in out["files"]:
            rel = str(f["path"])
            if rel in where:
                raise TxError(f"the transcript {rel!r} is in two Claude config dirs ({where[rel]!r} and {ident!r}): "
                              "a reader could not tell which one is the session's")
            where[rel] = ident
            files[rel] = (int(f["size"]), float(f["mtime"]))
    _rel_cfg.clear()
    _rel_cfg.update(where)
    _listing = (time.monotonic(), files)
    prune_mirror(files)
    return files


def scan_listing(base: str, top_level_only: bool) -> dict[str, int]:
    """For a scan that keeps a byte offset per file: {local-style path under `base`: size} of every transcript
    (top_level_only: the main transcripts, one per session: deciding_mains, as stalled.py scans). `base` is the
    path string the scan stores in its state (the host's projects dir), never opened in bridge mode. Always a fresh listing."""
    files = listing(0)
    rels = deciding_mains(files, _rel_cfg, config_id_for_session) if top_level_only else list(files)
    return {os.path.join(base, *r.split("/")): files[r][0] for r in rels}


def newest_copies(files: dict[str, tuple[int, float]]) -> list[str]:
    """Of main transcripts {path: (size, mtime)}, one path per session (the file name), sorted: the copy written last
    (then the longest). A session can have several (a move of AFClaude leaves the old copies behind, a changed cwd)."""
    best: dict[str, str] = {}
    for path in sorted(files):
        name = path.rsplit("/", 1)[-1]
        if name not in best or files[path][::-1] > files[best[name]][::-1]:
            best[name] = path
    return sorted(best.values())


def deciding_mains(files: dict[str, tuple[int, float]], where: Mapping[str, str],
                   named: Callable[[str], Optional[str]]) -> list[str]:
    """The one main transcript per session of the listing `files` that says what the session does: the copy in the
    config dir its row names (as session_mains), several there or none: newest_copies. `where`: the config dir each file
    is in, `named`: the one a session's row names (kit ids in bridge mode, paths in mount mode). A scan with one state per
    session would otherwise read every copy again on each pass, each overwriting the other's offset."""
    copies: dict[str, dict[str, tuple[int, float]]] = {}
    for rel, meta in files.items():
        if rel.count("/") == 1:
            copies.setdefault(rel.split("/")[1], {})[rel] = meta
    out: list[str] = []
    for name, group in copies.items():
        if len(group) > 1:
            only = named(name[:-len(".jsonl")])
            group = {r: m for r, m in group.items() if where.get(r) == only} or group
        out += newest_copies(group)
    return sorted(out)


def read_scan_chunk(base: str, path: str, offset: int, size: int) -> bytes:
    """The bytes [offset, size) of a transcript named by scan_listing's path (fewer when the host's file got
    shorter since the listing, none when it is gone)."""
    rel = os.path.relpath(path, base).replace(os.sep, "/")
    if size <= offset:
        return b""
    try:
        return read_range(rel, offset, size - offset)[0]
    except FileNotFoundError:        # deleted since the listing (Claude Code's cleanup): nothing to scan, as in mount mode
        return b""


def drop_listing() -> None:
    """Forget the cached listing (tests; a reader that must see a new file at once)."""
    global _listing, _sessions_at, _pruned_at, _extra
    _listing = None
    _extra = None
    _rel_cfg.clear()
    _sessions_at = None
    _pruned_at = None


def _cfg_of(rel: str) -> str:
    """The kit config id of the dir a transcript path was listed in; one not listed (yet) is looked for by a fresh
    listing when other dirs are in use, else it is the default dir's (the host answers "gone" if it is not there)."""
    if rel not in _rel_cfg and extra_config_dirs():
        listing(0)
    return _rel_cfg.get(rel, config_id())


def _read_chunk(rel: str, offset: int, length: int) -> tuple[bytes, int, float]:
    out = _call(["transcript-read", _cfg_of(rel), rel, str(offset), str(length)])
    try:
        data = base64.b64decode(out["data"], validate=True)
        size, mtime = int(out["size"]), float(out["mtime"])
        if out["path"] != rel or out["offset"] != offset or len(data) > length:
            raise ValueError("another file, offset or length than asked")
    except (KeyError, TypeError, ValueError) as e:
        raise TxError(f"`transcript-read` answered an unusable shape for {rel}: {e}") from None
    return data, size, mtime


def read_meta(rel: str) -> dict[str, Any]:
    """The parsed agent-<id>.meta.json at `rel` (relative to <claude dir>/projects: <project>/<session>/subagents/
    agent-<id>.meta.json) through the kit's `subagent-meta`. A missing file raises FileNotFoundError (the host's
    own answer); an unreadable, oversized or non-object one, or an answer of another shape, raises TxError."""
    try:
        out = _call(["subagent-meta", _cfg_of(rel[:-len(".meta.json")] + ".jsonl"), rel])
    except ValueError as e:     # host.bridge_argv's refusal: an agent id outside [A-Za-z0-9_-] has no whitelisted shape
        raise TxError(f"`subagent-meta` has no host shape for {rel}: {e}") from None
    meta = out.get("meta") if isinstance(out, dict) else None
    if not isinstance(meta, dict) or out.get("path") != rel:
        raise TxError(f"`subagent-meta` answered an unusable shape for {rel}")
    return meta


def read_range(rel: str, offset: int, length: int) -> tuple[bytes, int, float]:
    """Up to `length` bytes of the transcript from `offset` (several calls for more than CHUNK).
    -> (bytes, the file's size now, its mtime): fewer bytes than asked means the end of the file. The host's
    own error (the file is gone) raises FileNotFoundError."""
    if length <= 0:
        raise ValueError("read_range: length must be positive")
    buf = bytearray()
    while True:
        want = min(CHUNK, length - len(buf))
        data, size, mtime = _read_chunk(rel, offset + len(buf), want)
        buf += data
        if len(buf) >= length or len(data) < want or offset + len(buf) >= size:
            return bytes(buf), size, mtime


# ------------------------------------------------------------------ transcripts: the mirror

def mirror_path(rel: str) -> str:
    parts = rel.split("/")
    if not rel or rel.startswith("/") or "" in parts or ".." in parts or "." in parts:
        raise TxError(f"bad transcript path {rel!r}")
    return os.path.join(projects_mirror(), *parts)


def _set_mtime(path: str, mtime: float) -> None:
    os.utime(path, (mtime, mtime))


def mirror(rel: str) -> str:
    """Bring the local copy of the transcript up to date (appending what it lacks) -> its local path. The
    host's current size decides (no cached listing): a copy longer than the host's file is thrown away and
    fetched again. FileNotFoundError when the host no longer has it. One writer per file at a time (flock): the
    size is read under the lock."""
    path = mirror_path(rel)
    _private_dirs(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise TxError(f"{path!r} is not a regular file")
        have = os.fstat(fd).st_size
        while True:
            data, size, mtime = _read_chunk(rel, have, CHUNK)
            if size < have:                       # shorter than our copy: rewritten on the host
                os.ftruncate(fd, 0)
                have = 0
                continue
            if data:
                os.pwrite(fd, data, have)
                have += len(data)
            if have >= size:
                break
        os.utime(fd, (mtime, mtime))
    finally:
        os.close(fd)
    return path


def stub(rel: str, mtime: float) -> str:
    """A subagent file only looked at for its mtime: the local file exists (empty if never fetched) and has the
    host's mtime. Its size is the part mirrored so far, never the host's: a reader of the content calls mirror()."""
    path = mirror_path(rel)
    _private_dirs(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.utime(fd, (mtime, mtime))
    finally:
        os.close(fd)
    return path


def rel_of(path: str) -> Optional[str]:
    """The transcript path relative to the mirror, or None when `path` is not a mirrored file."""
    root = projects_mirror() + os.sep
    p = os.path.abspath(path)
    return p[len(root):].replace(os.sep, "/") if p.startswith(root) else None


def host_projects_dir() -> str:
    """The host's projects dir as the readers' default names it: KEEPALIVE_PROJECTS_DIR, else ~/.claude/projects
    (keepalive.PROJECTS_DIR)."""
    return os.environ.get("KEEPALIVE_PROJECTS_DIR", "") or os.path.expanduser("~/.claude/projects")


def rel_of_host(path: str, host_projects: Optional[str] = None) -> Optional[str]:
    """The transcript path relative to the host's projects dir (`host_projects`, default host_projects_dir()),
    or None when `path` is not below it: the host form a stored path (sessions.path, an inbox verify entry) has."""
    p = os.path.abspath(path)
    roots = [os.path.abspath(host_projects or host_projects_dir())]
    if host_projects is None or os.path.abspath(host_projects) == os.path.abspath(host_projects_dir()):
        roots += [os.path.join(d, "projects") for d in sorted(extra_config_dirs())]   # the other dirs in use (5d X1)
    for root in roots:
        if p.startswith(root + os.sep):
            return p[len(root) + 1:].replace(os.sep, "/")
    return None


def refresh_path(path: str, main_only: bool = False, host_projects: Optional[str] = None) -> str:
    """A reader is about to open the transcript `path`: bring its mirror up to date and return the local path to
    open. `path` is a mirror path, or the host's form (below `host_projects`: mapped to its mirror); anything
    else raises TxError (bridge mode never reads another path, M2). main_only: leave a subagent file alone (a
    reader that only wants its mtime, which a stub carries); its path is returned as the mirror's."""
    rel = rel_of(path)
    local = path
    if rel is None:
        rel = rel_of_host(path, host_projects)
        if rel is None:
            raise TxError(f"{path!r} is neither a mirrored transcript nor below the host's projects dir")
        local = mirror_path(rel)
    if not (main_only and rel.count("/") != 1):
        mirror(rel)
    return local


def refresh_listed(path: str, host_projects: Optional[str] = None) -> str:
    """refresh_path for a reader that goes through many transcripts in one pass: the listing (at most LIST_TTL old)
    decides instead of one bridge call per file. A copy with the listed size and mtime is used as it is, a file not
    listed raises FileNotFoundError. Not for a reader that acts on what a session wrote this second (refresh_path)."""
    rel = rel_of(path) or rel_of_host(path, host_projects)
    if rel is None:
        raise TxError(f"{path!r} is neither a mirrored transcript nor below the host's projects dir")
    meta = listing().get(rel)
    if meta is None:
        raise FileNotFoundError(f"{rel}: not in the host's listing")
    local = mirror_path(rel)
    try:
        st = os.lstat(local)
    except FileNotFoundError:
        return mirror(rel)
    same = stat.S_ISREG(st.st_mode) and st.st_size == meta[0] and abs(st.st_mtime - meta[1]) < 1e-6
    return local if same else mirror(rel)


def prune_mirror(files: dict[str, tuple[int, float]], force: bool = False) -> int:
    """Bound the mirror (M3): delete the mirrored transcripts the host no longer has (not in `files`, the
    current listing) and those not brought up to date (every mirror() / stub() call touches the file's ctime)
    for MIRROR_KEEP_DAYS days, but nothing touched within MIRROR_GRACE seconds; then empty directories (not those changed within the grace time). At
    most once per PRUNE_EVERY seconds (force: now). A reader that needs a pruned copy again mirrors it again.
    -> the number of files removed."""
    global _pruned_at
    now = _now()
    if not force and _pruned_at is not None and now - _pruned_at < PRUNE_EVERY:
        return 0
    _pruned_at = now
    root = projects_mirror()
    removed = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                age = now - os.lstat(full).st_ctime
                if age >= MIRROR_GRACE and (rel not in files or age > MIRROR_KEEP_DAYS * 86400):
                    os.unlink(full)
                    removed += 1
            except FileNotFoundError:
                continue
        if dirpath != root:
            try:
                if now - os.lstat(dirpath).st_mtime >= MIRROR_GRACE:     # a directory just made is a reader's
                    os.rmdir(dirpath)
            except OSError:
                pass                          # not empty (or gone): stays
    return removed


def session_mains(session_id: str, conn: Optional[sqlite3.Connection] = None) -> list[str]:
    """Relative paths of every main transcript <project dir>/<session id>.jsonl (a session whose cwd changed
    has one per project dir), sorted."""
    want = f"{session_id}.jsonl"
    lst = listing()
    only = config_id_for_session(session_id, conn) if conn is not None or extra_config_dirs() else None     # the row's dir
    return sorted(r for r in lst if r.count("/") == 1 and r.endswith("/" + want)
                  and (only is None or _rel_cfg.get(r) == only))


def session_main(session_id: str, conn: Optional[sqlite3.Connection] = None) -> Optional[str]:
    """The first of session_mains (the glob of the mount mode takes any), or None."""
    hits = session_mains(session_id, conn)
    return hits[0] if hits else None


def session_transcript(session_id: str, conn: Optional[sqlite3.Connection] = None) -> Optional[str]:
    """keepalive.transcript_path in bridge mode: the mirrored (current) main transcript, or None."""
    rel = session_main(session_id, conn)
    return mirror(rel) if rel else None


def new_session_text(session_id: str, config_dir: Optional[str]) -> Optional[str]:
    """The main transcript so far of a session that was just started in `config_dir` (an absolute path; None = the default dir),
    None while it does not exist: read straight from that dir, whether or not a session row names it, and without the database."""
    ident = config_id()
    if config_dir is not None:
        run: Callable[..., Any] = getattr(host, "host_config")
        ident = next((str(k) for k, v in (run().get("config_dirs") or {}).items() if v == config_dir), "")
        if not ident:
            raise TxError(f"host.json's config_dirs does not list {config_dir!r}")
    got = _call(["transcripts", ident, "--changed-since", str(int(_now()) - 3600), "--head", "0", "--tail", "0"])
    rel = next((str(f["path"]) for f in got["files"] if str(f["path"]).split("/")[1:] == [f"{session_id}.jsonl"]), None)
    if rel is None:
        return None
    data = b""
    while True:
        out = _call(["transcript-read", ident, rel, str(len(data)), str(CHUNK)])
        chunk = base64.b64decode(out["data"], validate=True)
        data += chunk
        if not chunk or len(data) >= int(out["size"]):
            return data.decode("utf-8", errors="replace")


def session_subagent_rels(session_id: str) -> list[str]:
    """Relative paths of every subagent transcript <project dir>/<session id>/subagents/<name>.jsonl of a session id
    (any project dir; the mount mode's glob `*/<id>/subagents/*.jsonl`, whose `*` skips a dot name), sorted."""
    def hit(r: str) -> bool:
        p = r.split("/")
        return len(p) == 4 and p[1] == session_id and p[2] == "subagents" and not p[0].startswith(".") \
            and not p[3].startswith(".")
    lst = listing()
    only = config_id_for_session(session_id) if extra_config_dirs() else None     # the row's dir, when it names one
    return sorted(r for r in lst if hit(r) and (only is None or _rel_cfg.get(r) == only))


def subagent_rels(main_path: str) -> list[str]:
    """The subagent transcripts (relative paths) of the session whose main transcript is the mirrored `main_path`."""
    rel = rel_of(main_path)
    if rel is None:
        raise TxError(f"{main_path!r} is not a mirrored transcript")
    pre = rel[:-len(".jsonl")] + "/subagents/"
    return sorted(r for r in listing() if r.startswith(pre) and r.endswith(".jsonl") and "/" not in r[len(pre):])


def subagent_files(main_path: str, content: bool = False) -> list[str]:
    """Local paths of the session's subagent transcripts: stubs with the host's mtime, or (content=True) full
    copies."""
    lst = listing()
    return [mirror(r) if content else stub(r, lst[r][1]) for r in subagent_rels(main_path)]


# ------------------------------------------------------------------ the session registry

def sessions_dir() -> str:
    """The local copy of <claude dir>/sessions: every readable *.json of the host, others removed (reused for
    SESSIONS_TTL seconds). A registry file that is being rewritten on the host (the kit reports it with an
    `error`) is left out, as the mount mode's readers skip a file they cannot parse; the listing cut by a cap
    raises."""
    global _sessions_at
    path = os.path.join(mirror_root(), "sessions")
    if _sessions_at is not None and time.monotonic() - _sessions_at <= SESSIONS_TTL and os.path.isdir(path):
        return path
    files: dict[str, dict[str, Any]] = {}
    for ident in config_ids():
        out = _call(["sessions", ident])
        if not isinstance(out, dict) or not isinstance(out.get("files"), list):
            raise TxError("`sessions` answered an unexpected shape")
        if out.get("truncated"):
            raise TxError("`sessions` was cut off by a cap of the host kit")
        for f in out["files"]:
            name = str(f.get("file", ""))
            old = files.get(name)       # one pid, one file: a stale entry of another dir loses to the newer one
            if old is None or float(f.get("mtime", 0)) >= float(old.get("mtime", 0)):
                files[name] = f
    _private_dirs(path)
    keep = set()
    for name, f in files.items():
        if "data" not in f or not name.endswith(".json") or "/" in name or name.startswith("."):
            continue
        tmp = os.path.join(path, "." + name + ".new")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as fh:
            json.dump(f["data"], fh)
        _set_mtime(tmp, float(f.get("mtime", time.time())))
        os.replace(tmp, os.path.join(path, name))
        keep.add(name)
    for name in os.listdir(path):
        if name not in keep:
            os.unlink(os.path.join(path, name))
    _sessions_at = time.monotonic()
    return path


# ------------------------------------------------------------------ the local files (mount mode)

def _local_dir(config_dir: str, sub: str) -> str:
    """<config_dir>/<sub> of a dir a session row names. One that is not there raises (as one host.json does not list does in
    bridge mode, D-235): its sessions would silently count as having no transcript."""
    if not os.path.isdir(config_dir):
        raise TxError(f"a session row names the config dir {config_dir!r}, which can't be read here")
    return os.path.join(config_dir, sub)


def session_glob(root: str, session_id: str, *below: str) -> list[str]:
    """The files <root>/<any project>/<session id><below>, sorted. The id is taken literally: it can come from a caller's
    environment, so no `*` in it matches another session and none leads to another folder."""
    if os.sep in str(session_id):
        raise TxError(f"not a session id: {session_id!r}")
    name = glob.escape(str(session_id))
    return sorted(glob.glob(os.path.join(root, "*", name, *below) if below else os.path.join(root, "*", name + ".jsonl")))


def _local_roots(default: str, sub: str, conn: Optional[sqlite3.Connection] = None) -> Iterator[tuple[str, str]]:
    """(config dir, its `sub` directory): the default one (`default`, the caller's PROJECTS_DIR / SESSIONS_DIR) first, then
    those of the other dirs session rows name."""
    yield "default", default
    for d in row_config_dirs(conn):
        yield d, _local_dir(d, sub)


def local_projects(session_id: str, default: str, conn: Optional[sqlite3.Connection] = None) -> str:
    """The projects dir the session is read from: the one of the config dir its row names. Without one (a session started by
    hand, or cleared a moment ago) the first of _local_roots that has its main transcript, else `default`."""
    named = row_config_dir(session_id, conn)
    if named is not None:
        return default if named == "default" else _local_dir(named, "projects")
    return next((root for _d, root in _local_roots(default, "projects", conn) if session_glob(root, session_id)), default)


def local_mains(session_id: str, default: str, conn: Optional[sqlite3.Connection] = None) -> list[str]:
    """session_mains on the local files: the paths of the session's main transcripts, sorted."""
    return session_glob(local_projects(session_id, default, conn), session_id)


def local_scan(base: str, top_level_only: bool, other_dirs: bool = True) -> dict[str, str]:
    """scan_listing on the local files: {the path below `base` the scan stores, as in bridge mode: the file to open}, so a
    scan by hand and the runner's keep one state. other_dirs=False: `base` is a directory the caller chose, only it is read."""
    files: dict[str, tuple[int, float]] = {}
    where: dict[str, str] = {}
    real: dict[str, str] = {}
    for cdir, root in _local_roots(base, "projects") if other_dirs else [("default", base)]:
        for path in glob.glob(os.path.join(root, *(("*",) if top_level_only else ("**",)), "*.jsonl"), recursive=True):
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            try:
                st = os.stat(path)
            except OSError:              # gone since the glob
                continue
            if rel in where:
                raise TxError(f"the transcript {rel!r} is in two Claude config dirs ({where[rel]!r} and {cdir!r}): "
                              "a reader could not tell which one is the session's")
            files[rel], where[rel], real[rel] = (st.st_size, st.st_mtime), cdir, path
    rels = deciding_mains(files, where, row_config_dir) if top_level_only else list(files)
    return {os.path.join(base, *r.split("/")): real[r] for r in rels}


def local_path(path: str, default: str) -> str:
    """The file behind a stored transcript path: a scan names every transcript below the default projects dir `default`
    (sessions.path), also one that is in another config dir. The one in the dir the session's row names, else `path` when it
    exists, else the one in another dir in use; `path` when there is none."""
    if not os.path.abspath(path).startswith(os.path.abspath(default) + os.sep):
        return path
    rel = os.path.relpath(path, default)
    parts = rel.split(os.sep)                   # <project>/<session id>.jsonl, or <project>/<session id>/subagents/...
    named = row_config_dir(parts[1][:-len(".jsonl")] if len(parts) == 2 else parts[1]) if len(parts) > 1 else None
    if named not in (None, "default"):
        own = os.path.join(_local_dir(str(named), "projects"), rel)
        if os.path.exists(own):
            return own
    if os.path.exists(path):
        return path
    return next((p for _d, root in _local_roots(default, "projects") for p in [os.path.join(root, rel)]
                 if os.path.exists(p)), path)


def local_registry(default: str) -> list[str]:
    """The running-session registry's files (<pid>.json) of every config dir in use; of one pid in two dirs the newer
    file, as sessions_dir() has it in bridge mode."""
    newest: dict[str, tuple[float, str]] = {}
    for _d, root in _local_roots(default, "sessions"):
        for path in glob.glob(os.path.join(root, "*.json")):
            try:
                mtime = os.path.getmtime(path)
            except OSError:              # the process ended meanwhile
                continue
            name = os.path.basename(path)
            if name not in newest or mtime >= newest[name][0]:
                newest[name] = (mtime, path)
    return sorted(p for _m, p in newest.values())


# ------------------------------------------------------------------ the project docs

def dir_exists(directory: str) -> bool:
    """Whether the host directory is there for AFClaude, asked with `doc-files read <dir> PROGRESS.md` (read-only). False only
    by the kit's own answer (GONE_DIR: no directory, or outside the allowed roots); a denial of the file itself (too big,
    not UTF-8, a symlink, unreadable, over the output cap) means the directory exists. Anything else raises like every bridge read."""
    run: Callable[..., Any] = getattr(host, "run_on_host")
    r = run(["doc-files", "read", directory, "PROGRESS.md"], timeout=CALL_TIMEOUT)
    lines = (r.stderr or "").splitlines()
    if r.returncode == 126 and any(ln in GONE_DIR for ln in lines):
        return False
    if r.returncode == 0 or (r.returncode == 126 and any(DOC_DENIED.fullmatch(ln) for ln in lines)):
        return True
    raise TxError(f"`doc-files read` failed on the host, rc {r.returncode}: {(r.stderr or r.stdout or '').strip()[:300]}")


def read_docs(directory: str, names: tuple[str, ...]) -> dict[str, Optional[str]]:
    """`doc-files read`: {name: text, or None for a file the host does not have} of the named docs in the host
    project directory (PROGRESS.md, GOALS.md, EXCEPTIONS.md, DECISIONS.md only)."""
    out = _call(["doc-files", "read", directory, *names])
    if not isinstance(out, dict) or set(out) != set(names) or not all(v is None or isinstance(v, str) for v in out.values()):
        raise TxError(f"`doc-files read` answered an unexpected shape for {list(names)}")
    return {n: out[n] for n in names}
